#!/bin/sh
# Existing full-stack volumes already contain config/, log/ and screenshot/.
set -eu
mkdir -p /data/config /data/log /data/screenshot
cp -n /opt/alas-defaults/* config/
if [ ! -f config/deploy.yaml ]; then
    cp /opt/alas-defaults/deploy.template-linux.yaml config/deploy.yaml
fi
if [ ! -f config/alas.json ]; then
    sed 's/"Serial": "auto"/"Serial": "redroid:5555"/' config/template.json > config/alas.json.tmp
    grep -q '"Serial": "redroid:5555"' config/alas.json.tmp
    mv config/alas.json.tmp config/alas.json
fi
exec python gui.py
