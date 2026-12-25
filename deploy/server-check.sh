#!/usr/bin/env bash
# Gold Trader — server preflight checklist (READ-ONLY by default).
#
# Run this ON THE TRADER HOST to get actual results for every Monday
# live-switch item without changing anything: it never edits .env,
# never restarts services, and never places an order. The only
# exceptions are the opt-in flags below.
#
# Usage:
#   ./deploy/server-check.sh                     # full read-only checklist
#   ./deploy/server-check.sh --run-tests         # + pytest suite (30 tests, ~1s)
# Auth: reads DASHBOARD_PASSWORD and/or DASHBOARD_AUTH_TOKEN from the env
# file and never prints them — password mode logs in once (cookie jar),
# token mode sends x-auth-token. Either one is enough.
#
#   ./deploy/server-check.sh --telegram-test     # + validate bot token (getMe)
#                                                #   and send ONE test message
#   ./deploy/server-check.sh --probe-order-gate  # + POST /order probe, only
#                                                #   executed if DRY_RUN=true
#                                                #   is confirmed in-session
#
# Exit code: 0 = no FAILs, 1 = at least one FAIL, 2 = bad usage.
# Copy the whole output back if you want it reviewed.
#
# Overrides (for testing / non-standard installs):
#   APP_DIR=/opt/gold-trader/app ENV_FILE=/opt/gold-trader/.env
#   BRIDGE_URL=http://127.0.0.1:5001 DASH_URL=http://127.0.0.1:8000
set -uo pipefail

RUN_TESTS=0; TG_TEST=0; PROBE=0
for arg in "$@"; do
  case "$arg" in
    --run-tests) RUN_TESTS=1 ;;
    --telegram-test) TG_TEST=1 ;;
    --probe-order-gate) PROBE=1 ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown flag: $arg (try --help)" >&2; exit 2 ;;
  esac
done

# ------------------------------------------------------------ locate things
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "${APP_DIR:-}" ]]; then :;
elif [[ -d /opt/gold-trader/app/.git ]]; then APP_DIR=/opt/gold-trader/app
else APP_DIR="$(dirname "$SCRIPT_DIR")"; fi

ENV_FILE="${ENV_FILE:-}"
if [[ -z "$ENV_FILE" ]]; then
  if [[ -f /opt/gold-trader/.env ]]; then ENV_FILE=/opt/gold-trader/.env
  elif [[ -f "$APP_DIR/.env" ]]; then ENV_FILE="$APP_DIR/.env"; fi
fi
BRIDGE_URL="${BRIDGE_URL:-http://127.0.0.1:5001}"
DASH_URL_EXPLICIT="${DASH_URL:-}"
DASH_URL="${DASH_URL:-http://127.0.0.1:8000}"

PY=""
for cand in "$APP_DIR/venv/bin/python" "$APP_DIR/.venv/bin/python" "$(command -v python3)"; do
  [[ -n "$cand" && -x "$cand" ]] && { PY="$cand"; break; }
done
[[ -z "$PY" ]] && { echo "FAIL: no python3 found (checked venv + PATH)"; exit 1; }

PASS=0; WARN=0; FAIL=0
ok()   { PASS=$((PASS+1)); printf '  [PASS] %s\n' "$*"; }
warn() { WARN=$((WARN+1)); printf '  [WARN] %s\n' "$*"; }
bad()  { FAIL=$((FAIL+1)); printf '  [FAIL] %s\n' "$*"; }
info() { printf '         %s\n' "$*"; }
sect() { printf '\n=== %s ===\n' "$*"; }

env_get() {  # env_get KEY -> value from $ENV_FILE ('' if unset/unparseable), quotes stripped
  [[ -n "$ENV_FILE" && -f "$ENV_FILE" ]] || { echo ""; return; }
  local v
  v="$(grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '\r')"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}
is_true() { case "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" in true|1|yes) return 0;; *) return 1;; esac; }

