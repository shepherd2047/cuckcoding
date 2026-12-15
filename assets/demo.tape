# Record the standalone terminal demo. The README's demo.gif shows a separate two-pane session.
# Replace REPO with this repo path, then run `vhs assets/demo.tape`.
# Uses the built-in `cuckcoding demo` in a throwaway HOME so no personal paths show up.
Output assets/terminal-demo.gif
Set Shell "bash"
Set FontSize 16
Set Width 1200
Set Height 640
Set Padding 12
Set Theme "Catppuccin Mocha"
Set Framerate 12
Set TypingSpeed 40ms

Hide
Type "mkdir -p /tmp/cuckdemo/home && export HOME=/tmp/cuckdemo/home TMPDIR=/tmp/cuckdemo PS1='$ ' CUCKCODING_HOME=/tmp/cuckdemo/home/.cuckcoding && rm -rf $CUCKCODING_HOME && cd ~ && export PATH=$PATH:REPO/bin && clear"
Enter
Show

Type "cuckcoding demo"
Sleep 600ms
Enter
Sleep 29s
