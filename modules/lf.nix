{ pkgs, ... }:

{
  home.packages = with pkgs; [
    lf
    neovim                       # editor command in lfrc
    # lfrc uses these external commands.
    # file, unzip, unrar, p7zip are shared (see home.nix).
    gnutar
    gzip
    xz
    bzip2
    xdg-utils                    # xdg-open
    perlPackages.FileMimeInfo    # provides `mimeopen`
  ];

  xdg.configFile."lf".source = ../dotfiles/lf;
}
