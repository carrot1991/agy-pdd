#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_NAME="agy-pdd"
LEGACY_PLUGIN_NAME="plan-dev-review"
GLOBAL_PLUGINS_DIR="${HOME}/.gemini/config/plugins"
TARGET_LINK="${GLOBAL_PLUGINS_DIR}/${PLUGIN_NAME}"
LEGACY_LINK="${GLOBAL_PLUGINS_DIR}/${LEGACY_PLUGIN_NAME}"

echo "[1/3] 校验插件结构与测试..."
python3 "${PLUGIN_DIR}/scripts/validate_plugin.py"

echo "[2/3] 安装到 Antigravity 全局插件目录: ${TARGET_LINK}"
mkdir -p "${GLOBAL_PLUGINS_DIR}"

if [ -L "${TARGET_LINK}" ]; then
  rm "${TARGET_LINK}"
elif [ -e "${TARGET_LINK}" ]; then
  BACKUP="${TARGET_LINK}.bak.$(date +%Y%m%d%H%M%S)"
  echo "检测到已有同名目录，备份至: ${BACKUP}"
  mv "${TARGET_LINK}" "${BACKUP}"
fi

if [ -L "${LEGACY_LINK}" ]; then
  echo "清理旧版软链: ${LEGACY_LINK}"
  rm "${LEGACY_LINK}"
fi

ln -s "${PLUGIN_DIR}" "${TARGET_LINK}"

if command -v agy >/dev/null 2>&1; then
  echo "[3/3] 检测到 agy CLI，执行官方严格校验..."
  agy plugin validate --strict "${PLUGIN_DIR}" || true
else
  echo "[3/3] 软链安装完成（未检测到 agy CLI，已直接写入全局插件目录）。"
fi

echo ""
echo "安装完成！请打开或重启 Antigravity Desktop App，进入左侧 Customizations > Installed 确认 'AGY PDD（反重力拼多多）' 已启用。"
