#!/usr/bin/env python3
"""Preserve pane directories and selected interactive apps across resurrect.

Wired into tmux-resurrect hooks:
  tmux-pane-state.py save <resurrect-file>  append our records to the snapshot
  tmux-pane-state.py pre-restore            remember panes that already existed
  tmux-pane-state.py post-restore           restore cwd / nvim / opencode

tmux-resurrect already knows how to recreate panes, layouts, and their working
directories, but its generic process restore cannot reliably reconstruct
Nix-wrapped commands or app state. We therefore disable its process restore and
store the extra data in `app`/`cwd` lines in the resurrect snapshot itself;
resurrect ignores line types it does not know about.

Restored apps:
  * nvim: original argv (usually the file path) is replayed.
  * opencode: the active session/tab ID is resolved from the TUI title and
    reopened with `opencode --session <id>` in the pane's saved directory.
"""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

SEP = "\t"
TMUX = "tmux"


def tmux(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [TMUX, *args], text=True, capture_output=True, check=check
    )


def tmux_option(name: str, default: str = "") -> str:
    result = tmux("show-option", "-gqv", name, check=False)
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else default


def resurrect_dir() -> Path:
    value = tmux_option("@resurrect-dir", "$HOME/.tmux/resurrect")
    return Path(os.path.expanduser(os.path.expandvars(value)))


def last_resurrect_file() -> Path:
    return (resurrect_dir() / "last").resolve()


def list_panes() -> list[dict[str, str]]:
    fields = [
        "#{session_name}",
        "#{window_index}",
        "#{pane_index}",
        "#{pane_id}",
        "#{pane_pid}",
        "#{pane_current_path}",
        "#{pane_title}",
        "#{pane_dead}",
    ]
    result = tmux("list-panes", "-a", "-F", SEP.join(fields), check=False)
    if result.returncode != 0:
        return []

    panes = []
    for line in result.stdout.splitlines():
        parts = line.split(SEP, len(fields) - 1)
        if len(parts) != len(fields):
            continue
        session, window, pane, pane_id, pane_pid, cwd, title, dead = parts
        panes.append(
            {
                "session": session,
                "window": window,
                "pane": pane,
                "pane_id": pane_id,
                "pane_pid": pane_pid,
                "cwd": cwd,
                "title": title,
                "dead": dead,
            }
        )
    return panes


def pane_signature(pane: dict[str, str]) -> tuple[str, str, str]:
    return (pane["session"], str(pane["window"]), str(pane["pane"]))


def proc_tree() -> tuple[dict[int, list[int]], dict[int, list[str]]]:
    children: dict[int, list[int]] = defaultdict(list)
    cmdlines: dict[int, list[str]] = {}
    proc = Path("/proc")
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            after_comm = stat.rsplit(")", 1)[1].split()
            ppid = int(after_comm[1])
            raw = (entry / "cmdline").read_bytes().split(b"\0")
            argv = [part.decode(errors="surrogateescape") for part in raw if part]
        except (OSError, ValueError, IndexError):
            continue
        if not argv:
            continue
        pid = int(entry.name)
        cmdlines[pid] = argv
        children[ppid].append(pid)
    return children, cmdlines


def descendants(
    root: int, children: dict[int, list[int]]
) -> list[int]:
    found: list[int] = []
    queue = list(children.get(root, []))
    seen: set[int] = set()
    index = 0
    while index < len(queue):
        pid = queue[index]
        index += 1
        if pid in seen:
            continue
        seen.add(pid)
        found.append(pid)
        queue.extend(children.get(pid, []))
    return found


def strip_nvim_wrapper_args(args: list[str]) -> list[str]:
    # The Nix neovim wrapper prepends one --cmd "lua vim.g.loaded_*_provider=0"
    # pair before exec'ing the unwrapped binary. Dropping it avoids saving (and
    # later duplicating) wrapper internals when we replay `nvim <args>`.
    if (
        len(args) >= 2
        and args[0] == "--cmd"
        and "vim.g.loaded_" in args[1]
        and "_provider=0" in args[1]
    ):
        return args[2:]
    return args


