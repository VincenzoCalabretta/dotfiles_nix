{ lib, pkgs, ... }:

let
  inherit (pkgs) tmuxPlugins;
  resurrect = tmuxPlugins.resurrect;
  continuum = tmuxPlugins.continuum;

  # tmux 3.8 has an upstream crash (issue #5728): killing the session/window
  # containing a choose-tree pane from that pane's prompt (prefix w, x, y)
  # destroys the pane's window and then mode_tree_draw() dereferences the NULL
  # wp->window, killing the whole server and every session. Fixed in 3.8a.
  # Keep this override only until nixpkgs ships 3.8a or newer.
  tmux =
    if lib.versionAtLeast pkgs.tmux.version "3.8a" then
      pkgs.tmux
    else
      pkgs.tmux.overrideAttrs (_: {
        version = "3.8a";
        src = pkgs.fetchFromGitHub {
          owner = "tmux";
          repo = "tmux";
          tag = "3.8a";
          hash = "sha256-mRgO/v2xjkkzmH5PjkQXJ3yjW4JzDM7ocHID/O/1cM8=";
        };
      });

  # Copy the helper scripts into the Nix store and point tmux.conf at this
  # immutable store path by absolute path. The tmux server started by systemd
  # has a minimal PATH (it does not source shell profiles), so bare command
  # names like `tmux-sessionizer` fail inside bindings; relying on
  # ~/.config/tmux/scripts also only works while home-manager's generation is
  # linked. The store path is stable for a given script tree and works in both
  # cases.
  tmuxScriptsSource = ../dotfiles/tmux/scripts;
  tmuxScripts = "${tmuxScriptsSource}";
  tmuxConf = lib.replaceStrings
    [ "@TMUX_SCRIPTS@" "@TMUX@" ]
    [ tmuxScripts "${tmux}" ]
    (builtins.readFile ../dotfiles/tmux/tmux.conf);

  # tmux-resurrect's scripts call tmux, coreutils, grep/sed/awk, tar/gzip, ps
  # etc. through PATH. A systemd user service starts with a minimal PATH, so
  # prepend what they need; the tmux server (and its panes/plugins) inherit it.
  # Helper scripts invoked by bindings also rely on these runtime tools.
  tmuxRuntimePath = lib.makeBinPath [
    tmux
    pkgs.bash
    pkgs.coreutils
    pkgs.gnugrep
    pkgs.gnused
    pkgs.gawk
    pkgs.findutils
    pkgs.gnutar
    pkgs.gzip
    pkgs.procps
    # tmux-sessionizer / tmux-cht.sh / randr_toggle_displays.py dependencies
    pkgs.fzf
    pkgs.python3
    pkgs.direnv
    pkgs.xrandr
    pkgs.xclip
    pkgs.curl
    pkgs.less
  ];

  # Idempotent start/stop wrappers for the user service. Starting while a
  # server is already running (e.g. during home-manager activation) must not
  # create an extra session. Stopping saves the latest layout before killing
  # the server so the next boot restores the current state, not just the last
  # periodic autosave.
  tmuxStart = pkgs.writeShellScript "tmux-start" ''
    unset TMUX
    export PATH="${tmuxRuntimePath}:$PATH"
    if ${tmux}/bin/tmux has-session 2>/dev/null; then
      exit 0
    fi
    exec ${tmux}/bin/tmux new-session -d
  '';

  tmuxStop = pkgs.writeShellScript "tmux-save-and-stop" ''
    unset TMUX
    export PATH="${tmuxRuntimePath}:$PATH"
    if ${tmux}/bin/tmux has-session 2>/dev/null; then
      ${resurrect}/share/tmux-plugins/resurrect/scripts/save.sh quiet >/dev/null 2>&1 || true
      ${tmux}/bin/tmux kill-server 2>/dev/null || true
    fi
  '';

  # Wrapper around resurrect's restore script. The session renumber hook skips
  # renames while @tmux-restoring is set, so explicitly named sessions in the
  # saved layout (including a legacy "0") keep their names during restore.
  tmuxRestore = pkgs.writeShellScript "tmux-restore" ''
    export PATH="${tmuxRuntimePath}:$PATH"
    ${tmux}/bin/tmux set-option -g @tmux-restoring 1
    ${resurrect}/share/tmux-plugins/resurrect/scripts/restore.sh "$@"
    rc=$?
    ${tmux}/bin/tmux set-option -gu @tmux-restoring
    exit "$rc"
  '';
