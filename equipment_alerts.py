"""便名と実際の機材を照合する通知ルール用ヘルパー。"""

import re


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