def detect_app(
    pane_pid: int,
    children: dict[int, list[int]],
    cmdlines: dict[int, list[str]],
) -> tuple[str, list[str]] | None:
    try:
        pids = [pane_pid, *descendants(pane_pid, children)]
    except ValueError:
        return None

    for pid in pids:
        argv = cmdlines.get(pid)
        if not argv or os.path.basename(argv[0]) != "nvim":
            continue
        # Neovim's embedded helper child is an implementation detail, not the
        # interactive instance the user launched.
        if "--embed" in argv[1:]:
            continue
        return ("nvim", strip_nvim_wrapper_args(argv[1:]))

    for pid in pids:
        argv = cmdlines.get(pid)
        if not argv:
            continue
        exe = os.path.basename(argv[0])
        if exe == "opencode":
            return ("opencode", [])
        if exe in ("bash", "sh") and any(
            os.path.basename(arg) == "opencode" for arg in argv[1:]
        ):
            return ("opencode", [])
    return None


def title_candidates(pane_title: str) -> list[str]:
    title = pane_title.strip()
    candidates = [title]
    if " | " in title:
        candidates.append(title.split(" | ", 1)[1].strip())
    if title.startswith("OC | "):
        candidates.append(title[len("OC | ") :].strip())
    # Preserve order while removing duplicates/empty values.
    seen: set[str] = set()
    result = []
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def title_prefix(candidate: str) -> str | None:
    """Return the prefix of a title truncated with an ellipsis, if any."""
    for suffix in ("…", "..."):
        if candidate.endswith(suffix):
            prefix = candidate[: -len(suffix)].rstrip()
            if prefix:
                return prefix
    return None


def tab_session_for_title(tabs: list[dict], title: str) -> str | None:
    """Find a tab on the current project, allowing truncated titles.

    An exact match wins.  Otherwise a title ending in an ellipsis matches a
    unique tab whose title starts with that prefix; an ambiguous prefix is
    left unresolved rather than guessing the wrong session.
    """
    exact: list[str] = []
    prefix = title_prefix(title)
    prefixed: list[str] = []
    for tab in tabs:
        if not isinstance(tab, dict):
            continue
        session = tab.get("sessionID")
        tab_title = tab.get("title")
        if not session or not isinstance(tab_title, str):
            continue
        normalized = tab_title.strip()
        if normalized == title:
            if session not in exact:
                exact.append(session)
        elif prefix and normalized.startswith(prefix):
            if session not in prefixed:
                prefixed.append(session)
    if exact:
        return exact[0]
    if len(prefixed) == 1:
        return prefixed[0]
    return None


def opencode_tab_maps() -> list[dict[str, list[dict[str, str]]]]:
    state = Path(
        os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")
    ) / "opencode"
    files = []
    preferred = state / "prod" / "tui" / "tabs.json"
    if preferred.exists():
        files.append(preferred)
    files.extend(sorted(state.glob("*/tui/tabs.json")))
    maps = []
    seen: set[Path] = set()
    for path in files:
        if path in seen:
            continue
        seen.add(path)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("cwd"), dict):
            maps.append(data["cwd"])
    return maps


def opencode_session_from_tabs(cwd: str, title: str) -> str | None:
    paths = [cwd]
    try:
        real = os.path.realpath(cwd)
        if real not in paths:
            paths.append(real)
    except OSError:
        pass

    # Only consult the entry for this pane's project.  Falling back to a
    # same-named tab in another project opens the wrong session when several
    # projects/panes have opencode tabs.
    for cwd_map in opencode_tab_maps():
        for path in paths:
            entry = cwd_map.get(path)
            if not isinstance(entry, dict):
                continue
            session = tab_session_for_title(entry.get("tabs", []), title)
            if session:
                return session
    return None


