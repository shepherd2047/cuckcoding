# Right half of the README GIF (the side panel). Run via assets/make_gif.sh, which sets REPO and the output path.
Output "assets/right.mp4"
Set Shell "bash"
Set FontSize 16
Set Width 660
Set Height 650
Set Padding 12
Set Theme "Catppuccin Mocha"
Set Framerate 12

Hide
Type "export CUCKCODING_NO_SOUND=1 HOME=$(mktemp -d) PS1='$ ' && cd REPO && clear"
Enter
Show

Type "python3 -I lib/cc.py demo"
Sleep 800ms
Enter
Sleep 21500ms
