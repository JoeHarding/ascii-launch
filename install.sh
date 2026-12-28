#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
TARGET="$SCRIPT_DIR/ascii_launch.py"
LINK="$BIN_DIR/ascii-launch"

chmod +x "$TARGET"
mkdir -p "$BIN_DIR"
ln -sfn "$TARGET" "$LINK"

echo "Installed $LINK -> $TARGET"
echo
echo "Add this to ~/.bashrc (or ~/.zshrc) to wrap your favourite terminal apps:"
cat <<'EOF'

# ASCII launch animation for terminal apps (ASCII_LAUNCH=0 to skip)
for _app in claude hermes agy fastfetch btop; do
  eval "$_app() { ascii-launch $_app \"\$@\"; }"
done
unset _app
EOF
