# Re-record: vhs assets/demo.tape (replace REPO with this repo path; needs a prepared /tmp/cuckdemo project + events.jsonl)
Output assets/demo.gif
Set Shell "bash"
Set FontSize 16
Set Width 1200
Set Height 640
Set Padding 12
Set Theme "Catppuccin Mocha"
Set Framerate 12
Set TypingSpeed 40ms

Hide
Type "export HOME=/tmp/cuckdemo PS1='$ ' CUCKCODING_HOME=/tmp/cuckdemo/.cuckcoding CUCKCODING_EVENTS=/tmp/cuckdemo/events.jsonl && cd ~/project && clear"
Enter
Type "export PATH=$PATH:REPO/bin"
Enter
Type "clear"
Enter
Show

Type "cuckcoding --replay 30"
Sleep 600ms
Enter
Sleep 30s
Type "q"
Sleep 500ms
