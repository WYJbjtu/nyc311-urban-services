#!/usr/bin/env bash
# Explicit maintenance only. Never load academic credentials, use a database URL or start Docker.
set -eu -o pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ -f scripts/ai_research.py && -f backend/app/db/edition.py ]] || fail 'Missing research code.'
[[ ! -L .local && ! -L .local/phase2e && ! -L .local/phase2e/311 && ! -L .local/ai ]] || fail 'Research storage cannot be a link.'
unset POSTGRES_PASSWORD NYC311_DB_PASSWORD NYC311_DB_PORT DATABASE_URL NYC311_TEST_DB CITYQUERY_RECORD_RECOVERY CITYQUERY_WEATHER_STAGE
export CITYQUERY_RESEARCH=1
usage='Usage: bash scripts/research.sh db|stop|data-status [--json] | {check,refresh,resume,verify,rollback}-data [311|hpd|weather|acs|market|transit|transit-history] | start|restart [adaptive | (deepseek-flash|deepseek-v4-pro) [disabled|low|high|max]]'
case ${1:-} in
  stop) [[ $# == 1 ]] || fail "$usage"; exec ./stop-local ;;
  data-status|check-data|refresh-data|resume-data|verify-data|rollback-data)
    exec env -u DEEPSEEK_API_KEY uv run --locked python -B -m scripts.research_data "$@" ;;
  db) [[ $# == 1 ]] || fail "$usage"; exec env -u DEEPSEEK_API_KEY uv run --locked python -B -m scripts.local_check ;;
  start|restart)
    [[ $# -le 3 ]] || fail "$usage"
    export CITYQUERY_AI_MODEL=${2-${CITYQUERY_AI_MODEL-deepseek-flash}}
    case $CITYQUERY_AI_MODEL in
      adaptive) [[ $# -le 2 && ! -v CITYQUERY_AI_REASONING ]] || fail "$usage" ;;
      deepseek-flash|deepseek-v4-pro)
        effort=disabled
        if [[ $CITYQUERY_AI_MODEL == deepseek-v4-pro ]]; then effort=high; fi
        export CITYQUERY_AI_REASONING=${3-${CITYQUERY_AI_REASONING-$effort}}
        case $CITYQUERY_AI_REASONING in disabled|low|high|max) ;; *) fail "$usage" ;; esac ;;
      *) fail "$usage" ;;
    esac ;;
  *) fail "$usage" ;;
esac
exec "./$1-local"
