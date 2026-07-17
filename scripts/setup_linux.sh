#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIB_DIR="$ROOT/libs/api_lk73_v1.0.1/Python/lbot/libs/linux/linux_x64"
LIB_LINK="$LIB_DIR/liblbot_api.so"
LIB_TARGET="liblbot_api.so.1.0.1"

if [[ -f "$LIB_LINK" && ! -L "$LIB_LINK" ]]; then
  link_text="$(tr -d '\r\n' < "$LIB_LINK")"
  if [[ "$link_text" != "$LIB_TARGET" ]]; then
    echo "Refusing to replace unexpected file: $LIB_LINK" >&2
    exit 1
  fi
  rm "$LIB_LINK"
  ln -s "$LIB_TARGET" "$LIB_LINK"
fi

if [[ ! -e "$LIB_DIR/$LIB_TARGET" ]]; then
  echo "Missing arm SDK library: $LIB_DIR/$LIB_TARGET" >&2
  exit 1
fi

python3 -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"

echo "Setup complete. Configure networking and CAN, then run:"
echo "  $ROOT/.venv/bin/python $ROOT/web_control_two_hands.py"
