#!/usr/bin/env bash
# OTF Lens smoke test: wait for readiness, log in, list connections, assert demo data exists.
#
# Usage: scripts/smoke-test.sh [BASE_URL]            (default http://localhost:8080)
# Env:   OTFLENS_BOOTSTRAP_ADMIN_USER / OTFLENS_BOOTSTRAP_ADMIN_PASSWORD   credentials
#        SMOKE_TIMEOUT_SECONDS   wait for /readyz (default 180)
#        SMOKE_REQUIRE_DEMO      "true" (default) fails if no connection is registered (run the seed first)
# Exits non-zero on the first failure.
set -euo pipefail

BASE_URL="${1:-${OTFLENS_BASE_URL:-http://localhost:8080}}"
BASE_URL="${BASE_URL%/}"
USERNAME="${OTFLENS_BOOTSTRAP_ADMIN_USER:-admin}"
PASSWORD="${OTFLENS_BOOTSTRAP_ADMIN_PASSWORD:-admin-dev-password-INSECURE}"
TIMEOUT="${SMOKE_TIMEOUT_SECONDS:-180}"
REQUIRE_DEMO="${SMOKE_REQUIRE_DEMO:-true}"

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT
BODY="$WORKDIR/body.json"

fail() { echo "SMOKE TEST FAILED: $*" >&2; exit 1; }
info() { echo "[smoke] $*"; }

# Minimal JSON helpers (jq preferred, python3 fallback).
json_field() { # json_field <file> <top-level-key>
    if command -v jq >/dev/null 2>&1; then
        jq -r --arg k "$2" '.[$k] // empty' "$1"
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c 'import json,sys; v=json.load(open(sys.argv[1])).get(sys.argv[2]); print("" if v is None else v)' "$1" "$2"
    else
        fail "need jq or python3 to parse JSON"
    fi
}

build_login_payload() { # JSON-encode credentials safely
    if command -v jq >/dev/null 2>&1; then
        jq -cn --arg u "$USERNAME" --arg p "$PASSWORD" '{username:$u,password:$p}'
    elif command -v python3 >/dev/null 2>&1; then
        python3 -c 'import json,sys; print(json.dumps({"username":sys.argv[1],"password":sys.argv[2]}))' "$USERNAME" "$PASSWORD"
    else
        fail "need jq or python3 to build the login payload"
    fi
}

json_connections() { # prints "<count>" then one name per line
    python_code='
import json, sys
d = json.load(open(sys.argv[1]))
items = d if isinstance(d, list) else (d.get("items") or d.get("connections") or d.get("data") or [])
print(len(items))
for i in items:
    print(i.get("name") or i.get("id") or "?") if isinstance(i, dict) else print(i)
'
    if command -v python3 >/dev/null 2>&1; then
        python3 -c "$python_code" "$1"
    elif command -v jq >/dev/null 2>&1; then
        jq -r 'if type=="array" then . else (.items // .connections // .data // []) end | (length|tostring), (.[] | (.name // .id // "?"))' "$1"
    else
        fail "need jq or python3 to parse JSON"
    fi
}

# Perform a request; fail loudly on non-2xx. Response body is stored in $BODY.
request() { # request <method> <path> [extra curl args...]
    local method="$1" path="$2"; shift 2
    local code
    code="$(curl -sS -o "$BODY" -w '%{http_code}' -X "$method" "$BASE_URL$path" --max-time 30 "$@")" \
        || fail "$method $path: connection error"
    case "$code" in
        2??) ;;
        *) echo "--- response body ---" >&2; head -c 2000 "$BODY" >&2 || true; echo >&2
           fail "$method $path returned HTTP $code" ;;
    esac
}

# 1) readiness through the reverse proxy
info "waiting for $BASE_URL/readyz (timeout ${TIMEOUT}s)"
deadline=$(( $(date +%s) + TIMEOUT ))
until [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$BASE_URL/readyz" || true)" = "200" ]; do
    [ "$(date +%s)" -lt "$deadline" ] || fail "/readyz not ready after ${TIMEOUT}s"
    sleep 3
done
info "readyz OK"

# 2) login
info "POST /api/v1/auth/login as '$USERNAME'"
payload="$(build_login_payload)"
request POST /api/v1/auth/login -H 'Content-Type: application/json' -d "$payload"
TOKEN="$(json_field "$BODY" access_token)"
[ -n "$TOKEN" ] || fail "login response has no access_token"
info "login OK"

# 3) connections (demo data)
info "GET /api/v1/connections"
request GET /api/v1/connections -H "Authorization: Bearer $TOKEN"
OUT="$(json_connections "$BODY")"
COUNT="$(printf '%s\n' "$OUT" | head -n 1)"
info "connections found: $COUNT"
printf '%s\n' "$OUT" | tail -n +2 | while IFS= read -r name; do info "  - $name"; done
if [ "$REQUIRE_DEMO" = "true" ] && [ "$COUNT" -lt 1 ]; then
    fail "no connections registered - did you run: docker compose --profile demo run --rm seed ?"
fi

info "ALL CHECKS PASSED"
