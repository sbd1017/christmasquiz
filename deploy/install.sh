#!/bin/bash
# Install or update the quiz on the Pi from a checkout of this repository:
#   sudo deploy/install.sh              account, code in /opt/christmasquiz, venv, tests, unit; nothing restarted
#   sudo deploy/install.sh --activate   the same, then enable and (re)start christmasquiz.service
# The first run creates /etc/christmasquiz/env and prints the new host, scorer and display credentials ONCE.
# nginx is not touched here: the /quiz location lives in the mubar.uk site config (README "Cloudflare Tunnel").
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
SRC=$(cd "$(dirname "$0")/.." && pwd)
DEST=/opt/christmasquiz

echo "== account christmasquiz"
id christmasquiz >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin christmasquiz

echo "== code $DEST (root-owned: the service can't change its own code)"
install -d -m 0755 -o root -g root "$DEST"
rsync -rlt --delete --chmod=D755,F644 --exclude .git --exclude .venv --exclude venv --exclude var \
  --exclude .env --exclude __pycache__ --exclude .pytest_cache "$SRC/" "$DEST/"
chown -R root:root "$DEST"
chmod 0755 "$DEST/deploy/install.sh" "$DEST/deploy/christmasquiz-admin"
[ -x "$DEST/venv/bin/python" ] || python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q --disable-pip-version-check -r "$DEST/requirements-dev.txt"

echo "== tests"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
( cd "$DEST" && env -i PATH=/usr/bin:/bin HOME="$T" PYTHONDONTWRITEBYTECODE=1 "$DEST/venv/bin/python" -m pytest -q -p no:cacheprovider \
  --basetemp="$T/pt" )

echo "== settings /etc/christmasquiz/env"
install -d -m 0750 -o root -g christmasquiz /etc/christmasquiz
if [ ! -e /etc/christmasquiz/env ]; then
  install -m 0640 -o root -g christmasquiz "$DEST/deploy/production.env" /etc/christmasquiz/env
  echo "created /etc/christmasquiz/env; new credentials follow (shown once, write them down):"
fi
"$DEST/venv/bin/python" -c "import sys; sys.path.insert(0, '$DEST'); from quiz.cli import main; main(['init-secrets', '--env', '/etc/christmasquiz/env'])"
chown root:christmasquiz /etc/christmasquiz/env; chmod 0640 /etc/christmasquiz/env

echo "== unit and admin command"
install -m 0644 "$DEST/deploy/christmasquiz.service" /etc/systemd/system/christmasquiz.service
install -m 0755 "$DEST/deploy/christmasquiz-admin" /usr/local/sbin/christmasquiz-admin
systemctl daemon-reload

if [ "${1:-}" = "--activate" ]; then
  echo "== (re)starting"
  systemctl enable christmasquiz.service >/dev/null
  systemctl restart christmasquiz.service
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    if curl -fsS http://127.0.0.1:8991/quiz/health >/dev/null 2>&1; then
      echo "christmasquiz.service is up"; exit 0
    fi
  done
  echo "christmasquiz.service did not answer: journalctl -u christmasquiz -n 50" >&2
  exit 1
else
  echo "Installed. Run again with --activate to (re)start the service."
fi