in
{
  home.packages = with pkgs; [
    tmux
    # tmux.conf and scripts reference these:
    python3        # randr_toggle_displays.py popup
    xrandr         # display switch script
    libnotify      # notify-send in tmux-nrdp
    # xclip + fzf are shared (see home.nix).
  ];

  xdg.configFile."tmux/tmux.conf".text = ''
    set-option -g default-shell ${pkgs.bash}/bin/bash
    # No leading "exec": resurrect prepends "exec" itself when replaying pane
    # contents ("cat …; exec $default-command"), and "exec exec …" makes the
    # restored pane exit immediately, taking the whole restored session with it.
    set-option -g default-command "${pkgs.bash}/bin/bash -l"

    # tmux-resurrect + tmux-continuum: persist session/window/pane layout and
    # scrollback across tmux server restarts and machine reboots.
    set -g @continuum-restore 'on'
    set -g @continuum-save-interval '5'
    # tmux-continuum otherwise runs `systemctl --user disable tmux.service` at
    # plugin load. The tmux.service unit below is declarative, so keep
    # continuum's boot integration enabled to stop it disabling our unit.
    set -g @continuum-boot 'on'
    set -g @resurrect-capture-pane-contents 'on'
    # tmux-resurrect's generic process restore cannot reconstruct Nix-wrapped
    # commands or TUI state. Disable it; tmux-pane-state.py records raw pane
    # cwd, replays nvim with its file arguments, and reopens the exact
    # opencode session/tab in the pane where it was running.
    set -g @resurrect-processes 'false'
    set -g @resurrect-hook-post-save-layout '${tmuxScripts}/tmux-pane-state.py save'
    set -g @resurrect-hook-pre-restore-all '${tmuxScripts}/tmux-pane-state.py pre-restore'
    set -g @resurrect-hook-post-restore-all '${tmuxScripts}/tmux-pane-state.py post-restore'
    run-shell ${resurrect}/share/tmux-plugins/resurrect/resurrect.tmux
    set -g @resurrect-restore-script-path ${tmuxRestore}
    bind-key C-r run-shell ${tmuxRestore}
    # -b: continuum spawns a background restore (sleep 1); without -b tmux
    # waits on it while sourcing the config, so the first client's new-session
    # runs after restore and leaves an extra unnamed session behind.
    run-shell -b ${continuum}/share/tmux-plugins/continuum/continuum.tmux
  '' + tmuxConf;

  xdg.configFile."tmux/tmux_i3_like.conf".source =
    ../dotfiles/tmux/tmux_i3_like.conf;

  xdg.configFile."tmux/scripts".source =
    tmuxScripts;

  # Data files for tmux-cht.sh cheatsheet script
  home.file.".tmux-cht-languages".source =
    ../dotfiles/tmux/tmux-cht-languages;
  home.file.".tmux-cht-command".source =
    ../dotfiles/tmux/tmux-cht-command;

  # Start the tmux server at login so continuum restores the saved sessions
  # without waiting for a terminal to be opened. Name matches the unit that
  # tmux-continuum's @continuum-boot integration expects (tmux.service).
  systemd.user.services.tmux = {
    Unit = {
      Description = "tmux server with resurrect/continuum session persistence";
      Documentation = [ "man:tmux(1)" ];
    };
    Service = {
      Type = "oneshot";
      RemainAfterExit = true;
      Environment = [ "DISPLAY=:0" ];
      ExecStart = "${tmuxStart}";
      ExecStop = "${tmuxStop}";
    };
    Install.WantedBy = [ "default.target" ];
  };
}
