#!/usr/bin/env bash
set -euo pipefail

ARCH="${1:-$(uname -m)}"
uv sync --extra thumbnails
uv run --with pyinstaller pyinstaller \
    --noconfirm \
    --onefile \
    --windowed \
    --collect-all customtkinter \
    --name "mini-ytdl-linux-${ARCH}" \
    app.py

mkdir -p dist/release
tar -czf "dist/release/mini-ytdl-linux-${ARCH}.tar.gz" \
    -C dist "mini-ytdl-linux-${ARCH}" \
    -C .. README.md LICENSE