def opencode_session_from_db(
    title: str, directory: str | None = None
) -> str | None:
    db = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return None

    directories: list[str] = []
    if directory:
        directories.append(directory)
        try:
            real = os.path.realpath(directory)
            if real not in directories:
                directories.append(real)
        except OSError:
            pass

    try:
        for table in ("session_v2", "session"):
            try:
                columns = {
                    row[1] for row in con.execute(f"PRAGMA table_info({table})")
                }
            except sqlite3.Error:
                continue
            if "id" not in columns or "title" not in columns:
                continue
            if directory and "directory" not in columns:
                continue

            dir_clause = ""
            dir_params: list[str] = []
            if directory:
                placeholders = ",".join("?" for _ in directories)
                dir_clause = f" AND directory IN ({placeholders})"
                dir_params = directories

            try:
                row = con.execute(
                    f"SELECT id FROM {table} WHERE title = ?{dir_clause} "
                    "ORDER BY rowid DESC LIMIT 1",
                    (title, *dir_params),
                ).fetchone()
            except sqlite3.Error:
                row = None
            if row:
                return row[0]

            prefix = title_prefix(title)
            if prefix:
                try:
                    rows = con.execute(
                        f"SELECT id FROM {table} "
                        f"WHERE substr(title, 1, ?) = ?{dir_clause} "
                        "ORDER BY rowid DESC",
                        (len(prefix), prefix, *dir_params),
                    ).fetchall()
                except sqlite3.Error:
                    rows = []
                ids = []
                for (session_id,) in rows:
                    if session_id and session_id not in ids:
                        ids.append(session_id)
                if len(ids) == 1:
                    return ids[0]
                if len(ids) > 1:
                    return None
    finally:
        con.close()
    return None


def resolve_opencode_session(pane: dict[str, str]) -> str | None:
    candidates = title_candidates(pane["title"])
    if not candidates:
        return None

    # Prefer the live TUI tab map, which maps the current project directory.
    for candidate in candidates:
        session = opencode_session_from_tabs(pane["cwd"], candidate)
        if session:
            return session

    # The SQLite DB is a slower but stable fallback (titles are session titles).
    # Restrict it to the pane's directory too, so duplicate titles in other
    # projects cannot steal the restore.
    for candidate in candidates:
        session = opencode_session_from_db(candidate, pane["cwd"])
        if session:
            return session
    return None


def append_state_lines(snapshot: Path) -> None:
    original = snapshot.read_text().splitlines()
    saved_keys: set[tuple[str, str, str]] = set()
    for line in original:
        if not line.startswith("pane" + SEP):
            continue
        fields = line.split(SEP)
        if len(fields) >= 6:
            saved_keys.add((fields[1], fields[2], fields[5]))

    children, cmdlines = proc_tree()
    records: list[str] = []
    for pane in list_panes():
        if pane["dead"] == "1":
            continue
        key = pane_signature(pane)
        if key not in saved_keys:
            continue

        cwd_record = {
            "session": pane["session"],
            "window": pane["window"],
            "pane": pane["pane"],
            "path": pane["cwd"],
        }
        records.append("cwd" + SEP + json.dumps(cwd_record, separators=(",", ":")))

        try:
            pane_pid = int(pane["pane_pid"])
        except ValueError:
            continue
        app = detect_app(pane_pid, children, cmdlines)
        if app is None:
            continue
        name, argv = app
        app_record: dict[str, object] = {
            "session": pane["session"],
            "window": pane["window"],
            "pane": pane["pane"],
            "app": name,
            "cwd": pane["cwd"],
        }
        if name == "nvim":
            app_record["args"] = argv
        elif name == "opencode":
            app_record["opencode_session"] = resolve_opencode_session(pane)
        records.append("app" + SEP + json.dumps(app_record, separators=(",", ":")))

    kept = [
        line
        for line in original
        if not line.startswith("cwd" + SEP) and not line.startswith("app" + SEP)
    ]
    kept.extend(records)
    snapshot.write_text("\n".join(kept) + "\n")


def existing_state_file() -> Path:
    return resurrect_dir() / ".restore-existing.json"


def pre_restore() -> None:
    panes = list_panes()
    # A single pane is the temporary scratch session that resurrect may reuse
    # or kill while restoring, so it must not count as an existing pane.
    if len(panes) == 1 and not tmux_option("@resurrect-never-overwrite", ""):
        existing = []
    else:
        existing = [list(pane_signature(pane)) for pane in panes]
    try:
        existing_state_file().write_text(json.dumps(existing))
    except OSError:
        pass


