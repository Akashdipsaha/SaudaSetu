#!/bin/sh
# seed: bring in .env and the contacts, once.   run: start SaudaSetu.
set -eu
umask 077
app=/data/app

if [ ! -d "$app/.git" ]; then
  echo "Getting SaudaSetu from GitHub ..."
  rm -rf /data/new
  git clone --quiet --branch "${SAUDASETU_BRANCH:-main}" "$SAUDASETU_REPO" /data/new
  mv /data/new "$app"
fi
cd "$app"

if [ "$1" = seed ]; then
  for f in .env Sauda_Contacts.xlsx; do
    if [ -f "/seed/$f" ] && [ ! -f "$f" ]; then
      cp "/seed/$f" "$f.part" && mv "$f.part" "$f"
      echo "Brought in $f"
    fi
  done
  [ -f .env ] || { echo "The file my-data/.env is missing."; exit 1; }
  exit 0
fi

# Python packages live in the volume too, and follow requirements.txt
want=$(sha256sum requirements.txt | cut -d' ' -f1)
if [ "$(cat /data/venv/ready 2>/dev/null || true)" != "$want" ]; then
  echo "Installing the Python packages ..."
  [ -x /data/venv/bin/pip ] || python3 -m venv --clear /data/venv
  /data/venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
  echo "$want" > /data/venv/ready
fi

# Chrome leaves these behind when a container is replaced, and then refuses to start
find whatsapp_bot/.wwebjs_auth -name 'Singleton*' -delete 2>/dev/null || true
exec python web_launcher.py --no-browser
