#!/bin/sh
# Rebuild assets/demo-side-panel.gif: record the chat (left) and the side panel (right) with vhs, then join them.
set -e
REPO=$(cd "$(dirname "$0")/.." && pwd)
export CUCKCODING_NO_SOUND=1
T=$(mktemp -d)
cd "$REPO"
for n in chat side-panel; do
  sed -E "s#REPO#$REPO#g; s#assets/(left|right).mp4#$T/\\1.mp4#" "assets/$n.tape" > "$T/$n.tape"
  vhs "$T/$n.tape"
done
ffmpeg -y -loglevel error -i "$T/left.mp4" -i "$T/right.mp4" -filter_complex \
  "[0:v]pad=iw+4:ih:0:0:color=0x45475a[l];[l][1:v]hstack=inputs=2,fps=12,split[a][b];[a]palettegen[p];[b][p]paletteuse" \
  assets/demo-side-panel.gif
gifsicle -O3 --batch assets/demo-side-panel.gif
rm -rf "$T"
ls -l assets/demo-side-panel.gif
