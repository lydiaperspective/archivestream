#!/bin/sh
set -eu

mkdir -p "${CONFIG_DIR:-/config}" "${DOWNLOAD_DIR:-/downloads}"
touch "${CONFIG_DIR:-/config}/aria2.session"

: "${ARIA2_RPC_SECRET:?ARIA2_RPC_SECRET is required}"

aria2c \
  --enable-rpc=true \
  --rpc-listen-all=false \
  --rpc-listen-port=6800 \
  --rpc-secret="${ARIA2_RPC_SECRET}" \
  --rpc-allow-origin-all=false \
  --dir="${DOWNLOAD_DIR:-/downloads}" \
  --input-file="${CONFIG_DIR:-/config}/aria2.session" \
  --save-session="${CONFIG_DIR:-/config}/aria2.session" \
  --save-session-interval=30 \
  --continue=true \
  --allow-overwrite=false \
  --auto-file-renaming=true \
  --max-concurrent-downloads=3 \
  --console-log-level=warn \
  --daemon=true

exec uvicorn app.main:app --host 0.0.0.0 --port 8090
