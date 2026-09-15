#!/usr/bin/env bash
set -euo pipefail

if [[ ! -d .venv ]]; then
    python3 -m venv .venv
fi

source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

if [[ ! -d node_modules ]]; then
    npm install
fi

npm run build

echo "Serving the site at http://localhost:8000"
python3 -m http.server 8000