def read_records(snapshot: Path) -> tuple[list[dict], list[dict]]:
    cwds: list[dict] = []
    apps: list[dict] = []
    if not snapshot.exists():
        return cwds, apps
    for line in snapshot.read_text().splitlines():
        try:
            if line.startswith("cwd" + SEP):
                cwds.append(json.loads(line.split(SEP, 1)[1]))
            elif line.startswith("app" + SEP):
                apps.append(json.loads(line.split(SEP, 1)[1]))
        except (ValueError, IndexError):
            continue
    return cwds, apps


def pane_id_for(key: tuple[str, str, str]) -> str | None:
    for pane in list_panes():
        if pane_signature(pane) == key:
            return pane["pane_id"]
    return None


def respawn_pane(pane_id: str, cwd: str | None, command: str) -> bool:
    args = ["respawn-pane", "-k", "-t", pane_id]
    if cwd and os.path.isdir(cwd):
        args.extend(["-c", cwd])
    args.append(command)
    result = tmux(*args, check=False)
    return result.returncode == 0


def resume_shell_command() -> str:
    shell = tmux_option("default-shell", "") or "bash"
    return f"exec {shlex.quote(shell)} -l"


def restore_app(pane_id: str, record: dict, resume_command: str) -> bool:
    app = record.get("app")
    if app == "nvim":
        args = [str(arg) for arg in record.get("args", [])]
        command = shlex.join(["nvim", *args])
    elif app == "opencode":
        parts = ["opencode"]
        session = record.get("opencode_session")
        if session:
            parts.extend(["--session", str(session)])
        command = shlex.join(parts)
    else:
        return False

    # respawn-pane launches the command directly instead of typing into the
    # restored shell: that works even before ble.sh/vi-mode finishes attaching
    # and keeps the requested cwd for both the app and the shell it returns to.
    return respawn_pane(
        pane_id, record.get("cwd"), f"{command}; {resume_command}"
    )


def post_restore() -> None:
    snapshot = last_resurrect_file()
    cwds, apps = read_records(snapshot)
    if not cwds and not apps:
        return

    existing: set[tuple[str, str, str]] = set()
    try:
        raw_existing = json.loads(existing_state_file().read_text())
        existing = {(str(a), str(b), str(c)) for a, b, c in raw_existing}
    except (OSError, ValueError, TypeError):
        pass

    app_keys = {
        (str(record["session"]), str(record["window"]), str(record["pane"]))
        for record in apps
    }
    resume_command = resume_shell_command()

    # Plain shells: fix cwd only if resurrect failed to recreate it.
    for record in cwds:
        key = (str(record["session"]), str(record["window"]), str(record["pane"]))
        if key in existing or key in app_keys:
            continue
        saved_path = record.get("path")
        if not saved_path or not os.path.isdir(saved_path):
            continue
        pane_id = pane_id_for(key)
        if not pane_id:
            continue
        current = tmux(
            "display-message", "-p", "-t", pane_id, "#{pane_current_path}",
            check=False,
        ).stdout.strip()
        if current and os.path.realpath(current) != os.path.realpath(saved_path):
            respawn_pane(pane_id, saved_path, resume_command)

    # Interactive apps: their command includes cd to the saved pane directory.
    for record in apps:
        key = (str(record["session"]), str(record["window"]), str(record["pane"]))
        if key in existing:
            continue
        pane_id = pane_id_for(key)
        if not pane_id:
            continue
        if restore_app(pane_id, record, resume_command) and record.get("app") == "opencode":
            # Give the shared opencode background service a moment to settle
            # when several panes are restored at once.
            time.sleep(0.5)

    try:
        existing_state_file().unlink()
    except OSError:
        pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: tmux-pane-state.py save <snapshot> | pre-restore | post-restore", file=sys.stderr)
        return 2

    action = sys.argv[1]
    if action == "save":
        if len(sys.argv) >= 3:
            snapshot = Path(sys.argv[2])
        else:
            snapshot = last_resurrect_file()
        if snapshot.exists():
            append_state_lines(snapshot)
        return 0
    if action == "pre-restore":
        pre_restore()
        return 0
    if action == "post-restore":
        post_restore()
        return 0
    print(f"unknown action: {action}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
