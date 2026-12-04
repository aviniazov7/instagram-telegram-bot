#!/bin/bash
# Keep-alive for the Instagram watcher Telegram bot.
# Starts the bot if it is not already running. Safe to run often (cron).
set -e
DIR=/home/hatch/workspace/instagram-telegram-bot
cd "$DIR"
# Load secrets (bot.env is chmod 600, never committed to git).
set -a
# shellcheck disable=SC1091
. "$DIR/bot.env"
set +a
# httpx (used by python-telegram-bot) chokes on the IPv6 entries in this
# environment's no_proxy, so keep only plain hostnames. The egress proxy
# itself stays on: the bot needs it to reach api.telegram.org.
export NO_PROXY=localhost,127.0.0.1
export no_proxy=localhost,127.0.0.1
if pgrep -f "^$DIR/venv/bin/python $DIR/bot.py$" > /dev/null; then
  exit 0
fi
exec flock -n /tmp/ig-bot.lock -c "setsid $DIR/venv/bin/python $DIR/bot.py >> $DIR/bot.log 2>&1 < /dev/null &"