# json_get '<python expr over d>' <<<"$json"   (quiet, '' on parse failure)
json_get() { "$PY" -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null <<<"${2:-}"; }
# http_get URL... -> sets $BODY and $HTTP_CODE in the caller (000 on conn fail).
# NOTE: must be called plainly (NOT inside $(...)) or HTTP_CODE is lost.
HTTP_TMP_BODY="$(mktemp)"; COOKIE_JAR="$(mktemp)"
trap 'rm -f "$HTTP_TMP_BODY" "$COOKIE_JAR"' EXIT
BODY=""; HTTP_CODE="000"
http_get() {
  local code
  code="$(curl -s --max-time 5 -o "$HTTP_TMP_BODY" -w '%{http_code}' "$@" 2>/dev/null)" || code="000"
  HTTP_CODE="${code:-000}"
  BODY="$(cat "$HTTP_TMP_BODY" 2>/dev/null)"
}

# Two dashboard credentials, either one is enough (app/auth.py):
#   DASHBOARD_AUTH_TOKEN  -> x-auth-token header (scripts; this check uses it)
#   DASHBOARD_PASSWORD    -> POST /login -> session cookie (humans, phones)
AUTH_TOKEN="$(env_get DASHBOARD_AUTH_TOKEN)"
DASH_PASSWORD="$(env_get DASHBOARD_PASSWORD)"
CRED_SOURCE="none"
[[ -n "$AUTH_TOKEN" ]] && CRED_SOURCE="token"
[[ "$CRED_SOURCE" == "none" && -n "$DASH_PASSWORD" ]] && CRED_SOURCE="password"
auth_args=(); [[ -n "$AUTH_TOKEN" ]] && auth_args=(-H "x-auth-token: $AUTH_TOKEN")

# Dashboard may be bound to a LAN IP only (seen on trader: 192.168.x.x:8000),
# in which case loopback URLs all fail. Autodetect the actual bind so the
# checks below still run; section 2 separately judges whether that bind is OK.
DASH_NOTE=""
if [[ -z "$DASH_URL_EXPLICIT" ]]; then
  DASH_PORT="$(printf '%s' "$DASH_URL" | sed -E 's|.*:([0-9]+)(/.*)?$|\1|' || true)"
  [[ "$DASH_PORT" =~ ^[0-9]+$ ]] || DASH_PORT=8000
  if ! curl -s --max-time 3 -o /dev/null "$DASH_URL/healthz" 2>/dev/null; then
    if command -v ss >/dev/null 2>&1; then
      BIND_DETECT="$(ss -ltn 2>/dev/null | awk -v p=":$DASH_PORT" '$4 ~ p"$" {print $4}' | head -1 || true)"
      BIND_IP="$(printf '%s' "$BIND_DETECT" | sed -E 's/:([0-9]+)$//' | tr -d '[]')"
      if [[ -n "$BIND_IP" && "$BIND_IP" != "127.0.0.1" && "$BIND_IP" != "0.0.0.0" && "$BIND_IP" != "*" && "$BIND_IP" != "::" ]]; then
        DASH_NOTE="loopback dashboard unreachable; autodetected bind $BIND_DETECT — using http://$BIND_IP:$DASH_PORT for checks (bind itself judged in section 2)"
        DASH_URL="http://$BIND_IP:$DASH_PORT"
      fi
    fi
  fi
fi

# Password mode: log in once, then every dashboard check rides the cookie jar.
LOGIN_NOTE=""
if [[ "$CRED_SOURCE" == "password" ]]; then
  curl -s --max-time 5 -o /dev/null -c "$COOKIE_JAR" \
    --data-urlencode "password=$DASH_PASSWORD" "$DASH_URL/login" >/dev/null 2>&1 || true
  auth_args=(-b "$COOKIE_JAR")
  LOGIN_NOTE="dashboard auth: password login (DASHBOARD_PASSWORD), session cookie used for the checks below"
fi

