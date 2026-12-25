#!/usr/bin/env bash
# Gold Trader — pull latest code to the server and restart the engine safely.
#
# Usage:
#   ./deploy/update.sh                      # update to main (after PR merge)
#   ./deploy/update.sh <branch>             # update to a specific branch
#                                           # e.g. arena/a8972430-gold-trader
#   ./deploy/update.sh [<branch>] --force   # skip interactive confirmations
#   ./deploy/update.sh [<branch>] --no-restart  # pull + test only
#
# Safe by design:
#   - NEVER touches /opt/gold-trader/.env or the DRY_RUN/TRADING_ENABLED
#     posture in the systemd units. A restart can not go live by itself.
#   - Restarts are refused without confirmation when the engine reports
#     live posture (dry_run=false / trading_enabled=true) or an ACTIVE_GRID.
#     (A restart IS safe — engine_state.json is persisted and startup
#     reconciliation adopts live magic-scoped positions, never auto-closes —
#     but you should always be the one deciding when it happens.)
#   - Runs the full test suite BEFORE restarting; on failure it rolls the
#     repo back to the previous commit and leaves services untouched.
#   - Engine state lives in /opt/gold-trader/data (outside the repo) and is
#     never touched by this script.
#
# Overridable for testing: REPO_DIR, DATA_DIR, ENV_FILE, DASH_URL, BRIDGE_URL.
set -euo pipefail

REPO_DIR="${REPO_DIR:-/opt/gold-trader/app}"
DATA_DIR="${DATA_DIR:-/opt/gold-trader/data}"
ENV_FILE="${ENV_FILE:-/opt/gold-trader/.env}"
DASH_URL_EXPLICIT="${DASH_URL:-}"
DASH_URL="${DASH_URL:-http://127.0.0.1:8000}"
BRIDGE_URL="${BRIDGE_URL:-http://127.0.0.1:5001}"
BRIDGE_SVC="gold-trader-bridge.service"
DASH_SVC="gold-trader-dashboard.service"

BRANCH="main"; FORCE=0; RESTART=1
for arg in "$@"; do
  case "$arg" in
    --force)      FORCE=1 ;;
    --no-restart) RESTART=0 ;;
    -h|--help)    grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)            BRANCH="$arg" ;;
  esac
done

