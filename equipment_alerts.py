"""便名と実際の機材を照合する通知ルール用ヘルパー。"""

import re
import time
from datetime import datetime, timedelta, timezone


# IATA航空会社コード → ICAOコード(コールサインの先頭3文字)。
# 「JL123」を「JAL123」に変換するために使う。足りない航空会社は追記してよい。
IATA_TO_ICAO = {
    # 日本
    "JL": "JAL", "NH": "ANA", "MM": "APJ", "GK": "JJP", "BC": "SKY", "7G": "SFJ",
    "NU": "JTA", "HD": "ADO", "IJ": "SJO", "6J": "SNJ", "FW": "IBX", "OC": "ORC",
    "3X": "JAC",
    # アジア・オセアニア
    "KE": "KAL", "OZ": "AAR", "7C": "JJA", "LJ": "JNA", "TW": "TWB", "BX": "ABL",
    "CX": "CPA", "UO": "HKE", "HX": "CRK", "CI": "CAL", "BR": "EVA", "IT": "TTW",
    "CA": "CCA", "MU": "CES", "CZ": "CSN", "HU": "CHH", "3U": "CSC",
    "SQ": "SIA", "TR": "TGW", "TG": "THA", "FD": "AIQ", "VN": "HVN", "VJ": "VJC",
    "PR": "PAL", "MH": "MAS", "AK": "AXM", "GA": "GIA", "AI": "AIC",
    "QF": "QFA", "JQ": "JST", "3K": "JSA", "NZ": "ANZ", "VA": "VOZ",
    # 北米・欧州・中東
    "AA": "AAL", "DL": "DAL", "UA": "UAL", "AC": "ACA", "HA": "HAL", "AS": "ASA",
    "BA": "BAW", "LH": "DLH", "AF": "AFR", "KL": "KLM", "AY": "FIN", "TK": "THY",
    "EK": "UAE", "QR": "QTR", "EY": "ETD",
    # 貨物
    "FX": "FDX", "5X": "UPS", "KZ": "NCA", "CV": "CLX", "5Y": "GTI", "K4": "CKS",
    "KD": "WGN",
}


def canonical_callsign(value):
    callsign = compact(value)
    match = re.fullmatch(r"([A-Z]{3}|[A-Z0-9]{2})(\d{1,6})([A-Z][A-Z0-9]{0,3})?", callsign)
    if not match:
        return callsign
    airline, number, suffix = match.groups()
    return IATA_TO_ICAO.get(airline, airline) + str(int(number)) + (suffix or "")


def parse_monitor_expiry(value, now=None):
    """期間またはJSTの日付を監視終了時刻へ変換する。"""
    text = str(value or "").strip().lower()
    if not text:
        return None
    now = time.time() if now is None else now
    relative = re.fullmatch(r"(\d+)([hd])", text)
    if relative:
        expiry = now + int(relative[1]) * (3600 if relative[2] == "h" else 86400)
    else:
        parsed = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=9)))
        expiry = (parsed + timedelta(days=1)).timestamp()
    if not 0 < expiry - now <= 90 * 86400:
        raise ValueError("監視期限は現在から90日以内で指定してください")
    return expiry


def rule_expired(rule, now=None):
    expiry = rule.get("expires_at")
    return isinstance(expiry, (int, float)) and expiry <= (time.time() if now is None else now)