printf 'Gold Trader server preflight — %s MYT\n' "$(TZ=Asia/Kuala_Lumpur date '+%Y-%m-%d %H:%M:%S')"
printf 'host=%s  app=%s  env=%s  bridge=%s  dash=%s  python=%s\n' \
  "$(hostname 2>/dev/null || echo '?')" "$APP_DIR" "${ENV_FILE:-<none>}" "$BRIDGE_URL" "$DASH_URL" "$PY"
[[ -n "$DASH_NOTE" ]] && printf 'NOTE: %s\n' "$DASH_NOTE"
[[ -n "$LOGIN_NOTE" ]] && printf 'NOTE: %s\n' "$LOGIN_NOTE"

# ------------------------------------------------------------ 0. repo / host
sect "0. Repo + host"
if [[ -d "$APP_DIR/.git" ]]; then
  HEAD="$(cd "$APP_DIR" && git rev-parse --short HEAD 2>/dev/null || echo '?')"
  BR="$(cd "$APP_DIR" && git branch --show-current 2>/dev/null || echo '?')"
  DIRTY="$(cd "$APP_DIR" && git status --porcelain 2>/dev/null | wc -l)"
  ok "git HEAD=$HEAD branch=$BR dirty_files=$DIRTY"
  [[ "$DIRTY" -gt 0 ]] && warn "working tree dirty — update.sh will refuse; commit/stash first"
else
  bad "no git repo at $APP_DIR — see docs/deployment.md §1"
fi
info "uptime: $(uptime -p 2>/dev/null || uptime 2>/dev/null || echo '?')"

# ------------------------------------------------------------ 1. env posture
sect "1. Env file posture (secrets shown as SET/empty only)"
if [[ -n "$ENV_FILE" && -f "$ENV_FILE" ]]; then
  PERM="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || stat -f '%Lp' "$ENV_FILE" 2>/dev/null || echo '?')"
  if [[ "$PERM" == "600" ]]; then ok "$ENV_FILE permissions 600"
  else bad "$ENV_FILE permissions $PERM (must be 600: chmod 600 $ENV_FILE)"; fi
else
  bad "env file not found (looked at /opt/gold-trader/.env and $APP_DIR/.env)"
fi
DRY_RUN_E="$(env_get DRY_RUN)"; TRADING_E="$(env_get TRADING_ENABLED)"
SYM_E="$(env_get MT5_SYMBOL)"; MAG_E="$(env_get MT5_MAGIC)"
info "DRY_RUN=${DRY_RUN_E:-<unset>}  TRADING_ENABLED=${TRADING_E:-<unset>}"
info "MT5_SYMBOL=${SYM_E:-<default XAUUSD.s>}  MT5_MAGIC=${MAG_E:-<default 37571431>}"
info "APP_HOST=$(env_get APP_HOST)  (informational — actual bind is uvicorn --host in ExecStart, see sections 1b/2)"
[[ "$SYM_E" == "XAUUSD.s" || -z "$SYM_E" ]] && ok "MT5_SYMBOL locked to XAUUSD.s" || bad "MT5_SYMBOL='$SYM_E' != XAUUSD.s"
[[ "$MAG_E" == "37571431" || -z "$MAG_E" ]] && ok "MT5_MAGIC locked to 37571431" || bad "MT5_MAGIC='$MAG_E' != 37571431"
if is_true "$DRY_RUN_E" && ! is_true "$TRADING_E"; then
  ok "holiday posture in .env: DRY_RUN=true, TRADING_ENABLED=false"
elif is_true "$DRY_RUN_E"; then
  warn ".env: DRY_RUN=true but TRADING_ENABLED=true (arm gate still needs dry_run flip)"
else
  warn ".env is in LIVE posture (DRY_RUN=${DRY_RUN_E:-unset}) — checklist stays read-only"
fi
for k in TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID EST_COMM_PER_LOT_SIDE_USD; do
  v="$(env_get "$k")"
  if [[ -n "$v" ]]; then ok "$k is SET"; else warn "$k is empty/unset in env file"; fi
