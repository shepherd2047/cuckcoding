# Left half of the README GIF (the chat with your agent). Run via assets/make_gif.sh.
Output "assets/left.mp4"
Set Shell "bash"
Set FontSize 16
Set Width 540
Set Height 650
Set Padding 12
Set Theme "Catppuccin Mocha"
Set Framerate 12

Hide
Type "export PS1='$ ' && cd REPO && clear"
Enter
Show

Type "sh assets/fake_chat.sh"
Enter
Sleep 21500ms
