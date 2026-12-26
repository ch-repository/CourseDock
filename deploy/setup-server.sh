#!/usr/bin/env bash
# 在服务器上准备 CourseDock 的目录与配置（在项目根目录执行）
set -euo pipefail

cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "错误：未找到 docker，请先安装 Docker Engine。" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "错误：未找到 docker compose 插件，请安装 docker-compose-plugin。" >&2
  exit 1
fi

mkdir -p data uploads media backups

if [ ! -f .env ]; then
  cp .env.example .env
  echo "已根据 .env.example 生成 .env。"
  echo "请先编辑 .env：至少设置 APP_DOMAIN、APP_BASE_URL、ADMIN_PASSWORD、SECRET_KEY，以及需要的飞书提醒配置。"
  echo "编辑完成后运行：docker compose up -d --build"
else
  echo ".env 已存在，保持不变。"
fi

if [ "$(id -u)" -eq 0 ]; then
  chown -R 10001:10001 data uploads media backups
  echo "已把 data/uploads/media/backups 的所有者设为容器用户 10001:10001。"
else
  echo "提示：如果容器启动后报权限错误，请执行："
  echo "  sudo chown -R 10001:10001 data uploads media backups"
fi

echo "目录已准备好：data uploads media backups"
