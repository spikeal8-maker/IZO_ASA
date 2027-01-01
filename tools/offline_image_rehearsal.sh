#!/usr/bin/env bash
# Linux, local Docker engine. Pass two verified API image IDs, candidate first.
# No production directories, container names, external ports or registry pulls.
set -euo pipefail
[[ $# == 2 && $1 =~ ^sha256:[0-9a-f]{64}$ && $2 =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
[[ $EUID == 0 && $(uname -s) == Linux ]] || exit 2
if [[ $1 == "$2" ]]; then
 echo "REHEARSAL_SCOPE=recreate-only"
else
 echo "REHEARSAL_SCOPE=two-image-rollback"
fi
umask 077
probe="$(dirname -- "$0")/offline_image_rehearsal.py"
test -f "$probe"
unset DOCKER_CONTEXT
export DOCKER_HOST=unix:///var/run/docker.sock
for image in "$1" "$2"; do
 test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image"
done
root=$(mktemp -d /var/tmp/izo-isolated-XXXXXXXX)
finish(){
 python3 -I - "$root" <<'PY'
import os,re,sys,shutil
from pathlib import Path
p=Path(sys.argv[1])
if not (p==p.resolve() and p.parent==Path('/var/tmp') and re.fullmatch(r'izo-isolated-[A-Za-z0-9]{8}',p.name)):
 raise SystemExit("unverified rehearsal cleanup target")
if not (p.stat().st_uid==0 and set(i.name for i in p.iterdir()) <= {'data','media','err'}):
 raise SystemExit("unverified rehearsal cleanup target")
if not (shutil.rmtree.avoids_symlink_attacks):
 raise SystemExit("unverified rehearsal cleanup target")
shutil.rmtree(p)
PY
}
trap finish EXIT
for x in data media; do
 install -d -m 700 -o 10001 -g 10001 "$root/$x"
 printf isolated > "$root/$x/test-only"
 chmod 444 "$root/$x/test-only"
done
test_one(){
 local ref="$1" phase="$2"
 echo "isolated probe $ref $phase"
 if ! docker run -i --pull never --network none --read-only --rm --cpus=1 --memory=1g --pids-limit=100 --user 10001:10001 --security-opt no-new-privileges --cap-drop ALL --tmpfs /tmp:rw,noexec,size=64m --tmpfs /home/izo/secrets:rw,noexec,mode=0700,uid=10001,gid=10001,size=1m -v "$root/data:/home/izo/data:rw" -v "$root/media:/home/izo/media:rw" -e APP_ENV=test -e ENV=test -e MODE=test -e DATABASE_URL=/home/izo/data/app.sqlite3 -e MEDIA_DIR=/home/izo/media -e IZO_SECRET_DIR=/home/izo/secrets -e PYTHONDONTWRITEBYTECODE=1 -e BOT_MODE=disabled -e TELEGRAM_POLLING_ENABLED=false -e MAX_POLLING_ENABLED=false -e MAX_UPDATES_MODE=disabled -e BOT_UPDATES_MODE=disabled -e IZO_PHONE_TTS_PROVIDER=fake -e IZO_POLZA_CATALOG_AUTO_REFRESH=0 -e IZO_POLZA_IMAGE_ADMISSION_ENABLED=0 -e LOCAL_LTX_ENABLED=false -e "IZO_SHADOW_STEP=$phase" --entrypoint python "$ref" - > "$root/err" 2>&1 < "$probe"
 then
 echo "offline probe failed during $phase" >&2
 exit 3
 fi
 grep '^SHADOW_OK' "$root/err"
}
test_one "$1" init
test_one "$1" recreate
test_one "$2" rollback
test_one "$1" recheck
