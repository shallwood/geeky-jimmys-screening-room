#!/bin/sh
# Run through sudo sh booth migrate-cache from streaming-console.
set -eu
cd "$(dirname "$0")/../streaming-host"
booth(){ sh ../streaming-console/booth "$@"; }
fail(){ echo "$*" >&2; exit 1; }
dest=/mnt/storage/streaming-cache
[ "$(id -u)" = 0 ] || fail 'Run sudo sh booth migrate-cache'
[ -f .env ] || fail 'Missing streaming-host/.env'
[ "$(stat -c %d /mnt/storage)" != "$(stat -c %d /)" ] || fail 'Storage is on the root filesystem or not mounted'
[ ! -L "$dest" ] || fail 'Expected a real cache directory'
if [ ! -d "$dest" ]; then install -d -m 700 -o 1000 -g 1000 "$dest"; fi
[ "$(stat -c %d "$dest")" = "$(stat -c %d /mnt/storage)" ] || fail 'Unexpected destination filesystem'
cid=$(booth ps -aq screening-stream)
[ -n "$cid" ] || fail 'No existing booth container found'
volume=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/booth-cache"}}{{.Name}}{{end}}{{end}}' "$cid")
[ -n "$volume" ] || fail 'Existing cache volume not found'
image=$(docker inspect -f '{{.Image}}' "$cid")
echo 'Current Docker volume and destination'
df -h "$(docker volume inspect -f '{{.Mountpoint}}' "$volume")" "$dest"
transfer(){
  docker run --rm -i --network none --read-only --cap-drop ALL --user 1000:1000 \
    --mount "type=volume,src=$volume,dst=/old" --mount "type=bind,src=$dest,dst=/new" \
    "$image" python -B - "$1" < migrate_media.py
}
transfer check
if ! grep -q '^BOOTH_STORAGE_CACHE=1$' .env; then
  booth stop screening-stream
  trap 'echo "Migration interrupted. Original state volume retained. Check the error before retrying." >&2' EXIT
  transfer move
  printf '\nBOOTH_STORAGE_CACHE=1\n' >> .env
  trap - EXIT
fi
booth config --quiet
booth up -d --build screening-stream
booth exec -T screening-stream python -B -c 'import os,prepare,shutil
p=prepare.Preparation().cache
assert str(p)=="/media-cache" and os.access(p,os.W_OK)
print("Media cache",p,"free GiB",round(shutil.disk_usage(p).free/1024**3,1))'
