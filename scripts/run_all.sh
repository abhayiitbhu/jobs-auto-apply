#!/usr/bin/env bash
# One always-on server for every enabled platform. Each platform runs its own
# loop every 10 min, doubling the wait (up to 4 h) while it applies to nothing
# or fails. application.max_parallel_platforms caps how many apply at once.
# Sites that need a login nobody saved are skipped: python main.py login --platform <name>
# A second copy refuses to start (data/serve.lock).
cd "$(dirname "$0")/.." || exit 1
exec .venv/bin/python main.py serve --platform all --port 8765 --interval-minutes 10
