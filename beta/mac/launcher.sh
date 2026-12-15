#!/bin/bash
# FLOW.app/Contents/MacOS/FLOW: the Mac launcher (the Windows one is launcher.c).
# Starts the backend and the sensor agent with no windows, opens the app, and
# stops both when the app quits. The app bundle can be read-only (macOS runs
# downloaded apps from a hidden copy), so all data lives in
#   ~/Library/Application Support/FLOW   (database, .env, study outbox)
# and logs in ~/Library/Logs/FLOW.
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
RT="$RES/runtime"
PY="$RT/python/bin/python3"
DATA="$HOME/Library/Application Support/FLOW"
LOGS="$HOME/Library/Logs/FLOW"
mkdir -p "$DATA" "$LOGS"

alert() {
  /usr/bin/osascript -e "display alert \"FLOW\" message \"$1\" as critical" >/dev/null 2>&1
}

if [ ! -x "$PY" ] || [ ! -d "$RES/flow.app" ]; then
  alert "FLOW is missing some of its files. Unzip the whole download again."
  exit 1
fi

# Already running: just bring the window back.
if /usr/bin/curl -s -m 1 http://127.0.0.1:8002/api/ping >/dev/null 2>&1; then
  /usr/bin/open "$RES/flow.app"
  exit 0
fi

# First start: this copy's settings (participant code, sheet URL, secret).
[ -f "$DATA/.env" ] || cp "$RT/backend/.env" "$DATA/.env"

export PYTHONPATH="$RT/backend"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONDONTWRITEBYTECODE=1
export FLOW_DATA_DIR="$DATA"
export FLOW_AGENT_CODE_FILE="$DATA/agent_code.txt"
cd "$DATA" || exit 1                       # .env and flow.db are found here

if ! "$PY" -m migrations.run_all >>"$LOGS/backend.log" 2>&1; then
  alert "FLOW could not set up its database. Please send the folder ~/Library/Logs/FLOW to the study team."
  exit 1
fi

"$PY" -m uvicorn main:app --host 127.0.0.1 --port 8002 >>"$LOGS/backend.log" 2>&1 &
SERVER=$!
"$PY" -m agent.main >>"$LOGS/agent.log" 2>&1 &
AGENT=$!
trap 'kill $SERVER $AGENT 2>/dev/null; wait 2>/dev/null' EXIT INT TERM

up=0
for _ in $(seq 1 120); do
  kill -0 $SERVER 2>/dev/null || break      # it crashed
  if /usr/bin/curl -s -m 1 http://127.0.0.1:8002/api/ping >/dev/null 2>&1; then up=1; break; fi
  sleep 0.5
done
if [ $up -ne 1 ]; then
  alert "FLOW could not start. If another copy of FLOW is open, quit it and try again. Otherwise please send the folder ~/Library/Logs/FLOW to the study team."
  exit 1
fi

# Run the app as our child, so quitting it stops the backend and agent (trap above).
"$RES/flow.app/Contents/MacOS/flow"
