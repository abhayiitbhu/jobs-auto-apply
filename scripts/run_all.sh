#!/usr/bin/env bash
# Two always-on apply loops, every 10 min:
#   1) naukri + hirist + instahyre in parallel (port 8765)
#   2) wellfound alone (Chrome profile)       (port 8766)
cd "$(dirname "$0")/.." || exit 1
.venv/bin/python main.py serve --platform cookie --port 8765 --interval-minutes 10 &
.venv/bin/python main.py serve --platform wellfound --port 8766 --interval-minutes 10 &
trap 'kill 0' INT TERM
wait