done
case "$CRED_SOURCE" in
  token)    ok "DASHBOARD_AUTH_TOKEN is SET (machine credential; scripts and this check use it)" ;;
  password) ok "DASHBOARD_PASSWORD is SET (browser login — no token to type on a phone)" ;;
  *)        warn "DASHBOARD_AUTH_TOKEN and DASHBOARD_PASSWORD are BOTH empty — /api + /control are open" ;;
esac
info "EST_COMM_PER_LOT_SIDE_USD=$(env_get EST_COMM_PER_LOT_SIDE_USD)  (confirm vs real MT5 History before live)"

sect "1b. systemd unit posture (installed units win over repo copies)"
for svc in gold-trader-bridge gold-trader-dashboard; do
  unit="/etc/systemd/system/$svc.service"
  [[ -f "$unit" ]] || unit="$APP_DIR/deploy/$svc.service"
  if [[ -f "$unit" ]]; then
    ov="$(grep -E '^Environment=(DRY_RUN|TRADING_ENABLED|MOCK_BRIDGE)=' "$unit" 2>/dev/null | tr '\n' ' ')"
    info "$svc ($unit): ${ov:-<no hard overrides found>}"
    info "ExecStart: $(grep -E '^ExecStart=' "$unit" 2>/dev/null | head -1 | cut -d= -f2-)"
  else
    warn "$svc unit file not found (checked /etc/systemd/system + deploy/)"
  fi
done

# ------------------------------------------------------------ 2. services
sect "2. Services"
if [[ -d /run/systemd/system ]] && command -v systemctl >/dev/null 2>&1; then
  for svc in gold-trader-bridge gold-trader-dashboard; do
    if [[ ! -f "/etc/systemd/system/$svc.service" ]]; then
      warn "$svc unit not installed in /etc/systemd/system — skipping (ok in dev/sandbox)"
      continue
    fi
    st="$(systemctl is-active "$svc" 2>/dev/null || echo '?')"
    en="$(systemctl is-enabled "$svc" 2>/dev/null || echo '?')"
    if [[ "$st" == "active" ]]; then ok "$svc active (enabled=$en)"; else bad "$svc is '$st' (enabled=$en) — systemctl status $svc"; fi
  done
else
  warn "systemd not running here — skipping service checks (expected in dev/sandbox)"
fi
if command -v ss >/dev/null 2>&1; then
  BIND="$(ss -ltn 2>/dev/null | awk '$4 ~ /:8000$/ {print $4}' | head -1)"
  if [[ -z "$BIND" ]]; then
    warn "nothing listening on :8000 (dashboard down?)"
  elif [[ "$BIND" == *"127.0.0.1:8000" || "$BIND" == *"[::1]:8000"* ]]; then
    ok "dashboard bind $BIND (loopback only — pair with SSH tunnel)"
  elif [[ "$CRED_SOURCE" != "none" ]]; then
    warn "dashboard bind $BIND is NON-loopback but auth is configured ($CRED_SOURCE) — middleware guards /api + /control + /ws (verify in section 6); keep the credential strong and secret"
  else
    bad "dashboard bind $BIND is NON-loopback and NO dashboard credential is set (DASHBOARD_PASSWORD / DASHBOARD_AUTH_TOKEN) — do not expose 8000 like this"
  fi
fi

# ------------------------------------------------------------ 3. bridge
sect "3. MT5 bridge ($BRIDGE_URL)"
http_get "$BRIDGE_URL/health"; HEALTH_B="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  ok "bridge /health 200: mock=$(json_get "d.get('mock')" "$HEALTH_B") dry_run=$(json_get "d.get('dry_run')" "$HEALTH_B")"
  info "connected=$(json_get "d.get('connected')" "$HEALTH_B") term_trade_allowed=$(json_get "d.get('term_trade_allowed')" "$HEALTH_B") server=$(json_get "d.get('account_server')" "$HEALTH_B")"
  info "balance=$(json_get "d.get('balance')" "$HEALTH_B") free_margin=$(json_get "d.get('free_margin')" "$HEALTH_B") leverage=$(json_get "d.get('leverage')" "$HEALTH_B")"
  KIND="$(json_get "'mock' if d.get('mock') else 'real'" "$HEALTH_B")"
  [[ "$KIND" == "mock" ]] && warn "bridge is in MOCK mode (MOCK_BRIDGE=1 or MT5 unavailable) — expected pre-Monday"
  if is_true "$(json_get "str(d.get('term_trade_allowed'))" "$HEALTH_B")"; then
    info "term_trade_allowed=True at terminal — live orders possible once DRY_RUN=false"
  else
    ok "term_trade_allowed=False (terminal cannot trade — holiday/closed posture)"
  fi
