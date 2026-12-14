#!/bin/sh
# Fake agent chat for the README GIF. Plain text on purpose; imitates no real product.
say() { # prefix, text, delay
  printf '%s' "$1"; python3 -c "
import sys,time
for c in sys.argv[1]:
    sys.stdout.write(c); sys.stdout.flush(); time.sleep(float(sys.argv[2]))
print()" "$2" "$3"
}
sleep 0.2
say "you > " "make my hello world better" 0.03
sleep 0.2
say "agent > " "on it. don't touch anything." 0.02
sleep 0.2
say "agent > " "✎ editing hello.py ..." 0.02
sleep 12.5
say "agent > " "done. you're welcome." 0.02
sleep 1
say "you > " "wait what did you do" 0.03
sleep 0.2
say "agent > " "nothing you'd understand. 👍" 0.02
