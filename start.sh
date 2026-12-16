#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null; then echo 'Install Python 3.11 or later first.'; exit 1; fi
python3 - <<'PY'
import socket
import sys
if sys.version_info < (3, 11):
    sys.exit("Install Python 3.11 or later first.")
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", 8765))
    except OSError as exc:
        sys.exit(f"Cannot start Recruiting Engine on port 8765: {exc}. If the engine is already running, open http://127.0.0.1:8765 or stop its previous Terminal session with Ctrl+C.")
PY
if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
if [[ ! -f .env ]]; then cp .env.example .env; fi
.venv/bin/python -m pip install -r requirements.txt
# Only the server needs Chromium. Never install anything on a visiting computer.
if [[ "${RECRUITING_SKIP_BROWSER_SETUP:-0}" != "1" ]]; then
  if ! .venv/bin/python -m playwright install chromium; then
    echo 'Server Chromium installation failed. Public search and manual PDF import still work.'
  fi
fi
printf '\nOpen http://127.0.0.1:8765 in your browser.\nPress Ctrl+C to stop.\n\n'
exec .venv/bin/python -m uvicorn recruiting.app:app --host 127.0.0.1 --port 8765 --no-access-log