else
  bad "bridge /health HTTP $HTTP_CODE (down? check: journalctl -u gold-trader-bridge -n 50)"
fi

sect "3b. Symbol spec (drift check vs locked XAUUSD.s)"
http_get "$BRIDGE_URL/symbol-info"; SPEC="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  drift=""
  chk() { local got; got="$(json_get "d.get('$1')" "$SPEC")"; [[ "$got" == "$2" ]] || drift="$drift $1=$got!=$2"; }
  chk digits 2; chk contract_size 100.0; chk trade_stops_level 20; chk filling_mode 2; chk volume_min 0.01; chk volume_step 0.01
  if [[ -z "$drift" ]]; then ok "spec matches locked values: digits=2 contract=100 stops=20 filling=2 vol=0.01/0.01"
  else bad "symbol spec DRIFT:$drift"; fi
else
  warn "symbol-info HTTP $HTTP_CODE — cannot verify spec (bridge down or mock mismatch)"
fi

# ------------------------------------------------------------ 4. dashboard
sect "4. Dashboard ($DASH_URL)"
http_get "$DASH_URL/healthz"; HZ="$BODY"
[[ "$HTTP_CODE" == "200" ]] && ok "/healthz 200: $HZ" || bad "/healthz HTTP $HTTP_CODE (dashboard down? journalctl -u gold-trader-dashboard -n 50)"
http_get "${auth_args[@]}" "$DASH_URL/api/health"; HD="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  ok "/api/health 200: dry_run=$(json_get "d.get('dry_run')" "$HD") trading_enabled=$(json_get "d.get('trading_enabled')" "$HD") symbol=$(json_get "d.get('symbol')" "$HD") magic=$(json_get "d.get('magic')" "$HD")"
elif [[ "$HTTP_CODE" == "401" ]]; then
  case "$CRED_SOURCE" in
    password) bad "/api/health 401 — DASHBOARD_PASSWORD login rejected (wrong password in env file, or dashboard not restarted)" ;;
    token)    bad "/api/health 401 — DASHBOARD_AUTH_TOKEN in env file does not match server (or header missing)" ;;
    *)        bad "/api/health 401 — dashboard REQUIRES auth but the env file has NO credential (set DASHBOARD_PASSWORD or DASHBOARD_AUTH_TOKEN)" ;;
  esac
else
  warn "/api/health HTTP $HTTP_CODE"
fi

sect "4b. Market + tick"
http_get "${auth_args[@]}" "$DASH_URL/api/tick"; TICKJ="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  info "bid=$(json_get "d.get('tick',{}).get('bid')" "$TICKJ") ask=$(json_get "d.get('tick',{}).get('ask')" "$TICKJ") spread_pts=$(json_get "d.get('tick',{}).get('spread_points')" "$TICKJ") ATR=$(json_get "d.get('atr',{}).get('atr')" "$TICKJ") tick_age=$(json_get "round(d.get('tick_age_s',0),1)" "$TICKJ")s"
  AGE="$(json_get "d.get('tick_age_s',9999)" "$TICKJ")"; SPR="$(json_get "d.get('tick',{}).get('spread_points',0)" "$TICKJ")"
  "$PY" -c "import sys; sys.exit(0 if float(sys.argv[1])<=10 else 1)" "$AGE" 2>/dev/null && ok "tick fresh (<=10s)" || warn "tick age ${AGE}s > 10s — new entries gated (protective exits unaffected)"
  [[ "${SPR:-0}" -le 50 ]] 2>/dev/null && ok "spread ${SPR}pts <= 50 max" || warn "spread ${SPR}pts > 50 max — new entries gated"
