#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
action=$(basename -- "$0" -local)
unset VIRTUAL_ENV NYC311_DB_PASSWORD NYC311_DB_PORT DATABASE_URL NYC311_TEST_DB
if [[ $action == init ]]; then
  [[ $# == 0 && $(node --version) == v24.* ]] || { echo 'Use Node 24 and ./init-local'; exit 1; }
  unset DEEPSEEK_API_KEY CITYQUERY_MTA_BUS_TIME_KEY
  uv sync --locked
  exec npm --prefix frontend ci --no-audit --no-fund
fi
if [[ $action == stop || $action == logs ]] && [[ ! -x .venv/bin/python ]]; then
  exec "$(command -p -v python3)" -B -m scripts.local_ops "$action" "$@"
fi
[[ -x .venv/bin/python ]] || { echo 'Missing project Python. Run ./init-local first.' >&2; exit 1; }
exec .venv/bin/python -B -m scripts.local_ops "$action" "$@"
