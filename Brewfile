# Homebrew dependencies for running Automatic Ripping Machine (ARM) natively on macOS.
# Install with: brew bundle

brew "handbrake"
brew "ffmpeg"
brew "libdvdcss"
brew "libdiscid"
brew "lsdvd"
brew "libcdio-paranoia"
brew "flac"
brew "lame"
brew "openjdk" # Optional: required by MakeMKV for Blu-ray BD-J menu/playlist obfuscation
brew "uv" # Python environment & package manager (avoids macOS/Homebrew PEP 668 pip restrictions)

# MakeMKV is required for Blu-ray and protected DVD ripping, but Homebrew disabled
# `cask "makemkv"` on 2026-09-01 due to macOS Gatekeeper checks.
# Download MakeMKV directly from https://www.makemkv.com/download/ and drag
# MakeMKV.app into /Applications/MakeMKV.app.
