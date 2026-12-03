#!/bin/bash
# Установка сборщика входящих на VPS Антона. Не трогает headscale, tailscaled, mf, iptables и занятые порты.
# Слушает только адрес Tailscale 100.64.0.1:8787, память ограничена 150 МБ.
# Повторный запуск = обновление: ключ и токен берутся уже сохранённые, ничего вводить не надо.
set -e
BR=claude/project-thread-zhjtys
RAW=https://raw.githubusercontent.com/antoshka-maker/proby/$BR/sborshik-server
echo "== 1/5 пакеты (python3, python3-cryptography)"
export DEBIAN_FRONTEND=noninteractive
python3 -c "import cryptography" 2>/dev/null || { apt-get update -qq && apt-get install -y -qq python3 python3-cryptography >/dev/null; }
echo "== 2/5 пользователь и папки"
id sborshik >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin sborshik
mkdir -p /opt/sborshik /etc/sborshik /var/lib/sborshik
chown sborshik:sborshik /var/lib/sborshik && chmod 700 /var/lib/sborshik
curl -fsSL "$RAW/sborshik_srv.py" -o /opt/sborshik/sborshik_srv.py
curl -fsSL "$RAW/zapusk.py" -o /opt/sborshik/zapusk.py
rm -rf /var/lib/sborshik/kod   # самообновлённую копию заменяет установленная
curl -fsSL "$RAW/sborshik.service" -o /etc/systemd/system/sborshik.service
echo "== 3/5 ключ шифрования"
stty icrnl </dev/tty 2>/dev/null || true
[ -n "$SB_KEY" ] && echo "$SB_KEY" | tr -d ' \r\n' > /etc/sborshik/klyuch.txt
if [ -s /etc/sborshik/klyuch.txt ]; then tr -d ' \r\n\357\273\277' < /etc/sborshik/klyuch.txt > /etc/sborshik/k.tmp && mv /etc/sborshik/k.tmp /etc/sborshik/klyuch.txt; fi
if [ ! -s /etc/sborshik/klyuch.txt ]; then
  read -r -s -p "Вставьте ключ из файла klyuch.txt (символы не отображаются) и нажмите Enter: " K </dev/tty; echo
  echo "$K" | tr -d ' \r\n' > /etc/sborshik/klyuch.txt
fi
python3 -c "import base64,sys;assert len(base64.b64decode(open('/etc/sborshik/klyuch.txt').read()))==32" 2>/dev/null || { echo "Ключ не подошёл, запустите ещё раз"; rm -f /etc/sborshik/klyuch.txt; exit 1; }
echo "== 4/5 токен GitHub"
if [ ! -s /etc/sborshik/config.json ]; then
  read -r -s -p "Вставьте токен GitHub (github_pat_...), символы не отображаются, и нажмите Enter: " T </dev/tty; echo
  T=$(echo "$T" | tr -d ' \r\n')
  case "$T" in github_pat_*|ghp_*) ;; *) echo "Это не похоже на токен GitHub, запустите ещё раз"; exit 1;; esac
  python3 - "$T" <<'P'
import json,sys
json.dump({'gh_token': sys.argv[1], 'repo': 'antoshka-maker/proby', 'pr': 6, 'listen': ['100.64.0.1', 8787], 'tg_workflow': 'tg-watch.yml'}, open('/etc/sborshik/config.json', 'w'))
P
fi
chown -R root:sborshik /etc/sborshik && chmod 750 /etc/sborshik && chmod 640 /etc/sborshik/*
echo "== 5/5 запуск"
systemctl daemon-reload
systemctl enable --now sborshik >/dev/null 2>&1
systemctl restart sborshik
sleep 4
systemctl is-active sborshik
cd /tmp && sudo -u sborshik /usr/bin/python3 /opt/sborshik/sborshik_srv.py test-wake || runuser -u sborshik -- /usr/bin/python3 /opt/sborshik/sborshik_srv.py test-wake
free -h | head -2
echo "Готово. Состояние: systemctl status sborshik --no-pager; журнал: tail /var/lib/sborshik/log.txt"
