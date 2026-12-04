#!/usr/bin/env bash
set -euo pipefail

# GoVacation Ubuntu 24.04 一键部署脚本（systemd 托管 + 每日 SQLite 定时备份）
# 用法：sudo bash scripts/deploy_ubuntu.sh [监听端口，默认 18080]

PORT="${1:-18080}"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
SERVICE_NAME="govacation"

echo "==> 项目目录: ${APP_DIR}"
echo "==> 运行用户: ${RUN_USER}"
echo "==> 监听端口: ${PORT}"

apt-get update -y
apt-get install -y python3-venv python3-pip sqlite3

sudo -u "${RUN_USER}" python3 -m venv "${APP_DIR}/.venv"
sudo -u "${RUN_USER}" "${APP_DIR}/.venv/bin/pip" install --upgrade pip
sudo -u "${RUN_USER}" "${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

mkdir -p "${APP_DIR}/data/backups"
chown -R "${RUN_USER}:${RUN_USER}" "${APP_DIR}/data"

cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=GoVacation Personal Leave Tracker
After=network.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${APP_DIR}
Environment="PYTHONUNBUFFERED=1"
ExecStart=${APP_DIR}/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

# 配置每日 03:30 SQLite 在线备份并保留近 30 天
CRON_JOB="30 3 * * * sqlite3 ${APP_DIR}/data/govacation.db \".backup '${APP_DIR}/data/backups/govacation_\$(date +\\%Y\\%m\\%d).db'\" && find ${APP_DIR}/data/backups -name 'govacation_*.db' -mtime +30 -delete"
(sudo -u "${RUN_USER}" crontab -l 2>/dev/null | grep -v "govacation.db"; echo "${CRON_JOB}") | sudo -u "${RUN_USER}" crontab -

echo "==> 部署完成！查看状态: systemctl status ${SERVICE_NAME}"
echo "==> 请确保云厂商安全组与 ufw 已放行 TCP ${PORT} 端口。"
