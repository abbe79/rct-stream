#!/bin/sh
# Baut die venv neu auf (z.B. nach einem Python-Update auf dem NAS).
# Aufruf: /path/to/rct/setup_venv.sh
set -e
cd "$(dirname "$0")"

rm -rf .venv
python3 -m venv .venv
# wheel zuerst, damit paho-mqtt als Wheel gebaut wird und nicht per "setup.py install"
.venv/bin/pip install wheel
.venv/bin/pip install -r requirements.txt
echo "Fertig: $(.venv/bin/python --version)"
