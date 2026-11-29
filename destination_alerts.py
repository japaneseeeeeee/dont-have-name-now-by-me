"""指定機体が指定空港へ向かう便を検出する早期通知ルール。"""
import hashlib
import re
import time

MAX_RULES = 50
SUPPRESS_SECONDS = 20 * 60 * 60
CONFIRMATIONS_REQUIRED = 2
CONFIRMATION_MAX_GAP_SECONDS = 5 * 60
PENDING_RETENTION_SECONDS = 15 * 60
AIRPORT_RE = re.compile(r"^[A-Z0-9]{3,4}$")

def empty_store():
    return {"next_id": 1, "rules": [], "notified": {}, "pending": {}}

def normalize_airport(value):
    code = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    return code if AIRPORT_RE.fullmatch(code) else ""

def add_rule(store, *, registration="", icao24="", aircraft_type, destination, owner_id, scope="server", airline=""):
    destination = normalize_airport(destination)
    if not destination or (airline and (scope != "personal" or icao24)):
        return None, False
    normalized_icao = str(icao24 or "").strip().lower()
    owner_id = str(owner_id)
    for rule in store.setdefault("rules", []):
        if (rule.get("icao24") == normalized_icao
                and rule.get("airline", "") == airline
                and (not airline or rule.get("type") == aircraft_type)
                and rule.get("destination") == destination
                and rule.get("scope", "server") == scope
                and str(rule.get("owner_id")) == owner_id):
            return rule, False
    rule = {"id": int(store.get("next_id", 1)), "registration": str(registration or normalized_icao).upper(), "icao24": normalized_icao, "type": aircraft_type or "不明", "destination": destination, "owner_id": owner_id, "scope": scope, "created_at": time.time()}
    if airline:
        rule["airline"] = airline
    store["next_id"] = rule["id"] + 1
    store["rules"].append(rule)
    return rule, True


def format_rule_target(rule):
    if rule.get("airline"):
        return f"`{rule['airline']}` ＋ `{rule['type']}`"
    return f"`{rule['registration']}`"

def airport_codes(airport):
    if not isinstance(airport, dict):
        return set()
    return {str(airport.get(key) or "").strip().upper() for key in ("iata_code", "icao_code") if airport.get(key)}

def route_matches_destination(route, destination):
    return normalize_airport(destination) in airport_codes((route or {}).get("destination"))

def event_fingerprint(rule, aircraft, route):
    callsign = str(aircraft.get("flight") or "").strip().upper()
    origin = "/".join(sorted(airport_codes(route.get("origin"))))
    destination = "/".join(sorted(airport_codes(route.get("destination"))))
    aircraft_icao = rule.get("icao24") or str(aircraft.get("hex") or "").strip().lower().lstrip("~")
    raw = f"{rule.get('scope', 'server')}|{rule.get('owner_id')}|{rule.get('id')}|{aircraft_icao}|{callsign}|{origin}|{destination}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

def should_notify(notified, fingerprint, now=None):
    now = time.time() if now is None else now
    try:
        last = float(notified.get(fingerprint, 0))
    except (TypeError, ValueError):
        last = 0
    return not last or now - last >= SUPPRESS_SECONDS

def prune_notified(notified, now=None):
    now = time.time() if now is None else now
    cutoff = now - 3 * 86400
    cleaned = {}
    for key, stamp in (notified or {}).items():
        try:
            if float(stamp) >= cutoff:
                cleaned[key] = float(stamp)
        except (TypeError, ValueError):
            continue
    return cleaned


def observe_candidate(pending, fingerprint, now=None):
    """同じ便・経路が連続して確認できた回数を保存し、通知可能ならTrueを返す。"""
    now = time.time() if now is None else float(now)
    previous = (pending or {}).get(fingerprint)
    try:
        gap = now - float((previous or {}).get("last_seen", 0))
        continuous = 0 <= gap <= CONFIRMATION_MAX_GAP_SECONDS
        previous_count = int((previous or {}).get("count", 0))
    except (AttributeError, TypeError, ValueError):
        continuous = False
        previous_count = 0
    count = previous_count + 1 if continuous else 1
    pending[fingerprint] = {"count": count, "last_seen": now}
    return count >= CONFIRMATIONS_REQUIRED


def prune_pending(pending, now=None):
    now = time.time() if now is None else float(now)
    cutoff = now - PENDING_RETENTION_SECONDS
    cleaned = {}
    for key, value in (pending or {}).items():
        try:
            if float(value.get("last_seen", 0)) >= cutoff:
                cleaned[key] = {
                    "count": max(1, int(value.get("count", 1))),
                    "last_seen": float(value["last_seen"]),
                }
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return cleaned
