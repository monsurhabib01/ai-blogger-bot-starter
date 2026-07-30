#!/bin/bash
# AI Blogger Bot — Linux/Mac Runner
#
# Interactive:  ./run_bot.sh
# Scheduled:    ./run_bot.sh --scheduled

cd "$(dirname "$0")"
python3 blogger_bot.py "$@"
