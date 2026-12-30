#!/bin/sh
# live.sh [arguments of live.py]: the live page from a container, for Windows (Git Bash), macOS and Linux with Docker.
#   tools/unit_emulator/live.sh GBR_IR_13_14.img --pos 51.3905,0.1050
#   tools/unit_emulator/live.sh GBR_IR_13_14.img --car full        (with telephone and TV; live.py --help lists the rest)
# Then open http://127.0.0.1:8377/ (PORT=... for another port). Ctrl-C ends it. DATASET=directory with the images,
# IMAGE= and NAME= name the Docker image and the container.
set -e
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
data=${DATASET:-$repo/dataset}
port=${PORT:-8377}
image=${IMAGE:-opencarin-unit}
export MSYS_NO_PATHCONV=1
if command -v cygpath >/dev/null 2>&1; then here=$(cygpath -w "$here"); repo=$(cygpath -w "$repo"); data=$(cygpath -w "$data"); fi
docker build -q -t "$image" "$here" >/dev/null
[ -t 0 ] && tty=-it || tty=-i
echo "http://127.0.0.1:$port/"
exec docker run --rm $tty --init --name "${NAME:-opencarin-unit}" -p "127.0.0.1:$port:8377" -v "$repo:/repo" -v "$data:/repo/dataset:ro" -w /repo "$image" \
  sh -c 'make -s -C tools/unit_emulator && exec python tools/unit_emulator/live.py --bind 0.0.0.0 "$@"' live "$@"
