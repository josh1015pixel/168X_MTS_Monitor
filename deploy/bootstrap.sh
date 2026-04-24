#!/usr/bin/env bash
#
# Bootstrap script for a fresh Debian/Ubuntu VPS.
# Run as root (or via sudo).
#
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/mts-monitor}
ETC_DIR=${ETC_DIR:-/etc/mts}
LIB_DIR=${LIB_DIR:-/var/lib/mts}
AUDIO_DIR="$LIB_DIR/audio"
SVC_USER=${SVC_USER:-mts}

if [[ $EUID -ne 0 ]]; then
    echo "Run as root (sudo bash deploy/bootstrap.sh)"
    exit 1
fi

echo "==> Installing system packages"
apt-get update -y
apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip \
    ffmpeg \
    ca-certificates curl git

# yt-dlp from PyPI is newer than Debian's; install via pipx-lite.
if ! command -v yt-dlp >/dev/null; then
    echo "==> Installing yt-dlp (via pip)"
    pip3 install --break-system-packages yt-dlp
fi

echo "==> Creating service user: $SVC_USER"
id -u "$SVC_USER" >/dev/null 2>&1 || \
    useradd --system --shell /usr/sbin/nologin --home-dir "$APP_DIR" "$SVC_USER"

echo "==> Creating directories"
mkdir -p "$APP_DIR" "$ETC_DIR" "$AUDIO_DIR"
chown -R "$SVC_USER:$SVC_USER" "$APP_DIR" "$LIB_DIR"
chmod 700 "$ETC_DIR"

echo "==> Installing uv for $SVC_USER"
sudo -u "$SVC_USER" bash -c 'pip3 install --user --break-system-packages uv || true'

echo "==> Note: Playwright Chromium system deps will be installed by running:"
echo "        sudo -u $SVC_USER bash -c 'cd $APP_DIR && ~/.local/bin/uv run playwright install-deps chromium'"
echo "    then:"
echo "        sudo -u $SVC_USER bash -c 'cd $APP_DIR && ~/.local/bin/uv run playwright install chromium'"
echo "    (these need to run AFTER uv sync has populated .venv — see step 4 below.)"

cat <<EOF

==============================================================
Next steps (run manually):

  1. Sync source into $APP_DIR (from your dev machine):
         rsync -avz --exclude '.venv' --exclude '.git' \\
             /Users/you/Documents/MTS\\ Monitor/  vps:$APP_DIR/

  2. Copy cookies:
         scp cookies.txt vps:$ETC_DIR/cookies.txt
         ssh vps 'chown $SVC_USER:$SVC_USER $ETC_DIR/cookies.txt && chmod 600 $ETC_DIR/cookies.txt'

  3. Copy env file:
         cp $APP_DIR/deploy/env.example $ETC_DIR/env
         # then edit $ETC_DIR/env with real credentials
         chown $SVC_USER:$SVC_USER $ETC_DIR/env
         chmod 600 $ETC_DIR/env

  4. Install Python deps:
         sudo -u $SVC_USER bash -c "cd $APP_DIR && ~/.local/bin/uv sync"

  4a. Install Playwright Chromium + system deps (~300MB):
         sudo -u $SVC_USER bash -c "cd $APP_DIR && ~/.local/bin/uv run playwright install-deps chromium"
         sudo -u $SVC_USER bash -c "cd $APP_DIR && ~/.local/bin/uv run playwright install chromium"

  5. Install systemd unit:
         cp $APP_DIR/deploy/mts-monitor.service /etc/systemd/system/
         systemctl daemon-reload
         systemctl enable --now mts-monitor
         systemctl status mts-monitor
         journalctl -u mts-monitor -f
==============================================================

EOF
