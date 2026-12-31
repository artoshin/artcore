# Shared by server_public.sh and server_private.sh (sourced, not run).
say() { printf '\n== %s\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

need_root_and_source() {
    [ "$(id -u)" = 0 ] || die "run as root"
    [ -f "$SRC/cli.py" ] && [ -f "$SRC/requirements.lock" ] || die "run this from an unpacked artcore release (…/artcore-vX/deploy/)"
    case "$SRC" in /opt/artcoin*) die "run it from the unpacked release, not from the installed copy in $SRC" ;; esac
}

install_packages() {     # $@: extra packages
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3 python3-venv python3-pip rsync ufw sqlite3 curl ca-certificates build-essential "$@" >/dev/null
    if [ "$(swapon --show --noheadings | wc -l)" = 0 ]; then
        fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
        grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
}

system_user() { id "$1" >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$1"; }

install_code() {         # $1: target folder. The code belongs to root; only the data folders belong to the services
    local app="$1" whl
    mkdir -p "$app"
    rsync -a --delete --exclude /data --exclude /testnet_data --exclude /venv --exclude /.git "$SRC"/ "$app"/
    [ -x "$app/venv/bin/python" ] || python3 -m venv "$app/venv"
    "$app/venv/bin/pip" install -q --upgrade pip
    "$app/venv/bin/pip" install -q --require-hashes -r "$app/requirements.lock"
    # optional: the compiled search, if its wheel lies next to the unpacked release (or WHEEL=/path/to.whl)
    whl="${WHEEL:-$(ls "$SRC"/../artcoin_core-*.whl 2>/dev/null | head -n 1 || true)}"
    if [ -n "$whl" ]; then "$app/venv/bin/pip" install -q --no-deps --force-reinstall "$whl" || echo "note: $whl does not fit this system; mining uses Python"; fi
    chown -R --no-dereference root:root "$app"; chmod -R go-w "$app"
}

data_dir() {             # $1: folder  $2: owner
    install -d -o "$2" -g "$2" -m 750 "$1"; chown -R --no-dereference "$2:$2" "$1"
}

node_unit() {            # $1 unit name  $2 description  $3 app  $4 port  $5 testnet 0/1  $6 data folder  $7 extra lines for [Service]
    cat > "/etc/systemd/system/$1.service" <<UNIT
[Unit]
Description=$2
After=network-online.target
Wants=network-online.target

[Service]
User=artcoin
Group=artcoin
WorkingDirectory=$3
# exactly ONE worker: the node keeps the chain and the mempool in memory (wsgi.py)
ExecStart=$3/venv/bin/gunicorn --workers 1 --threads 32 --timeout 120 --graceful-timeout 25 --bind 127.0.0.1:$4 wsgi:app
Restart=always
RestartSec=5
TimeoutStopSec=60
Environment=PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
Environment=ARTCOIN_PORT=$4 ARTCOIN_TESTNET=$5 ARTCOIN_NO_MINE=1
$7
LimitNOFILE=65536
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$6
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
}

wait_for_node() {        # $1 port
    local i s
    for i in $(seq 60); do
        if s="$(curl -sf "localhost:$1/stats" 2>/dev/null)"; then
            printf '%s' "$s" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("  localhost:%s  ArtCoin %s  %s  block %s  chain id %s" % (sys.argv[1], d.get("version"), "testnet" if d["testnet"] else "mainnet", d["height"], d.get("chain_id")))' "$1"
            return 0
        fi
        sleep 2
    done
    echo "  the node on port $1 does not answer yet: journalctl -u '*artcoin*' -n 50"; return 1
}
