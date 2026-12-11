#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

runtime=${CONTAINER_RUNTIME:-docker}
image=mcr.microsoft.com/mssql/server:2025-latest@sha256:8b39805405ae65bd6342cc9e848ee8fe33f7af819b85899654610c368ebfb901
work_dir=$(mktemp -d)
container=
cleanup() {
    local status=$?
    if (( status != 0 )) && [[ -n "${GITHUB_STEP_SUMMARY:-}" && ! -s "$GITHUB_STEP_SUMMARY" ]]; then
        printf '%s\n' '## SQL Server integration tests' '' \
            '**Failed before test results were available.** Open **Run SQL Server integration tests** for setup and server logs.' \
            >> "$GITHUB_STEP_SUMMARY" || true
    fi
    if [[ -n "$container" ]]; then
        if (( status != 0 )); then
            "$runtime" logs --tail 100 "$container" >&2 || true
        fi
        "$runtime" rm --force "$container" >/dev/null || true
    fi
    rm -rf -- "$work_dir"
}
trap cleanup EXIT

python3 -m venv "$work_dir/venv"
python="$work_dir/venv/bin/python"
"$python" -m pip install --only-binary=:all: --no-deps -r requirements.txt

export MSSQL_SA_PASSWORD
MSSQL_SA_PASSWORD=$("$python" -c 'import secrets; print("Aim9!" + secrets.token_urlsafe(24))')
container=$("$runtime" run --detach --publish 127.0.0.1::1433 \
    --env ACCEPT_EULA=Y --env MSSQL_PID=Developer --env MSSQL_SA_PASSWORD "$image")
binding=$("$runtime" port "$container" 1433/tcp)
export AIM_SQL_PORT=${binding##*:}
"$python" -B test_assessment.py "$@"
