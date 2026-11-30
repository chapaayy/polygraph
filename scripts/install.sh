#!/usr/bin/env bash
# Initial install and repeat of the same committed release only.
set -euo pipefail
umask 077
if [[ $EUID != 0 ]]; then echo "Run with sudo" >&2; exit 1; fi
: "${DOMAIN:?set DOMAIN}"
BASE="${INSTALL_ROOT:-/opt/print}"
STORAGE="${STORAGE_ROOT:-$BASE/storage}"
REQUIRE_MOUNT="${REQUIRE_MOUNT:-0}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$SRC"
export PYTHONDONTWRITEBYTECODE=1
python3 -c 'from infrastructure.host.settings import canonical,domain; import sys; canonical(sys.argv[1]);canonical(sys.argv[2]);domain(sys.argv[3])' "$BASE" "$STORAGE" "$DOMAIN"
[[ "$REQUIRE_MOUNT" == 0 || "$REQUIRE_MOUNT" == 1 ]]
if [[ "$REQUIRE_MOUNT" == 1 ]]; then mountpoint -q "$STORAGE" || { echo "Required mount absent" >&2; exit 1; }; fi
# Before package or image writes, protect OS headroom.
python3 -c 'from infrastructure.host.preflight import check;check([("/",2*1024**3,50000)])'
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
    . /etc/os-release
    [[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || { echo "Ubuntu 24.04 required" >&2; exit 1; }
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2
fi
if ! command -v gpg >/dev/null; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y gnupg
fi
systemctl enable --now docker
# Do not install on top of a competing reverse proxy. Repeat of own service allowed.
if [[ ! -f "$BASE/config/deployment.env" ]]; then
    if ss -H -ltn '( sport = :80 or sport = :443 )' | grep -q .; then
        echo "80/443 already in use; existing proxy routing must be agreed" >&2; exit 1
    fi
fi
SHA="$(git -c safe.directory="$SRC" rev-parse HEAD)"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]
args=()
if [[ "$REQUIRE_MOUNT" == 1 ]]; then args+=(--require-mount); fi
python3 -m infrastructure.host.provision --install "$BASE" --storage "$STORAGE" --domain "$DOMAIN" --release "$SHA" "${args[@]}"
CONFIG="$BASE/config/deployment.env"
RESTORE_PREPARE="${RESTORE_PREPARE:-0}"
if [[ "$RESTORE_PREPARE" == 1 ]]; then
    [[ -f "$BASE/config/restore-in-progress" ]] || { echo "Missing offline restore intent" >&2; exit 1; }
    ! systemctl is-active --quiet polygraph.service || exit 1
elif [[ -e "$BASE/config/restore-in-progress" ]]; then
    echo "Offline restore incomplete; do not start" >&2; exit 1
fi
python3 -m infrastructure.host.preflight --config "$CONFIG" --mode install
mkdir -p "$BASE/releases"
RELEASE="$BASE/releases/$SHA"
if [[ ! -d "$RELEASE" ]]; then
    STAGING="$BASE/releases/.$SHA.install"
    [[ ! -e "$STAGING" ]] || { echo "Interrupted release staging; inspect manually" >&2; exit 1; }
    mkdir "$STAGING"
    git -c safe.directory="$SRC" archive "$SHA" | tar -x -C "$STAGING"
    mv -T "$STAGING" "$RELEASE"
fi
if [[ -L "$BASE/current" ]]; then
    [[ "$(readlink "$BASE/current")" == "$RELEASE" ]] || { echo "Use updater to change releases" >&2; exit 1; }
elif [[ ! -e "$BASE/current" ]]; then
    ln -s "$RELEASE" "$BASE/current"
else
    echo "Unexpected current path" >&2; exit 1
fi
cd "$RELEASE"
# Never rebuild an already installed identical release during repeat install.
if ! docker image inspect "polygraph-api:$SHA" "polygraph-caddy:$SHA" >/dev/null 2>&1; then
    docker compose --env-file "$CONFIG" --env-file "$BASE/config/storage-policy.env" build
fi
# Pull the exact pinned PostgreSQL image before the timed service start.
# A slow registry/unpack must not consume the real readiness deadline.
PG_IMAGE="$(docker compose --env-file "$CONFIG" --env-file "$BASE/config/storage-policy.env" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["postgres"]["image"])')"
[[ "$PG_IMAGE" =~ ^postgres:16\.9-bookworm@sha256:[0-9a-f]{64}$ ]]
if ! docker image inspect "$PG_IMAGE" >/dev/null 2>&1; then
    python3 -m infrastructure.host.preflight --config "$CONFIG" --mode install
    docker compose --env-file "$CONFIG" --env-file "$BASE/config/storage-policy.env" pull postgres
fi
docker image inspect "$PG_IMAGE" >/dev/null
# Independent host guard; /run is tmpfs, no persistent telemetry log.
for name in polygraph-storage-guard.service polygraph-storage-guard.timer polygraph-storage-watch.service polygraph-backup.service polygraph-backup.timer polygraph-updater.service polygraph-updater.timer; do
    target="/etc/systemd/system/$name"
    template="$RELEASE/infrastructure/systemd/$name"
    temp="$(mktemp /etc/systemd/system/.polygraph-guard.XXXXXX)"
    sed -e "s|@BASE@|$BASE|g" -e "s|@CONFIG@|$CONFIG|g" "$template" > "$temp"
    chmod 644 "$temp"
    if [[ -e "$target" ]] && ! cmp -s "$temp" "$target"; then
        rm -f "$temp"; echo "Existing guard unit differs" >&2; exit 1
    fi
    if [[ ! -e "$target" ]]; then mv "$temp" "$target"; else rm -f "$temp"; fi
done
systemctl daemon-reload
systemctl enable --now polygraph-storage-guard.timer polygraph-storage-watch.service
systemctl start polygraph-storage-guard.service
UNIT=/etc/systemd/system/polygraph.service
TMPUNIT="$(mktemp /etc/systemd/system/.polygraph.XXXXXX)"
trap 'rm -f "$TMPUNIT"' EXIT
cat > "$TMPUNIT" <<EOF
[Unit]
Description=Polygraph
Requires=docker.service
Wants=polygraph-storage-guard.service polygraph-storage-guard.timer
After=docker.service network-online.target polygraph-storage-guard.service
Wants=network-online.target
PartOf=docker.service
RequiresMountsFor=$STORAGE
[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$BASE/current
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStartPre=/usr/bin/test ! -e $BASE/config/restore-in-progress
ExecStartPre=/usr/bin/test ! -e $BASE/config/update-in-progress
ExecStartPre=/usr/bin/python3 -m infrastructure.host.preflight --config $CONFIG --mode start
ExecStartPre=/usr/bin/test -r /run/polygraph-host/guard.json
ExecStart=/usr/bin/docker compose --env-file $CONFIG --env-file $BASE/config/storage-policy.env up -d --no-build --pull never --wait --wait-timeout 180
ExecStop=/usr/bin/docker compose --env-file $CONFIG stop
TimeoutStartSec=240
TimeoutStopSec=90
[Install]
WantedBy=multi-user.target
EOF
chmod 644 "$TMPUNIT"
if [[ -e "$UNIT" ]] && ! cmp -s "$TMPUNIT" "$UNIT"; then
    echo "Existing systemd unit differs; inspect before replacing" >&2; exit 1
fi
if [[ ! -e "$UNIT" ]]; then mv "$TMPUNIT" "$UNIT"; fi
systemctl daemon-reload
if [[ "$RESTORE_PREPARE" == 1 ]]; then
    echo POLYGRAPH_RESTORE_PREPARED
    exit 0
fi
# enable --now may report successful enable despite a failed start.
systemctl enable polygraph.service
systemctl start polygraph.service
systemctl is-active --quiet polygraph.service
dc(){ docker compose --env-file "$CONFIG" --env-file "$BASE/config/storage-policy.env" "$@"; }
for name in postgres api worker caddy; do
    id="$(dc ps -q "$name")"
    [[ -n "$id" ]]
    [[ "$(docker inspect -f '{{.State.Health.Status}}' "$id")" == healthy ]]
done
migration="$(dc ps -aq migrate)"
[[ -n "$migration" ]]
[[ "$(docker inspect -f '{{.State.Status}}:{{.State.ExitCode}}' "$migration")" == exited:0 ]]
systemctl enable --now polygraph-backup.timer polygraph-updater.timer
systemctl is-active --quiet polygraph-backup.timer
systemctl is-active --quiet polygraph-updater.timer
dc ps
echo "POLYGRAPH_INSTALL_OK"