def track_flight_operation(operations, aircraft, now, planned_arrival=None):
    """同じ便名を再使用する別運航を、着陸・離陸や日程の変化から識別する。"""
    callsign = canonical_callsign(aircraft.get("flight"))
    icao24 = str(aircraft.get("hex") or "").lower()
    key = f"{icao24}:{callsign}"
    stamp = aircraft.get("_position_observed_at")
    stamp = float(stamp) if isinstance(stamp, (int, float)) else now
    previous = operations.get(key) or {}
    old_stamp = float(previous.get("last_seen") or 0)
    if previous and stamp < old_stamp - 1:
        return previous["token"], bool(previous.get("new_operation")), False
    ground = aircraft.get("alt_baro") == "ground"
    altitude = aircraft.get("alt_baro")
    airborne = isinstance(altitude, (int, float)) and altitude > 200
    phase = "ground" if ground else "airborne" if airborne else previous.get("phase", "unknown")
    old_schedule = previous.get("planned_arrival")
    schedule_changed = (
        isinstance(planned_arrival, (int, float)) and isinstance(old_schedule, (int, float))
        and planned_arrival - old_schedule >= 6 * 3600
        and (stamp - old_stamp >= 2 * 3600 or (
            previous.get("phase") == "ground" and previous.get("seen_airborne")
        ))
    )
    took_off_again = (
        airborne and previous.get("phase") == "ground" and previous.get("seen_airborne")
        and stamp - float(previous.get("ground_since") or stamp) >= 300
    )
    climb = aircraft.get("baro_rate")
    after_gap = (
        airborne and stamp - old_stamp >= 6 * 3600
        and altitude <= 12000 and isinstance(climb, (int, float)) and climb > 200
    )
    long_absence = stamp - old_stamp >= 20 * 3600
    new_operation = bool(previous and (schedule_changed or took_off_again or after_gap or long_absence))
    if not previous or new_operation:
        state = {
            "token": str(int(stamp * 1000)),
            "last_seen": stamp, "phase": phase, "seen_airborne": airborne,
            "new_operation": new_operation, "planned_arrival": planned_arrival,
            "ground_since": stamp if ground else None,
        }
    else:
        state = dict(previous)
        state.update(last_seen=max(stamp, old_stamp), phase=phase,
                     seen_airborne=bool(previous.get("seen_airborne") or airborne))
        if ground and previous.get("phase") != "ground":
            state["ground_since"] = stamp
        if planned_arrival is not None:
            state["planned_arrival"] = planned_arrival
    changed = state != previous
    operations[key] = state
    for old_key, item in list(operations.items()):
        if old_key != key and now - float(item.get("last_seen") or 0) > 3 * 86400:
            del operations[old_key]
            changed = True
    return state["token"], bool(state.get("new_operation")), changed


TYPE_ALIASES = {
    "7478": "B748", "7478I": "B748", "7478F": "B748",
    "B7478": "B748", "B7478I": "B748", "B7478F": "B748",
    "74H": "B748", "74N": "B748",
    "747400": "B744", "B747400": "B744", "744": "B744",
    "777200": "B772", "B777200": "B772", "772": "B772",
    "777200ER": "B772", "B777200ER": "B772",
    "777200LR": "B77L", "B777200LR": "B77L", "777F": "B77L", "B777F": "B77L", "77L": "B77L",
    "777300": "B773", "B777300": "B773", "773": "B773",
    "B777300ER": "B77W",
    "MD11F": "MD11", "M11": "MD11", "M1F": "MD11",
    "A3501000": "A35K", "3501000": "A35K", "351": "A35K",
    "78710": "B78X", "B78710": "B78X", "78X": "B78X",
    "737800": "B738", "B737800": "B738", "738": "B738",
    "A320200": "A320", "A320NEO": "A20N", "32N": "A20N",
    "A321200": "A321", "A321NEO": "A21N", "32Q": "A21N",
    "77W": "B77W",
    "B773ER": "B77W",
    "777300ER": "B77W",
    "359": "A359",
    "350900": "A359",
    "A350900": "A359",
    "789": "B789",
    "7879": "B789",
    "B7879": "B789",
    "788": "B788",
    "7878": "B788",
    "B7878": "B788",
    "388": "A388",
    "A380": "A388",
    "A380800": "A388",
}


def compact(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def normalize_equipment(value):
    key = compact(value)
    for manufacturer in ("MCDONNELLDOUGLAS", "BOEING", "AIRBUS"):
        if key.startswith(manufacturer):
            key = key[len(manufacturer):]
            break
    return TYPE_ALIASES.get(key, key)


def normalize_flight(value):
    return compact(value)


def aircraft_matches(aircraft, requested):
    wanted = normalize_equipment(requested)
    if not wanted:
        return False
    candidates = {
        normalize_equipment(aircraft.get("t")),
        normalize_equipment(aircraft.get("desc")),
    }
    description = compact(aircraft.get("desc"))
    if wanted == "B77W" and "777300ER" in description:
        candidates.add("B77W")
    return wanted in candidates


def empty_store():
    return {"next_id": 1, "rules": [], "notified": {}}


def add_rule(store, *, owner_id, scope, flight, equipment):
    flight = normalize_flight(flight)
    equipment = normalize_equipment(equipment)
    for rule in store["rules"]:
        if (
            str(rule["owner_id"]) == str(owner_id)
            and rule["scope"] == scope
            and rule["flight"] == flight
            and normalize_equipment(rule["equipment"]) == equipment
        ):
            return rule, False
    rule = {
        "id": int(store.get("next_id", 1)),
        "owner_id": str(owner_id),
        "scope": scope,
        "flight": flight,
        "equipment": equipment,
    }
    store["next_id"] = rule["id"] + 1
    store["rules"].append(rule)
    return rule, True