else
  warn "/api/tick HTTP $HTTP_CODE"
fi
MARKET_OPEN="$("$PY" - <<'PYEOF' 2>/dev/null
from datetime import datetime
from zoneinfo import ZoneInfo
tz = ZoneInfo("Asia/Kuala_Lumpur"); n = datetime.now(tz)
holidays = {"2026-12-25", "2026-12-26", "2027-01-01"}
open_ = n.weekday() < 5 and n.strftime("%Y-%m-%d") not in holidays \
    and not (n.hour == 21 and n.minute >= 55) and not (n.hour == 22 and n.minute <= 5)
print("OPEN" if open_ else "CLOSED")
PYEOF
)"
info "market (watchdog rules, MYT): $MARKET_OPEN"

sect "4c. Positions (strict XAUUSD.s / magic 37571431 scope)"
http_get "${auth_args[@]}" "$DASH_URL/api/positions"; POSJ="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  info "scoped_positions=$(json_get "len(d.get('positions',[]))" "$POSJ") live=$(json_get "d.get('live_positions')" "$POSJ") paper=$(json_get "d.get('paper_positions')" "$POSJ") net_after_fees=\$$(json_get "d.get('net_pnl_after_fees')" "$POSJ")"
  ok "positions endpoint answering (manager + bridge both scope-filter)"
else
  warn "/api/positions HTTP $HTTP_CODE"
fi

sect "4d. Grid manager state"
http_get "${auth_args[@]}" "$DASH_URL/api/manager"; MGJ="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  info "status=$(json_get "d.get('status')" "$MGJ")"
  info "banner=$(json_get "d.get('manager',{}).get('banner','-')" "$MGJ")"
  info "daily_pnl=\$$(json_get "d.get('manager',{}).get('daily_pnl_usd')" "$MGJ") breaker=$(json_get "d.get('manager',{}).get('circuit_breaker')" "$MGJ") paused=$(json_get "d.get('manager',{}).get('paused')" "$MGJ")"
  [[ "$(json_get "d.get('manager',{}).get('circuit_breaker')" "$MGJ")" == "True" ]] && bad "daily-loss circuit breaker TRIPPED — entries blocked until next UTC day" || ok "circuit breaker not tripped"
else
  warn "/api/manager HTTP $HTTP_CODE"
fi

sect "4e. Macro + state file"
http_get "${auth_args[@]}" "$DASH_URL/api/macro"; MACJ="$BODY"
if [[ "$HTTP_CODE" == "200" ]]; then
  MST="$(json_get "d.get('status')" "$MACJ")"
  [[ "$MST" == "STALE" ]] && warn "macro status STALE (no calendar_cache writer wired yet — display-only today, see M1)" || ok "macro status $MST"
fi
DATA_DIR_E="$(env_get DATA_DIR)"; STATE_E="$(env_get STATE_PATH)"
STATE_FILE="${STATE_E:-${DATA_DIR_E:-/opt/gold-trader/data}/engine_state.json}"
if [[ -f "$STATE_FILE" ]]; then
  AGE_MIN="$(( ($(date +%s) - $(stat -c '%Y' "$STATE_FILE" 2>/dev/null || echo 0)) / 60 ))"
  ok "state file $STATE_FILE (${AGE_MIN} min old)"
else
  warn "state file not found at $STATE_FILE (created on first dashboard start)"
fi

# ------------------------------------------------------------ 4f. public URL
sect "4f. Public URL probe (opt-in via DASH_PUBLIC_URL)"
PUB_URL="${DASH_PUBLIC_URL:-$(env_get DASH_PUBLIC_URL)}"
if [[ -z "$PUB_URL" ]]; then
  info "skipped — set DASH_PUBLIC_URL=https://trade.linuxconsulting.my in the env file (or shell env) to enable"
