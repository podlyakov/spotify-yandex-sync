#!/bin/sh
# Установка и обновление. Запускать от root из папки репозитория.
set -eu
cd "$(dirname "$0")/.."
D=/opt/playlist-sync
id playlist-sync >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin playlist-sync
mkdir -p "$D"
[ -x "$D/venv/bin/python" ] || python3 -m venv "$D/venv"
"$D/venv/bin/pip" -q install -r requirements.txt
install -m 644 sync.py web.py page.html "$D/"
[ -f "$D/playlists.json" ] || echo '[]' > "$D/playlists.json"
[ -f /etc/playlist-sync.env ] || echo 'PUBLIC_URL=https://example.com' > /etc/playlist-sync.env
install -m 644 deploy/*.service deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now playlist-sync.timer
echo "Готово. Проверь /etc/playlist-sync.env и $D/playlists.json"
