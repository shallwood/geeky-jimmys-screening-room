#!/bin/sh
set -eu
python3 "$(dirname "$0")/sync-worker.py" --check
cd "$(dirname "$0")/streaming-host"
mkdir -p test-media
if [ ! -e test-media/sample.mp4 ]; then
  ffmpeg -nostdin -v error -n -f lavfi -i color=blue:size=320x180:rate=10 -f lavfi -i anullsrc=r=44100:cl=stereo -t 300 -c:v libx264 -g 20 -c:a aac -movflags +faststart test-media/sample.mp4
fi
python3 -B -m unittest -q
cd ../streaming-console
python3 -B -m unittest -q
