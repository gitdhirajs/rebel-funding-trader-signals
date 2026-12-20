#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
exec "${REBEL_TRACKER_PYTHON:-/home/ubuntu/bot_env/bin/python3}" -u trade_tracker_bot.py