else
  PUB_URL="${PUB_URL%/}"
  info "probing $PUB_URL (read-only GETs, deliberately WITHOUT auth header)"
  http_get "$PUB_URL/"
  case "$HTTP_CODE" in
    200) case "$BODY" in
           *XAUUSD*) ok "public root serves the dashboard (HTTP 200)" ;;
           *) warn "public root HTTP 200 but body is not recognisable dashboard HTML" ;;
         esac ;;
    301|302|307|403) ok "public root HTTP $HTTP_CODE — proxy auth/redirect layer present" ;;
    000) warn "public root unreachable from this host (HTTP 000) — may be hairpin-DNS; retest from outside the LAN" ;;
    *) warn "public root HTTP $HTTP_CODE" ;;
  esac
  http_get "$PUB_URL/api/health"
  case "$HTTP_CODE" in
    401) ok "public /api/health requires auth (401 without token)" ;;
    301|302|307|403) ok "public /api/health HTTP $HTTP_CODE — proxy auth layer present" ;;
    200) if [[ "$CRED_SOURCE" != "none" ]]; then
           bad "public /api/health returned 200 WITHOUT a credential although one is set ($CRED_SOURCE) (proxy stripping/path mismatch?)"
         else
           bad "public /api/health is UNAUTHENTICATED (200, no credential set) — state exposed and /api/arm callable by anyone who finds the URL"
         fi ;;
    000) warn "public /api/health unreachable from this host (HTTP 000) — retest from outside the LAN" ;;
    *) warn "public /api/health HTTP $HTTP_CODE" ;;
  esac
fi

# ------------------------------------------------------------ 5. telegram
sect "5. Telegram (config only unless --telegram-test)"
TG_TOK="$(env_get TELEGRAM_BOT_TOKEN)"; TG_CHAT="$(env_get TELEGRAM_CHAT_ID)"
if [[ -n "$TG_TOK" && -n "$TG_CHAT" ]]; then
  ok "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID set (values never printed)"
else
  warn "Telegram not fully configured (token/chat missing) — alerts will drop with a log warning"
  info "setup: BotFather /newbot -> token; message the bot; curl https://api.telegram.org/bot<TOKEN>/getUpdates -> chat.id; put both in $ENV_FILE"
fi
callers="$(grep -rn 'check_health\|check_tick' --include='*.py' "$APP_DIR/src" "$APP_DIR/app" 2>/dev/null | grep -v 'def check' | wc -l)"
[[ "$callers" -eq 0 ]] && warn "code scan: Watchdog.check_health/check_tick have NO callers (mt5_disconnected/tick_stale alerts cannot fire yet — see T1)"
if [[ "$TG_TEST" -eq 1 ]]; then
  if [[ -z "$TG_TOK" || -z "$TG_CHAT" ]]; then
    warn "--telegram-test requested but token/chat empty — skipping (nothing sent)"
  else
    TG_RESULT="$(TG_TOKEN="$TG_TOK" TG_CHAT="$TG_CHAT" "$PY" - <<'PYEOF' 2>/dev/null
import json, os, urllib.request
tok, chat = os.environ["TG_TOKEN"], os.environ["TG_CHAT"]
try:
    with urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getMe", timeout=10) as r:
        me = json.loads(r.read()).get("result", {})
    body = json.dumps({"chat_id": chat, "text": "[gold-trader] preflight test message — if you can read this, Telegram alerts work."}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        sent = json.loads(r.read()).get("ok")
    print(f"bot=@{me.get('username')} sendMessage_ok={sent}")
except Exception as e:
    print(f"ERROR {type(e).__name__}: {e}")
PYEOF
)"
    case "$TG_RESULT" in
      *sendMessage_ok=True*) ok "Telegram live test sent ($TG_RESULT)" ;;
      ERROR*) bad "Telegram test failed: $TG_RESULT (check token, chat id, outbound 443 to api.telegram.org)" ;;
      *) warn "Telegram test inconclusive: $TG_RESULT" ;;
    esac
  fi
fi

