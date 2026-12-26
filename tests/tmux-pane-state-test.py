#!/usr/bin/env python3
"""Tests for dotfiles/tmux/scripts/tmux-pane-state.py.

The suite has two layers:

* Most tests load tmux-pane-state.py as a module and replace its `tmux`
  subprocess wrapper with a small in-memory fake.  That lets us exercise save,
  pre-restore and post-restore deterministically with many sessions/panes,
  unusual pane titles, multiple opencode tabs and a temporary opencode SQLite
  database.
* The integration test (enabled by TMUX_PANE_STATE_INTEGRATION=1) drives a real
  tmux server on a private socket.  It saves and restores a layout with three
  sessions and many panes through tmux-resurrect's real scripts, then checks
  that every pane is recreated in the right place with the right app command.

Run directly:

    python3 tests/tmux-pane-state-test.py

Environment variables:
    TMUX_PANE_STATE_SCRIPT        override path to tmux-pane-state.py
    TMUX_PANE_STATE_INTEGRATION   set to 1 to enable the real-tmux test
    RESURRECT_SAVE / RESURRECT_RESTORE
                                  paths to tmux-resurrect's save.sh/restore.sh
                                  (required by the integration test)
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = Path(
    os.environ.get(
        "TMUX_PANE_STATE_SCRIPT",
        REPO_ROOT / "dotfiles" / "tmux" / "scripts" / "tmux-pane-state.py",
    )
)


def load_script_module():
    spec = importlib.util.spec_from_file_location("tmux_pane_state", SCRIPT_PATH)
    assert spec and spec.loader, f"cannot load {SCRIPT_PATH}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pane_state = load_script_module()


def completed(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


def make_pane(
    session: str,
    window: int | str,
    pane: int | str,
    pane_id: str,
    cwd: str,
    *,
    title: str = "",
    pane_pid: int = 1000,
    dead: bool = False,
) -> dict[str, str]:
    return {
        "session": str(session),
        "window": str(window),
        "pane": str(pane),
        "pane_id": pane_id,
        "pane_pid": str(pane_pid),
        "cwd": cwd,
        "title": title,
        "dead": "1" if dead else "0",
    }


def resurrect_pane_line(pane: dict[str, str]) -> str:
    # tmux-resurrect's pane line format (fields 1, 2 and 5 are session,
    # window index and pane index; the rest is ignored by our script).
    fields = [
        "pane",
        pane["session"],
        pane["window"],
        "1",
        ":*",
        pane["pane"],
        pane["title"],
        ":" + pane["cwd"],
        "1",
        "bash",
        ":",
    ]
    return "\t".join(fields)


class FakeTmux:
    """Minimal fake for the tmux invocations made by tmux-pane-state.py."""

    def __init__(self, panes=None, *, options=None, default_shell="/bin/bash"):
        self.panes: list[dict[str, str]] = list(panes or [])
        self.options = dict(options or {})
        self.default_shell = default_shell
        self.calls: list[tuple[str, ...]] = []
        self.respawns: list[dict[str, str | None]] = []

    def __call__(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        self.calls.append(args)
        command = args[0] if args else ""
        if command == "list-panes":
            fmt = args[args.index("-F") + 1] if "-F" in args else ""
            lines = []
            for pane in self.panes:
                line = fmt
                replacements = {
                    "#{session_name}": pane["session"],
                    "#{window_index}": pane["window"],
                    "#{pane_index}": pane["pane"],
                    "#{pane_id}": pane["pane_id"],
                    "#{pane_pid}": pane["pane_pid"],
                    "#{pane_current_path}": pane["cwd"],
                    "#{pane_title}": pane["title"],
                    "#{pane_dead}": pane["dead"],
                }
                for needle, value in replacements.items():
                    line = line.replace(needle, value)
                lines.append(line)
            return completed("\n".join(lines) + ("\n" if lines else ""))

        if command == "show-option":
            name = args[-1]
            if name == "default-shell":
                return completed(self.default_shell + "\n")
            if name in self.options:
                return completed(self.options[name] + "\n")
            return completed("", 1)

        if command == "respawn-pane":
            target = args[args.index("-t") + 1]
            cwd = args[args.index("-c") + 1] if "-c" in args else None
            self.respawns.append(
                {"pane_id": target, "cwd": cwd, "command": args[-1]}
            )
            return completed()

        if command == "display-message":
            target = args[args.index("-t") + 1]
            for pane in self.panes:
                if pane["pane_id"] == target:
                    return completed(pane["cwd"] + "\n")
            return completed("", 1)

        if command == "has-session":
            return completed()

        return completed()

    def respawn_by_pane(self) -> dict[str, dict[str, str | None]]:
        return {entry["pane_id"]: entry for entry in self.respawns}


class PaneStateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="tmux-pane-state-")
        self.home = Path(self.tempdir.name)
        self.resurrect_dir = self.home / "resurrect"
        self.resurrect_dir.mkdir(parents=True)
        self.state_dir = self.home / "state"
        self.fake = FakeTmux()
        self.fake.options["@resurrect-dir"] = str(self.resurrect_dir)

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "XDG_STATE_HOME": str(self.state_dir),
            },
        )
        self.env_patch.start()
        self.tmux_patch = mock.patch.object(pane_state, "tmux", self.fake)
        self.tmux_patch.start()
        self.sleep_patch = mock.patch.object(pane_state.time, "sleep")
        self.sleep_patch.start()

    def tearDown(self) -> None:
        self.sleep_patch.stop()
        self.tmux_patch.stop()
        self.env_patch.stop()
        self.tempdir.cleanup()

    # -- helpers ---------------------------------------------------------

    def write_snapshot(self, lines: list[str]) -> Path:
        snapshot = self.resurrect_dir / "last"
        snapshot.write_text("\n".join(lines) + "\n")
        return snapshot

    def write_tabs(self, cwd_map: dict, *, channel: str = "prod") -> None:
        tabs_path = (
            self.state_dir / "opencode" / channel / "tui" / "tabs.json"
        )
        tabs_path.parent.mkdir(parents=True, exist_ok=True)
        tabs_path.write_text(json.dumps({"cwd": cwd_map}))

    def create_session_db(self, rows: list[tuple[str, str, str]]) -> None:
        """Create an opencode session_v2 DB with (id, title, directory) rows."""
        db_path = self.home / ".local" / "share" / "opencode" / "opencode.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db_path)
        con.execute(
            "CREATE TABLE session_v2 ("
            "id TEXT PRIMARY KEY, title TEXT, directory TEXT)"
        )
        con.executemany("INSERT INTO session_v2 VALUES (?, ?, ?)", rows)
        con.commit()
        con.close()

    def project_dir(self, name: str) -> str:
        path = self.home / "projects" / name
        path.mkdir(parents=True, exist_ok=True)
        return str(path)


class SaveTests(PaneStateTestCase):
    def test_save_records_every_pane_across_sessions_and_windows(self) -> None:
        panes = [
            make_pane("1", 1, 1, "%1", self.project_dir("a"), pane_pid=1001),
            make_pane("alpha", 1, 1, "%2", self.project_dir("b"), pane_pid=1002),
            make_pane("alpha", 1, 2, "%3", self.project_dir("c"), pane_pid=1003),
            make_pane("alpha", 2, 1, "%4", self.project_dir("a"), pane_pid=1004),
            make_pane("beta gamma", 1, 1, "%5", self.project_dir("b"), pane_pid=1005),
            make_pane("beta gamma", 1, 2, "%6", self.project_dir("c"), pane_pid=1006),
            make_pane("beta gamma", 2, 1, "%7", self.project_dir("a"), pane_pid=1007),
            make_pane("beta gamma", 2, 2, "%8", self.project_dir("b"), pane_pid=1008),
            make_pane("beta gamma", 2, 3, "%9", self.project_dir("c"), pane_pid=1009),
            make_pane("beta gamma", 2, 10, "%10", self.project_dir("a"), pane_pid=1010),
            make_pane("beta gamma", 2, 11, "%11", self.project_dir("b"), pane_pid=1011),
            make_pane("dead", 1, 1, "%12", self.project_dir("c"), pane_pid=1012, dead=True),
        ]
        self.fake.panes = panes

        snapshot = self.resurrect_dir / "last"
        original_lines = [
            *[resurrect_pane_line(pane) for pane in panes],
            "window\talpha\t1\t:shell\t1\t:*\tlayout\t:",
            "state\talpha\t",
            'cwd\t{"session":"stale","window":"1","pane":"1","path":"/stale"}',
            'app\t{"session":"stale","window":"1","pane":"1","app":"nvim","args":[],"cwd":"/stale"}',
        ]
        snapshot.write_text("\n".join(original_lines) + "\n")

        children: dict[int, list[int]] = {}
        cmdlines: dict[int, list[str]] = {}
        for pane in panes:
            pid = int(pane["pane_pid"])
            children[pid] = []
            cmdlines[pid] = ["/bin/bash"]
            if pane["pane_id"] == "%2":
                children[pid] = [2002]
                cmdlines[2002] = [
                    "nvim",
                    "--cmd",
                    "lua vim.g.loaded_node_provider=0",
                    "notes.txt",
                    "two words.md",
                ]
            elif pane["pane_id"] == "%5":
                children[pid] = [2005, 3005]
                cmdlines[2005] = [
                    "/nix/store/abc-bash/bin/bash",
                    "/home/v/.nix-profile/bin/opencode",
                    "--session",
                    "ses_old",
                ]
                cmdlines[3005] = ["opencode", "--session", "ses_old"]
            elif pane["pane_id"] == "%10":
                children[pid] = [2010]
                cmdlines[2010] = ["nvim", "--embed", "--headless"]

        with mock.patch.object(
            pane_state, "proc_tree", return_value=(children, cmdlines)
        ):
            pane_state.append_state_lines(snapshot)

        lines = snapshot.read_text().splitlines()
        # Non-state lines survive unchanged.
        for preserved in (
            "window\talpha\t1\t:shell\t1\t:*\tlayout\t:",
            "state\talpha\t",
        ):
            self.assertIn(preserved, lines)

        records = []
        for line in lines:
            if line.startswith("cwd\t"):
                records.append(("cwd", json.loads(line.split("\t", 1)[1])))
            elif line.startswith("app\t"):
                records.append(("app", json.loads(line.split("\t", 1)[1])))

        cwds = [record for kind, record in records if kind == "cwd"]
        apps = {
            (record["session"], record["window"], record["pane"]): record
            for kind, record in records
            if kind == "app"
        }

        live_panes = [pane for pane in panes if pane["dead"] != "1"]
        self.assertEqual(
            {
                (record["session"], record["window"], record["pane"], record["path"])
                for record in cwds
            },
            {
                (pane["session"], pane["window"], pane["pane"], pane["cwd"])
                for pane in live_panes
            },
        )
        self.assertNotIn("stale", snapshot.read_text())

        self.assertEqual(
            apps[("alpha", "1", "1")]["args"],
            ["notes.txt", "two words.md"],
        )
        self.assertEqual(apps[("beta gamma", "1", "1")]["app"], "opencode")
        # The old DB fallback should not resolve a session for an embedded
        # nvim helper.
        self.assertNotIn(("beta gamma", "2", "10"), apps)

    def test_save_resolves_truncated_opencode_title_from_same_project(self) -> None:
        project = self.project_dir("house_berlin")
        self.write_tabs(
            {
                project: {
                    "tabs": [
                        {
                            "sessionID": "ses_long",
                            "title": "Apartment availability and daily application graph",
                        }
                    ]
                }
            }
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | Apartment availability and daily appl…",
            pane_pid=1001,
        )
        self.fake.panes = [pane]
        snapshot = self.write_snapshot([resurrect_pane_line(pane)])

        children = {1001: [2001]}
        cmdlines = {
            1001: ["/bin/bash"],
            2001: ["/nix/store/abc-bash/bin/bash", "/home/v/.nix-profile/bin/opencode"],
        }
        with mock.patch.object(
            pane_state, "proc_tree", return_value=(children, cmdlines)
        ):
            pane_state.append_state_lines(snapshot)

        app_records = [
            json.loads(line.split("\t", 1)[1])
            for line in snapshot.read_text().splitlines()
            if line.startswith("app\t")
        ]
        self.assertEqual(len(app_records), 1)
        self.assertEqual(app_records[0]["opencode_session"], "ses_long")


class ResolveOpencodeSessionTests(PaneStateTestCase):
    def test_resolves_truncated_title_with_ellipsis_in_same_cwd(self) -> None:
        project = self.project_dir("house_berlin")
        self.write_tabs(
            {
                project: {
                    "tabs": [
                        {
                            "sessionID": "ses_long",
                            "title": "Apartment availability and daily application graph",
                        }
                    ]
                }
            }
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | Apartment availability and daily appl…",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_long"
        )

    def test_resolves_truncated_title_with_ascii_ellipsis(self) -> None:
        project = self.project_dir("house_berlin")
        self.write_tabs(
            {
                project: {
                    "tabs": [
                        {
                            "sessionID": "ses_long",
                            "title": "Apartment availability and daily application graph",
                        }
                    ]
                }
            }
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | Apartment availability and daily appl...",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_long"
        )

    def test_ambiguous_truncated_title_is_not_guessed(self) -> None:
        project = self.project_dir("linux")
        self.write_tabs(
            {
                project: {
                    "tabs": [
                        {
                            "sessionID": "ses_one",
                            "title": "KVM host header documentation",
                        },
                        {
                            "sessionID": "ses_two",
                            "title": "KVM host header documentation (fork #1)",
                        },
                    ]
                }
            }
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | KVM host header documentat…",
        )
        self.assertIsNone(pane_state.resolve_opencode_session(pane))

    def test_tabs_fallback_does_not_cross_project_directories(self) -> None:
        project_a = self.project_dir("alpha")
        project_b = self.project_dir("beta")
        self.write_tabs(
            {
                project_a: {
                    "tabs": [
                        {
                            "sessionID": "ses_other_project",
                            "title": "Check for additional available rooms",
                        }
                    ]
                }
            }
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project_b,
            title="OC | Check for additional available rooms",
        )
        self.assertIsNone(pane_state.resolve_opencode_session(pane))

    def test_database_fallback_filters_by_pane_directory(self) -> None:
        project_a = self.project_dir("alpha")
        project_b = self.project_dir("beta")
        self.create_session_db(
            [
                ("ses_a", "Shared task title", project_a),
                # Newer row in a different project: current query returns this
                # one regardless of the pane's directory.
                ("ses_b", "Shared task title", project_b),
            ]
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project_a,
            title="OC | Shared task title",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_a"
        )

    def test_database_fallback_resolves_truncated_title_in_directory(self) -> None:
        project = self.project_dir("house_berlin")
        self.create_session_db(
            [
                (
                    "ses_long",
                    "Apartment availability and daily application graph",
                    project,
                ),
                (
                    "ses_other_long",
                    "Apartment availability and daily application graph (fork)",
                    self.project_dir("other"),
                ),
            ]
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | Apartment availability and daily appl…",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_long"
        )

    def test_database_fallback_does_not_guess_ambiguous_truncated_title(self) -> None:
        project = self.project_dir("linux")
        self.create_session_db(
            [
                ("ses_one", "KVM host header documentation", project),
                ("ses_two", "KVM host header documentation (fork #1)", project),
            ]
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project,
            title="OC | KVM host header documentat…",
        )
        self.assertIsNone(pane_state.resolve_opencode_session(pane))

    def test_database_fallback_uses_same_directory_when_tabs_are_elsewhere(self) -> None:
        project_a = self.project_dir("alpha")
        project_b = self.project_dir("beta")
        self.write_tabs(
            {
                project_b: {
                    "tabs": [
                        {
                            "sessionID": "ses_other_project",
                            "title": "Same title",
                        }
                    ]
                }
            }
        )
        self.create_session_db([("ses_a", "Same title", project_a)])
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            project_a,
            title="OC | Same title",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_a"
        )

    def test_database_fallback_supports_legacy_session_table(self) -> None:
        project = self.project_dir("legacy")
        db_path = self.home / ".local" / "share" / "opencode" / "opencode.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db_path)
        con.execute(
            "CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, directory TEXT)"
        )
        con.execute("INSERT INTO session VALUES (?, ?, ?)", ("ses_legacy", "Legacy", project))
        con.commit()
        con.close()
        pane = make_pane(
            "alpha", 1, 1, "%1", project, title="OC | Legacy"
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_legacy"
        )

    def test_database_fallback_accepts_realpath_of_pane_directory(self) -> None:
        real = self.home / "real-project"
        real.mkdir()
        link = self.home / "linked-project"
        link.symlink_to(real)
        self.create_session_db(
            [("ses_real", "Resolve me", str(real))]
        )
        pane = make_pane(
            "alpha",
            1,
            1,
            "%1",
            str(link),
            title="OC | Resolve me",
        )
        self.assertEqual(
            pane_state.resolve_opencode_session(pane), "ses_real"
        )


class RestoreTests(PaneStateTestCase):
    def test_pre_restore_detects_single_scratch_pane(self) -> None:
        self.fake.panes = [
            make_pane("0", 1, 1, "%1", self.project_dir("a")),
        ]
        pane_state.pre_restore()
        existing = json.loads(
            (self.resurrect_dir / ".restore-existing.json").read_text()
        )
        self.assertEqual(existing, [])

    def test_pre_restore_records_all_panes_across_sessions(self) -> None:
        panes = [
            make_pane("1", 1, 1, "%1", self.project_dir("a")),
            make_pane("alpha", 1, 1, "%2", self.project_dir("b")),
            make_pane("alpha", 2, 3, "%3", self.project_dir("c")),
            make_pane("beta gamma", 1, 1, "%4", self.project_dir("a")),
        ]
        self.fake.panes = panes
        pane_state.pre_restore()
        existing = json.loads(
            (self.resurrect_dir / ".restore-existing.json").read_text()
        )
        self.assertEqual(
            existing,
            [
                ["1", "1", "1"],
                ["alpha", "1", "1"],
                ["alpha", "2", "3"],
                ["beta gamma", "1", "1"],
            ],
        )

    def test_pre_restore_respects_never_overwrite_with_single_pane(self) -> None:
        self.fake.options["@resurrect-never-overwrite"] = "1"
        self.fake.panes = [
            make_pane("named", 1, 1, "%1", self.project_dir("a")),
        ]
        pane_state.pre_restore()
        existing = json.loads(
            (self.resurrect_dir / ".restore-existing.json").read_text()
        )
        self.assertEqual(existing, [["named", "1", "1"]])

    def test_post_restore_maps_all_sessions_and_many_panes(self) -> None:
        dir_a = self.project_dir("a")
        dir_b = self.project_dir("b")
        dir_c = self.project_dir("c")

        # Snapshot: three sessions, windows with interleaved pane indices
        # including multi-digit indices (10, 11).  App records cover both
        # apps and both kinds of opencode command.
        saved = [
            ("1", "1", "1", dir_a),
            ("alpha", "1", "1", dir_b),
            ("alpha", "1", "2", dir_c),
            ("alpha", "2", "1", dir_a),
            ("alpha", "2", "2", dir_b),
            ("alpha", "2", "3", dir_c),
            ("alpha", "2", "10", dir_a),
            ("alpha", "2", "11", dir_b),
            ("beta gamma", "1", "1", dir_c),
            ("beta gamma", "1", "2", dir_a),
            ("beta gamma", "1", "10", dir_b),
            ("beta gamma", "1", "11", dir_c),
        ]
        apps = {
            ("alpha", "1", "1"): {
                "app": "nvim",
                "args": ["file one.txt", "other file.md"],
                "cwd": dir_b,
            },
            ("alpha", "2", "10"): {
                "app": "nvim",
                "args": ["ten.txt"],
                "cwd": dir_a,
            },
            ("alpha", "2", "11"): {
                "app": "opencode",
                "opencode_session": "ses_alpha",
                "cwd": dir_b,
            },
            ("beta gamma", "1", "10"): {
                "app": "opencode",
                "opencode_session": "ses_beta",
                "cwd": dir_b,
            },
            ("beta gamma", "1", "11"): {
                "app": "opencode",
                "opencode_session": None,
                "cwd": dir_c,
            },
        }

        lines = []
        for session, window, pane, cwd in saved:
            lines.append(
                "cwd\t"
                + json.dumps(
                    {"session": session, "window": window, "pane": pane, "path": cwd},
                    separators=(",", ":"),
                )
            )
            if (session, window, pane) in apps:
                record = {
                    "session": session,
                    "window": window,
                    "pane": pane,
                    **apps[(session, window, pane)],
                }
                lines.append("app\t" + json.dumps(record, separators=(",", ":")))
        self.write_snapshot(lines)
        (self.resurrect_dir / ".restore-existing.json").write_text("[]")

        # Restored panes, deliberately in an order different from the
        # snapshot, with different pane IDs.  Some shells start in the wrong
        # cwd and must be respawned.
        wrong_cwds = {
            ("1", "1", "1"): dir_b,
            ("alpha", "1", "2"): dir_a,
        }
        restored_panes = []
        for index, (session, window, pane, cwd) in enumerate(reversed(saved)):
            key = (session, window, pane)
            current_cwd = wrong_cwds.get(key, cwd)
            restored_panes.append(
                make_pane(
                    session,
                    window,
                    pane,
                    f"%{100 + index}",
                    current_cwd,
                    title=f"{session}:{window}:{pane}",
                    pane_pid=3000 + index,
                )
            )
        self.fake.panes = restored_panes

        pane_state.post_restore()

        by_key = {
            (pane["session"], pane["window"], pane["pane"]): pane
            for pane in restored_panes
        }
        respawns = self.fake.respawn_by_pane()

        # Apps are restored on exactly their session/window/pane, even for
        # pane indices 10 and 11 and regardless of list-panes ordering.
        expected_apps = {
            ("alpha", "1", "1"): (
                "nvim 'file one.txt' 'other file.md'; exec /bin/bash -l",
                dir_b,
            ),
            ("alpha", "2", "10"): ("nvim ten.txt; exec /bin/bash -l", dir_a),
            ("alpha", "2", "11"): (
                "opencode --session ses_alpha; exec /bin/bash -l",
                dir_b,
            ),
            ("beta gamma", "1", "10"): (
                "opencode --session ses_beta; exec /bin/bash -l",
                dir_b,
            ),
            ("beta gamma", "1", "11"): ("opencode; exec /bin/bash -l", dir_c),
        }
        for key, (command, cwd) in expected_apps.items():
            pane_id = by_key[key]["pane_id"]
            self.assertIn(pane_id, respawns, f"missing app respawn for {key}")
            self.assertEqual(respawns[pane_id]["command"], command)
            self.assertEqual(respawns[pane_id]["cwd"], cwd)

        # Plain shells that resurrect put in the wrong directory are fixed,
        # and shells already in the right directory are left alone.
        for key, pane in by_key.items():
            if key in expected_apps:
                continue
            expected_cwd = next(
                cwd for s, w, p, cwd in saved if (s, w, p) == key
            )
            if key in {("1", "1", "1"), ("alpha", "1", "2")}:
                self.assertIn(pane["pane_id"], respawns, f"missing cwd fix for {key}")
                self.assertEqual(respawns[pane["pane_id"]]["cwd"], expected_cwd)
                self.assertEqual(
                    respawns[pane["pane_id"]]["command"], "exec /bin/bash -l"
                )
            else:
                self.assertNotIn(
                    pane["pane_id"], respawns, f"unexpected respawn for {key}"
                )

        self.assertFalse(
            (self.resurrect_dir / ".restore-existing.json").exists()
        )

    def test_post_restore_skips_panes_that_existed_before_restore(self) -> None:
        cwd = self.project_dir("a")
        self.write_snapshot(
            [
                "cwd\t"
                + json.dumps(
                    {"session": "alpha", "window": "1", "pane": "1", "path": cwd},
                    separators=(",", ":"),
                )
            ]
        )
        # pre-restore saw the pane when multiple panes already existed.
        self.fake.panes = [
            make_pane("alpha", 1, 1, "%1", cwd),
            make_pane("alpha", 2, 1, "%2", cwd),
        ]
        pane_state.pre_restore()
        pane_state.post_restore()
        self.assertEqual(self.fake.respawns, [])
        self.assertFalse(
            (self.resurrect_dir / ".restore-existing.json").exists()
        )

    def test_respawn_quotes_shell_with_spaces(self) -> None:
        self.fake.default_shell = "/opt/my shell/bin/bash"
        self.assertEqual(
            pane_state.resume_shell_command(),
            "exec '/opt/my shell/bin/bash' -l",
        )


@unittest.skipUnless(
    os.environ.get("TMUX_PANE_STATE_INTEGRATION") == "1",
    "set TMUX_PANE_STATE_INTEGRATION=1 to run the real-tmux test",
)
class RealTmuxIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmux_bin = shutil.which("tmux")
        self.assertTrue(self.tmux_bin, "tmux not found on PATH")
        self.save_script = os.environ.get("RESURRECT_SAVE")
        self.restore_script = os.environ.get("RESURRECT_RESTORE")
        self.assertTrue(self.save_script, "RESURRECT_SAVE not set")
        self.assertTrue(self.restore_script, "RESURRECT_RESTORE not set")
        self.assertTrue(Path(self.save_script).exists(), self.save_script)
        self.assertTrue(Path(self.restore_script).exists(), self.restore_script)
        self.bash = shutil.which("bash") or "bash"

        self.tempdir = tempfile.TemporaryDirectory(prefix="tmux-integration-")
        self.root = Path(self.tempdir.name)
        self.socket = str(self.root / "tmux.sock")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.resurrect_dir = self.root / "resurrect"
        self.resurrect_dir.mkdir()
        self.script_cmd = shlex.join([sys.executable, str(SCRIPT_PATH)])
        self.clean_env = {
            key: value
            for key, value in os.environ.items()
            if key not in ("TMUX", "TMUX_PANE")
        }
        self.clean_env["HOME"] = str(self.root / "home")
        self.clean_env["XDG_STATE_HOME"] = str(self.root / "state")
        (self.root / "home").mkdir()
        self.clean_env["PATH"] = str(self.bin) + os.pathsep + self.clean_env.get("PATH", "")

        self.app_log = self.root / "apps.log"
        self.write_app("nvim")
        self.write_app("opencode")
        self.conf = self.root / "tmux.conf"
        self.conf.write_text(
            "\n".join(
                [
                    f"set -g default-shell {self.bash}",
                    f"set -g default-command {shlex.quote(self.bash + ' -l')}",
                    "set -g base-index 1",
                    "setw -g pane-base-index 1",
                    "set -g default-size 200x80",
                    "set -s exit-empty on",
                    f"set -g @resurrect-dir {shlex.quote(str(self.resurrect_dir))}",
                    "set -g @resurrect-processes 'false'",
                    "set -g @resurrect-capture-pane-contents 'off'",
                    f"set -g @resurrect-hook-post-save-layout {shlex.quote(self.script_cmd + ' save')}",
                    f"set -g @resurrect-hook-pre-restore-all {shlex.quote(self.script_cmd + ' pre-restore')}",
                    f"set -g @resurrect-hook-post-restore-all {shlex.quote(self.script_cmd + ' post-restore')}",
                ]
            )
            + "\n"
        )

    def tearDown(self) -> None:
        self.tmux("kill-server", check=False)
        self.tempdir.cleanup()

    def write_app(self, name: str) -> None:
        path = self.bin / name
        path.write_text(
            f"#!{self.bash}\n"
            f"printf '%s\\n' \"{name} PWD=$PWD ARGS=$*\" >> {shlex.quote(str(self.app_log))}\n"
            "exec sleep 300\n"
        )
        path.chmod(0o755)

    def tmux(
        self, *args: str, check: bool = True, env: dict | None = None
    ) -> subprocess.CompletedProcess:
        process_env = dict(self.clean_env)
        if env:
            process_env.update(env)
        return subprocess.run(
            [self.tmux_bin, "-S", self.socket, *args],
            env=process_env,
            text=True,
            capture_output=True,
            check=check,
        )

    def wait_for(self, predicate, timeout: float = 10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        self.fail(f"condition not met within {timeout}s")

    def test_real_tmux_save_restore_multiple_sessions_many_panes(self) -> None:
        # Three sessions, 23 panes total, including a session name with a
        # space, a window with five panes, and a window with ten panes (pane
        # index 10 exercises multi-digit indices).
        layout = [
            ("alpha", 1),
            *[("alpha", 2) for _ in range(5)],
            *[("alpha", 3) for _ in range(2)],
            *[("beta gamma", 1) for _ in range(3)],
            *[("beta gamma", 2) for _ in range(2)],
            *[("3", 1) for _ in range(10)],
        ]
        dirs = [self.root / f"d{i}" for i in range(1, 5)]
        for directory in dirs:
            directory.mkdir()

        # First pane of each session creates the session; further panes create
        # windows/splits.
        first_seen: set[tuple[str, int]] = set()
        session_seen: set[str] = set()
        for session, window in layout:
            cwd = str(dirs[(window + len(session)) % len(dirs)])
            if session not in session_seen:
                self.tmux(
                    "-f",
                    str(self.conf),
                    "new-session",
                    "-d",
                    "-s",
                    session,
                    "-c",
                    cwd,
                )
                session_seen.add(session)
                first_seen.add((session, window))
            elif (session, window) not in first_seen:
                self.tmux("new-window", "-d", "-t", f"{session}:{window}", "-c", cwd)
                first_seen.add((session, window))
            else:
                self.tmux(
                    "split-window", "-d", "-t", f"{session}:{window}", "-c", cwd
                )
                # Keep panes large enough to add many of them in one window.
                self.tmux("select-layout", "-t", f"{session}:{window}", "tiled")

        # Give each session's first window a stable name and pane titles.
        panes = self.tmux(
            "list-panes",
            "-a",
            "-F",
            "\t".join(
                [
                    "#{session_name}",
                    "#{window_index}",
                    "#{pane_index}",
                    "#{pane_id}",
                    "#{pane_current_path}",
                ]
            ),
        ).stdout.splitlines()
        parsed = [line.split("\t") for line in panes]
        self.assertEqual(len(parsed), len(layout))
        for session, window, pane, pane_id, cwd in parsed:
            self.tmux("select-pane", "-t", pane_id, "-T", f"pane {session} {window}.{pane}")

        # Save with tmux-resurrect (its post-save hook appends cwd records).
        save_env = {"TMUX": f"{self.socket},1,0"}
        save_result = subprocess.run(
            ["bash", self.save_script, "quiet"],
            env={**self.clean_env, **save_env},
            text=True,
            capture_output=True,
            check=True,
        )
        if not (self.resurrect_dir / "last").exists():
            print("integration debug: save failed", save_result.returncode)
            print("stdout:", save_result.stdout)
            print("stderr:", save_result.stderr)
            print("files:", list(self.resurrect_dir.iterdir()))
            self.fail("tmux-resurrect save did not create a snapshot")

        # Append app records covering multi-digit pane indices, nvim quoting
        # and opencode with/without a session ID.
        app_records = []
        by_keys = {(s, w, p): (pane_id, cwd) for s, w, p, pane_id, cwd in parsed}
        app_specs = [
            ("alpha", "1", "1", {"app": "nvim", "args": ["file one.txt"]}),
            ("alpha", "2", "3", {"app": "opencode", "opencode_session": "ses_alpha_3"}),
            ("alpha", "2", "5", {"app": "nvim", "args": ["two words.md"]}),
            ("beta gamma", "1", "2", {"app": "opencode", "opencode_session": "ses_beta_2"}),
            ("beta gamma", "2", "1", {"app": "opencode", "opencode_session": None}),
            ("3", "1", "4", {"app": "nvim", "args": ["three.txt"]}),
            ("3", "1", "10", {"app": "opencode", "opencode_session": "ses_ten"}),
        ]
        for session, window, pane, spec in app_specs:
            pane_id, cwd = by_keys[(session, window, pane)]
            record = {
                "session": session,
                "window": window,
                "pane": pane,
                "cwd": cwd,
                **spec,
            }
            app_records.append("app\t" + json.dumps(record, separators=(",", ":")))
        last_file = (self.resurrect_dir / "last").resolve()
        with last_file.open("a") as handle:
            handle.write("\n".join(app_records) + "\n")

        # Destroy the server, start from scratch like continuum restore does,
        # then run the real tmux-resurrect restore script.
        self.tmux("kill-server", check=False)
        time.sleep(0.2)
        self.tmux(
            "-f",
            str(self.conf),
            "new-session",
            "-d",
            "-s",
            "0",
            "-c",
            "/tmp",
        )
        subprocess.run(
            ["bash", self.restore_script],
            env={**self.clean_env, **save_env},
            text=True,
            capture_output=True,
            check=True,
        )

        expected_log = {
            f"nvim PWD={by_keys[('alpha', '1', '1')][1]} ARGS=file one.txt",
            f"opencode PWD={by_keys[('alpha', '2', '3')][1]} ARGS=--session ses_alpha_3",
            f"nvim PWD={by_keys[('alpha', '2', '5')][1]} ARGS=two words.md",
            f"opencode PWD={by_keys[('beta gamma', '1', '2')][1]} ARGS=--session ses_beta_2",
            f"opencode PWD={by_keys[('beta gamma', '2', '1')][1]} ARGS=",
            f"nvim PWD={by_keys[('3', '1', '4')][1]} ARGS=three.txt",
            f"opencode PWD={by_keys[('3', '1', '10')][1]} ARGS=--session ses_ten",
        }

        def all_apps_started() -> bool:
            if not self.app_log.exists():
                return False
            return expected_log.issubset(set(self.app_log.read_text().splitlines()))

        # post-restore sleeps 0.5s per opencode pane; allow plenty of margin.
        try:
            self.wait_for(all_apps_started, timeout=15)
        except AssertionError:
            print("integration debug: app log:")
            if self.app_log.exists():
                print(self.app_log.read_text())
            else:
                print("<missing>")
            print("integration debug: panes:")
            print(
                self.tmux(
                    "list-panes",
                    "-a",
                    "-F",
                    "#{session_name}|#{window_index}|#{pane_index}|#{pane_current_path}|#{pane_current_command}|#{pane_dead}",
                    check=False,
                ).stdout
            )
            print("integration debug: expected:")
            print("\n".join(sorted(expected_log)))
            raise

        restored = self.tmux(
            "list-panes",
            "-a",
            "-F",
            "\t".join(
                [
                    "#{session_name}",
                    "#{window_index}",
                    "#{pane_index}",
                    "#{pane_id}",
                    "#{pane_current_path}",
                ]
            ),
        ).stdout.splitlines()
        restored_map = {
            (s, w, p): (pane_id, cwd)
            for s, w, p, pane_id, cwd in (
                line.split("\t") for line in restored if line
            )
        }
        self.assertEqual(len(restored_map), len(layout))
        for session, window, pane, _pane_id, cwd in parsed:
            self.assertIn((session, window, pane), restored_map)
            self.assertEqual(restored_map[(session, window, pane)][1], cwd)


class UnitTests(unittest.TestCase):
    def test_title_candidates(self) -> None:
        self.assertEqual(
            pane_state.title_candidates("OC | My session"),
            ["OC | My session", "My session"],
        )
        self.assertEqual(
            pane_state.title_candidates("host | My session"),
            ["host | My session", "My session"],
        )
        self.assertEqual(pane_state.title_candidates("  "), [])

    def test_strip_nvim_wrapper_args(self) -> None:
        args = [
            "--cmd",
            "lua vim.g.loaded_node_provider=0",
            "--cmd",
            "lua vim.g.loaded_python3_provider=0",
        ]
        self.assertEqual(pane_state.strip_nvim_wrapper_args(args), args[2:])
        self.assertEqual(
            pane_state.strip_nvim_wrapper_args(["file.txt"]), ["file.txt"]
        )

    def test_read_records_ignores_malformed_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "last"
            snapshot.write_text(
                "\n".join(
                    [
                        "pane\ts\t1\t1\t:*\t1\ttitle\t:/tmp\t1\tbash\t:",
                        "cwd\t" + json.dumps({"session": "s", "window": "1", "pane": "1", "path": "/tmp"}),
                        "app\tnot json",
                        "cwd\tnot json",
                        "app\t" + json.dumps({"session": "s", "window": "1", "pane": "2", "app": "nvim"}),
                        "window\ts\t1\t:w\t1\t:*\tlayout\t:",
                    ]
                )
                + "\n"
            )
            cwds, apps = pane_state.read_records(snapshot)
        self.assertEqual(
            cwds, [{"session": "s", "window": "1", "pane": "1", "path": "/tmp"}]
        )
        self.assertEqual(
            apps, [{"session": "s", "window": "1", "pane": "2", "app": "nvim"}]
        )

    def test_read_records_missing_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                pane_state.read_records(Path(tmp) / "missing"), ([], [])
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
