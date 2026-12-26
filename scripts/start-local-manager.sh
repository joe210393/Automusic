#!/bin/zsh
set -euo pipefail
cd /Users/hung-weichen/Automusic
exec .venv/bin/python3.11 -m uvicorn app.ops.local_manager:app --host 127.0.0.1 --port 8793