# ------------------------------------------------------------ 6. known-issue code scan
sect "6. Known-issue code scan (from docs/verification-2026-12-25.md)"
if grep -q 'ORDER_TYPE_SELL' "$APP_DIR/bridge/mt5_bridge.py" 2>/dev/null && \
   "$PY" -c "
import re,sys
src=open(sys.argv[1]).read()
m=re.search(r'parsed\.path == ./close.{0,700}', src, re.S)
sys.exit(0 if (m and 'ORDER_TYPE_SELL' in m.group(0) and 'ORDER_TYPE_BUY' not in m.group(0)) else 1)
" "$APP_DIR/bridge/mt5_bridge.py" 2>/dev/null; then
  warn "B2 present in this checkout: bridge /close hard-codes SELL (live SELL closes would fail) — fix before Monday live"
else
  ok "B2 pattern not found in bridge /close (fixed, or code changed — verify manually)"
fi
if grep -q 'PUBLIC_PATHS' "$APP_DIR/app/main.py" 2>/dev/null && grep -q 'query_params' "$APP_DIR/app/routers/dashboard.py" 2>/dev/null; then
  if [[ "$CRED_SOURCE" != "none" ]]; then
    ok "B1 fix present (allowlist covers /api + /control, ws credential check) and a dashboard credential is SET ($CRED_SOURCE)"
  else
    warn "B1 fix present in code but NO dashboard credential is set (DASHBOARD_PASSWORD or DASHBOARD_AUTH_TOKEN) — set one and restart the dashboard"
  fi
else
  warn "B1 present in this checkout: auth middleware only guards /api/* (not /control, not /ws) — keep 127.0.0.1 + SSH tunnel until fixed"
fi

# ------------------------------------------------------------ 7. opt-in gates
if [[ "$PROBE" -eq 1 ]]; then
  sect "7. Order-gate probe (--probe-order-gate)"
  bdry="$(json_get "str(d.get('dry_run')).lower()" "$HEALTH_B")"
  http_get "${auth_args[@]}" "$DASH_URL/api/health"; HD2="$BODY"
  ddry="$(json_get "str(d.get('dry_run')).lower()" "$HD2")"
  if [[ "$bdry" == "true" && "$ddry" == "true" ]]; then
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 -X POST "$BRIDGE_URL/order" \
      -H 'Content-Type: application/json' \
      -d '{"symbol":"XAUUSD.s","volume":0.01,"type":"BUY","magic":37571431}' 2>/dev/null || echo 000)"
    if [[ "$CODE" == "403" ]]; then ok "POST /order probe -> 403 blocked under DRY_RUN=true (safety gate works)"
    elif [[ "$CODE" == "200" ]]; then bad "POST /order probe -> 200 ACCEPTED while dry_run flags read true — investigate immediately"
    else warn "POST /order probe -> HTTP $CODE (expected 403)"; fi
  else
    warn "probe aborted: dry_run flags not both true (bridge=$bdry dashboard=$ddry) — nothing sent"
  fi
fi

if [[ "$RUN_TESTS" -eq 1 ]]; then
  sect "8. Test suite (--run-tests)"
  if (cd "$APP_DIR" && "$PY" -m pytest tests/ -q) > /tmp/server-check-pytest.log 2>&1; then
    ok "pytest passed: $(tail -1 /tmp/server-check-pytest.log)"
  else
    bad "pytest FAILED — see tail below"; tail -15 /tmp/server-check-pytest.log | sed 's/^/         /'
  fi
fi

# ------------------------------------------------------------ summary
sect "SUMMARY"
printf 'PASS=%s WARN=%s FAIL=%s\n' "$PASS" "$WARN" "$FAIL"
if [[ "$FAIL" -gt 0 ]]; then
  echo "VERDICT: FAIL — fix the [FAIL] items above before any live switch."
  echo "(Full Monday checklist: docs/verification-2026-12-25.md §4 + docs/deployment.md §4)"
  exit 1
fi
echo "VERDICT: no FAILs. [WARN] items are pre-Monday wiring/config notes — review each before flipping DRY_RUN."
exit 0