SUDO=""
if [[ ${EUID:-$(id -u)} -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
fi

log()  { printf '\033[1;33m==>\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m ok \033[0m %s\n' "$*"; }
warn() { printf '\033[1;35mWARN\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

jsonget() { # jsonget '<python expr over d>' <<< "$json"
  "${PY:-python3}" -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null
}
confirm() {
  [[ $FORCE -eq 1 ]] && return 0
  read -r -p "$1 [y/N] " ans
  [[ "$ans" == "y" || "$ans" == "Y" ]]
}
have_systemd() {
  command -v systemctl >/dev/null 2>&1 && systemctl show-environment >/dev/null 2>&1
}

# ---------------------------------------------------------------- 0. sanity
[[ -d "$REPO_DIR/.git" ]] || die "No git repo at $REPO_DIR — first install? See docs/deployment.md §1."
if [[ -x "$REPO_DIR/venv/bin/python" ]]; then
  PY="$REPO_DIR/venv/bin/python"
else
  PY="$(command -v python3)" || die "python3 not found"
  warn "venv missing at $REPO_DIR/venv — using system python3 for tests"
fi
command -v curl >/dev/null || die "curl not found"

# Dashboard may be bound to a LAN IP only (not loopback): autodetect so the
# posture / ACTIVE_GRID safety checks below actually run instead of skipping.
if [[ -z "$DASH_URL_EXPLICIT" ]]; then
  if ! curl -s --max-time 3 -o /dev/null "$DASH_URL/healthz" 2>/dev/null; then
    DP="$(printf '%s' "$DASH_URL" | sed -E 's|.*:([0-9]+)(/.*)?$|\1|' || true)"
    if command -v ss >/dev/null 2>&1; then
      BIND_IP="$(ss -ltn 2>/dev/null | awk -v pp=":$DP" '$4 ~ pp"$" {print $4}' | head -1 | sed -E 's/:([0-9]+)$//' | tr -d '[]' || true)"
      if [[ -n "$BIND_IP" && "$BIND_IP" != "127.0.0.1" && "$BIND_IP" != "0.0.0.0" && "$BIND_IP" != "*" && "$BIND_IP" != "::" ]]; then
        DASH_URL="http://$BIND_IP:$DP"
        echo "NOTE: dashboard not on loopback — autodetected bind, using $DASH_URL (run deploy/server-check.sh section 2)"
      fi
    fi
  fi
fi

# --------------------------------------- 1. current engine posture / state
# Dashboard auth (see app/auth.py): DASHBOARD_AUTH_TOKEN is sent as a header,
# DASHBOARD_PASSWORD logs in once and the session cookie is reused. Without
# this the posture block printed {"error":"unauthorized"} and the ACTIVE_GRID
# / live-posture confirmations below silently lost their input (treating an
# empty or error body as "nothing to see").
_DASH_TOKEN=""; _DASH_PW=""
if [[ -f "$ENV_FILE" ]]; then
  _DASH_TOKEN="$(grep -E '^DASHBOARD_AUTH_TOKEN=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\r"')"
  _DASH_PW="$(grep -E '^DASHBOARD_PASSWORD=' "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\r"')"
fi
CURL_AUTH=()
[[ -n "$_DASH_TOKEN" ]] && CURL_AUTH=(-H "x-auth-token: $_DASH_TOKEN")
COOKIE_JAR=""

dash_curl() {  # dash_curl <url> -> body on stdout ('' when the call fails)
  if [[ ${#CURL_AUTH[@]} -gt 0 ]]; then
    curl -s --max-time 3 "${CURL_AUTH[@]}" "$1" || true
  elif [[ -n "$_DASH_PW" ]]; then
    if [[ -z "$COOKIE_JAR" ]]; then
      COOKIE_JAR="$(mktemp)"
      trap 'rm -f "$COOKIE_JAR"' EXIT
      curl -s --max-time 5 -o /dev/null -c "$COOKIE_JAR" \
        --data-urlencode "password=$_DASH_PW" "$DASH_URL/login" >/dev/null 2>&1 || true
    fi
    curl -s --max-time 3 -b "$COOKIE_JAR" "$1" || true
  else
    curl -s --max-time 3 "$1" || true
  fi
}

dash_forget_session() {  # a dashboard restart invalidates the cookie
  if [[ -n "$COOKIE_JAR" ]]; then rm -f "$COOKIE_JAR"; COOKIE_JAR=""; fi
}

HEALTH_JSON="$(dash_curl "$DASH_URL/api/health")"
if [[ -n "$HEALTH_JSON" && "$HEALTH_JSON" != *'"error"'* ]]; then
  DRY_RUN="$(jsonget 'd.get("dry_run")' <<<"$HEALTH_JSON" || echo '?')"
  TRADING="$(jsonget 'd.get("trading_enabled")' <<<"$HEALTH_JSON" || echo '?')"
  log "Engine reachable: dry_run=$DRY_RUN trading_enabled=$TRADING"
  if [[ "$DRY_RUN" == "False" || "$TRADING" == "True" ]]; then
    warn "ENGINE IS IN LIVE POSTURE (dry_run=$DRY_RUN trading_enabled=$TRADING)."
    confirm "Restarting a LIVE engine. Type y to continue" \
      || die "Aborted — nothing changed."
  fi
  MGR_JSON="$(dash_curl "$DASH_URL/api/manager")"
  STATUS="$(jsonget 'd.get("status")' <<<"$MGR_JSON" || true)"
  if [[ "$STATUS" == "ACTIVE_GRID" ]]; then
    warn "A grid is ACTIVE right now (open magic-scoped positions being managed)."
    warn "Restart is safe: state is persisted and startup reconcile ADOPTS live positions (never auto-closes)."
    confirm "Restart while ACTIVE_GRID? Type y to continue" \
      || die "Aborted — nothing changed."
  fi
elif [[ -n "$HEALTH_JSON" ]]; then
  warn "Dashboard rejected the credential in $ENV_FILE — posture + ACTIVE_GRID pre-checks SKIPPED (restart is still allowed; the posture is also fixed in .env and both unit files). Check DASHBOARD_PASSWORD / DASHBOARD_AUTH_TOKEN."
else
  warn "Dashboard not answering at $DASH_URL (stopped, or first install) — continuing."
fi

# ------------------------------------------------------------ 2. git update
cd "$REPO_DIR"
if [[ -n "$(git status --porcelain)" ]]; then
  die "Working tree dirty at $REPO_DIR — commit/stash first (engine state lives in $DATA_DIR, not here)."
fi
OLD_HEAD="$(git rev-parse HEAD)"
log "Fetching origin/$BRANCH (current HEAD: ${OLD_HEAD:0:7})"
git fetch --quiet origin "$BRANCH"
if ! git rev-parse --verify --quiet "origin/$BRANCH" >/dev/null; then
  die "Branch '$BRANCH' not found on origin."
fi
git checkout --quiet "$BRANCH" 2>/dev/null || git checkout --quiet -b "$BRANCH" "origin/$BRANCH"
git merge --ff-only --quiet "origin/$BRANCH"
NEW_HEAD="$(git rev-parse HEAD)"
if [[ "$OLD_HEAD" == "$NEW_HEAD" ]]; then
  ok "Already up to date on $BRANCH (${NEW_HEAD:0:7})."
else
  ok "Updated ${OLD_HEAD:0:7} -> ${NEW_HEAD:0:7}"
  git --no-pager log --oneline "$OLD_HEAD..$NEW_HEAD" | head -15
fi

# ------------------------------------------------- 3. dependencies (if new)
if ! git diff --quiet "$OLD_HEAD" "$NEW_HEAD" -- requirements.txt 2>/dev/null; then
  log "requirements.txt changed — installing into venv"
  "$PY" -m pip install --quiet -r requirements.txt
  ok "Dependencies updated"
else
  ok "requirements.txt unchanged — skipping pip"
fi

# ----------------------------------------------------- 4. test before restart
log "Running test suite before touching the engine..."
if ! "$PY" -m pytest tests/ -q; then
  warn "TESTS FAILED — rolling back ${NEW_HEAD:0:7} -> ${OLD_HEAD:0:7}; services NOT restarted."
  git checkout --quiet "$OLD_HEAD"
  die "Update aborted, engine still running the old code."
fi
ok "Tests passed"

if [[ $RESTART -eq 0 ]]; then
  ok "--no-restart given: code updated and tested, services untouched."
  exit 0
fi

# ------------------------------------------------------------ 5. restart
if have_systemd; then
  for svc in "$BRIDGE_SVC" "$DASH_SVC"; do
    systemctl list-unit-files "$svc" >/dev/null 2>&1 \
      || die "Service $svc not installed — see docs/deployment.md §2."
  done
  log "Restarting $BRIDGE_SVC then $DASH_SVC"
  $SUDO systemctl restart "$BRIDGE_SVC"
  $SUDO systemctl restart "$DASH_SVC"
  ok "Services restarted"
else
  warn "systemd not running here — skipping service restart."
  warn "On the trader host, restart with: systemctl restart $BRIDGE_SVC $DASH_SVC"
fi

# ----------------------------------------------------------- 6. health check
if have_systemd; then
  log "Waiting for engine to come back..."
  for i in $(seq 1 20); do
    curl -s --max-time 2 "$DASH_URL/healthz" >/dev/null 2>&1 && break
    sleep 1
    [[ $i -eq 20 ]] && die "Dashboard did not come back — check: journalctl -u $DASH_SVC -n 50"
  done
  ok "Dashboard healthy:  $(curl -s "$DASH_URL/healthz")"
  ok "Bridge health:     $(curl -s --max-time 2 "$BRIDGE_URL/health" | head -c 200)"
  echo
  log "Posture + manager state after restart:"
  dash_forget_session          # sessions live in the dashboard process
  curl -s --max-time 3 "$DASH_URL/healthz" >/dev/null || true
  dash_curl "$DASH_URL/api/health" | "$PY" -m json.tool | grep -E '"dry_run"|"trading_enabled"|"symbol"|"magic"' || true
  dash_curl "$DASH_URL/api/manager" | "$PY" -m json.tool | head -30 || true
  echo
  ok "Update complete. Engine state preserved at $DATA_DIR (reconciled on startup, never auto-closed)."
fi
