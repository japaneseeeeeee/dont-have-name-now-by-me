"""指定機体が指定空港へ向かう便を検出する早期通知ルール。"""
import hashlib
import re
import time
from datetime import datetime, timedelta, timezone

MAX_RULES = 50
SUPPRESS_SECONDS = 20 * 60 * 60
CONFIRMATIONS_REQUIRED = 2
CONFIRMATION_MAX_GAP_SECONDS = 5 * 60
PENDING_RETENTION_SECONDS = 15 * 60
AIRPORT_RE = re.compile(r"^[A-Z0-9]{3,4}$")
DESTINATION_ARRIVALS_PREFIX = "/internal/destination-arrivals/"
RECENT_ARRIVAL_SECONDS = 90 * 60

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


def _compact(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _flight_identity(value, iata_to_icao):
    flight = _compact(value)
    match = re.fullmatch(r"([A-Z]{3}|[A-Z0-9]{2})([0-9]{1,6})([A-Z][A-Z0-9]{0,3})?", flight)
    if not match:
        return flight
    airline, number, suffix = match.groups()
    return iata_to_icao.get(airline, airline) + str(int(number)) + (suffix or "")


def _arrival_time(movement, country, keys=("revisedTime", "predictedTime", "scheduledTime")):
    for key in keys:
        value = movement.get(key) or {}
        if not isinstance(value, dict):
            continue
        for zone in ("utc", "local"):
            try:
                stamp = datetime.fromisoformat(str(value.get(zone) or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if stamp.tzinfo:
                return stamp.timestamp()
            if zone == "utc":
                return stamp.replace(tzinfo=timezone.utc).timestamp()
            if country == "JP":
                return stamp.replace(tzinfo=timezone(timedelta(hours=9))).timestamp()
    return None


def match_scheduled_arrival(arrivals, aircraft, callsign, iata_to_icao, *, airport, now, eta_minutes, arrived=False):
    """当日の到着予定と飛行中の便を照合し、曖昧な便・機材の矛盾は除外する。"""
    live_flight = _flight_identity(callsign, iata_to_icao)
    live_reg, live_hex = _compact(aircraft.get("r")), _compact(aircraft.get("hex"))
    destination_codes = airport_codes(airport)
    # 機体番号を持つAeroDataBoxの同じ運航を弱いAirLabsデータで上書きしない。
    expected_time = now + eta_minutes * 60
    primary_evidence = False
    for row in arrivals:
        if not isinstance(row, dict) or row.get("_arrival_provider") == "AirLabs":
            continue
        movement = row.get("arrival")
        if not isinstance(movement, dict):
            continue
        identities = {_flight_identity(row.get("number"), iata_to_icao),
                      _flight_identity(row.get("callSign") or row.get("callsign"), iata_to_icao)}
        eta = _arrival_time(movement, airport.get("country"))
        if live_flight and live_flight in identities and eta is not None and abs(eta - expected_time) <= 2 * 3600:
            primary_evidence = True
            break
    matches = {}
    for row in arrivals:
        if primary_evidence and isinstance(row, dict) and row.get("_arrival_provider") == "AirLabs":
            continue
        if not isinstance(row, dict):
            continue
        status = _compact(row.get("status"))
        if status in {"CANCELED", "CANCELLED", "DIVERTED", "CANCELEDUNCERTAIN"}:
            continue
        if arrived != (status in {"ARRIVED", "LANDED"}):
            continue
        details = row.get("aircraft") or {}
        arrival = row.get("arrival") or {}
        departure = row.get("departure") or {}
        if not all(isinstance(item, dict) for item in (details, arrival, departure)):
            continue
        arrival_airport = arrival.get("airport") or {}
        if not isinstance(arrival_airport, dict):
            continue
        arrival_codes = {_compact(arrival_airport.get(key)) for key in ("iata", "icao")}
        if arrival_codes - {""} and not arrival_codes.intersection(destination_codes):
            continue
        reg, icao24 = _compact(details.get("reg")), _compact(details.get("icao24") or details.get("modeS"))
        if (reg and live_reg and reg != live_reg) or (icao24 and live_hex and icao24 != live_hex):
            continue
        atc = _flight_identity(row.get("callSign") or row.get("callsign"), iata_to_icao)
        number = _flight_identity(row.get("number"), iata_to_icao)
        if atc and atc != live_flight:
            continue
        same_aircraft = bool((reg and reg == live_reg) or (icao24 and icao24 == live_hex))
        same_flight = bool(live_flight and live_flight in {atc, number})
        if not same_flight:
            continue
        eta = _arrival_time(arrival, airport.get("country"))
        if arrived:
            actual = _arrival_time(arrival, airport.get("country"), ("runwayTime", "actualTime"))
            observed = aircraft.get("_position_observed_at", aircraft.get("_monitor_last_contact"))
            if (not same_flight or not same_aircraft or actual is None
                    or not isinstance(observed, (int, float))
                    or not now - RECENT_ARRIVAL_SECONDS <= actual <= now
                    or abs(actual - observed) > 20 * 60):
                continue
        elif (eta is None or not now - 30 * 60 <= eta <= now + 6 * 3600
                or abs(eta - (now + eta_minutes * 60)) > 2 * 3600):
            continue
        origin = departure.get("airport") or {}
        if not isinstance(origin, dict):
            continue
        origin_iata, origin_icao = _compact(origin.get("iata")), _compact(origin.get("icao"))
        if {origin_iata, origin_icao}.intersection(destination_codes):
            continue
        if not (origin_iata or origin_icao) and not (same_flight and same_aircraft):
            continue
        flight = _compact(row.get("number")) or _compact(callsign)
        item = {
            "origin": {"name": origin.get("name") if origin_iata or origin_icao else "出発地不明",
                       "iata_code": origin_iata, "icao_code": origin_icao},
            "destination": airport,
            "flight_iata": flight,
            "arrivals_source": True,
            "arrival_provider": row.get("_arrival_provider") or "AeroDataBox",
            "scheduled_arrival": eta,
            "planned_arrival": _arrival_time(arrival, airport.get("country"), ("scheduledTime",)),
            "matched_flight_and_aircraft": same_flight and same_aircraft,
        }
        if arrived:
            item["confirmed_arrival"] = actual
        key = (origin_iata or origin_icao, number or atc, eta)
        if key not in matches or item["matched_flight_and_aircraft"]:
            matches[key] = item
    return next(iter(matches.values())) if len(matches) == 1 else None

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


def observe_candidate(pending, fingerprint, now=None, position_time=None):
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
    previous_position = (previous or {}).get("position_time") if isinstance(previous, dict) else None
    if (continuous and isinstance(position_time, (int, float))
            and isinstance(previous_position, (int, float))
            and position_time <= previous_position + 1):
        return False
    count = previous_count + 1 if continuous else 1
    pending[fingerprint] = {"count": count, "last_seen": now}
    if isinstance(position_time, (int, float)):
        pending[fingerprint]["position_time"] = position_time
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
                if isinstance(value.get("position_time"), (int, float)):
                    cleaned[key]["position_time"] = float(value["position_time"])
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return cleaned
