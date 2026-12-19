param(
    [string]$Arch = "x64"
)

$ErrorActionPreference = "Stop"
uv sync --extra thumbnails
uv run --with pyinstaller pyinstaller `
    --noconfirm `
    --onefile `
    --windowed `
    --collect-all customtkinter `
    --name "mini-ytdl-windows-$Arch" `
    app.py

New-Item -ItemType Directory -Force -Path "dist/release" | Out-Null
Compress-Archive -Force `
    -Path "dist/mini-ytdl-windows-$Arch.exe", "README.md", "LICENSE" `
    -DestinationPath "dist/release/mini-ytdl-windows-$Arch.zip"
