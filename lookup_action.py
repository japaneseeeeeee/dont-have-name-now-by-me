import os
import sys
import json
import gzip
import csv
import urllib.request
import urllib.error
import urllib.parse
import re
import hashlib
import hmac
import time
from datetime import datetime, timezone

from equipment_alerts import normalize_equipment
from system_metrics import service_for_url

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
DISCORD_TOKEN = os.environ["DISCORD_BOT_TOKEN"]

API = "https://api.github.com"
TAR1090_URL = "https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz"
IATA_TO_ICAO = {
    "JL": "JAL", "NH": "ANA", "MM": "APJ", "GK": "JJP", "BC": "SKY",
    "7G": "SFJ", "NU": "JTA", "HD": "ADO", "IJ": "SJO", "6J": "SNJ",
    "FW": "IBX", "OC": "ORC", "3X": "JAC", "KE": "KAL", "OZ": "AAR",
    "CX": "CPA", "CI": "CAL", "BR": "EVA", "SQ": "SIA", "TG": "THA",
    "VN": "HVN", "PR": "PAL", "QF": "QFA", "NZ": "ANZ", "AA": "AAL",
    "DL": "DAL", "UA": "UAL", "AC": "ACA", "HA": "HAL", "BA": "BAW",
    "LH": "DLH", "AF": "AFR", "KL": "KLM", "AY": "FIN", "EK": "UAE",
    "QR": "QTR", "EY": "ETD", "FX": "FDX", "5X": "UPS", "KZ": "NCA",
}
_action_usage = {}


def request(url, method="GET", data=None, headers=None, timeout=60):
    h = {"User-Agent": "aircraft-alert-action/1.0"}
    if headers:
        h.update(headers)

    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=h, method=method)
    start = time.monotonic()
    status = "通信失敗"
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status = r.status
            return r.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        raise
    finally:
        service = service_for_url(url)
        row = _action_usage.setdefault(service, {"attempts": 0, "success": 0, "errors": 0, "limited": 0, "duration": 0})
        row["attempts"] += 1
        ok = isinstance(status, int) and 200 <= status < 400
        row["success"] += int(ok)
        row["errors"] += int(not ok)
        row["limited"] += int(status == 429)
        row["duration"] += round(time.monotonic() - start, 3)
        row["last_status"] = str(status)
        row["last_at"] = time.time()


def publish_action_usage():
    if not _action_usage or not os.environ.get("GITHUB_RUN_ID"):
        return
    payload = {"run_id": f"{os.environ['GITHUB_RUN_ID']}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}", "providers": _action_usage}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(DISCORD_TOKEN.encode(),
                         f"aircraft-admin-action:v1\n{stamp}\n{hashlib.sha256(body).hexdigest()}".encode(),
                         hashlib.sha256).hexdigest()
    try:
        req = urllib.request.Request("https://aircraft-alert.rwy-jp.workers.dev/internal/admin-action-usage",
            data=body, method="POST", headers={
                "Content-Type": "application/json", "X-Snapshot-Time": stamp, "X-Snapshot-Signature": signature,
            })
        with urllib.request.urlopen(req, timeout=8):
            pass
    except (OSError, urllib.error.URLError):
        print("管理サイトへのAPI利用数送信に失敗")


def discord_send(channel_id, text, components=None):
    payload = {
        "content": text[:2000],
        "allowed_mentions": {"parse": []},
    }
    if components:
        payload["components"] = components
    request(
        f"https://discord.com/api/v10/channels/{channel_id}/messages",
        method="POST",
        data=payload,
        headers={"Authorization": f"Bot {DISCORD_TOKEN}"},
    )


def normalize_reg(reg):
    return reg.replace("-", "").replace(" ", "").upper()


def load_watchlist():
    try:
        with open("watchlist.json", encoding="utf-8") as stream:
            value = json.load(stream)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def watchlist_status(watchlist, icao24, registration):
    entry = watchlist.get(str(icao24 or "").lower())
    if entry is None and registration:
        target = normalize_reg(registration)
        entry = next((value for value in watchlist.values()
                      if normalize_reg(normalize_watch_entry(value)[0]) == target), None)
    if entry is None:
        return "未登録"
    data = entry if isinstance(entry, dict) else {}
    priority = str(data.get("priority") or "NORMAL").upper()
    until = float(data.get("special_until") or 0)
    if priority == "SPECIAL" and until and until <= datetime.now(timezone.utc).timestamp():
        priority = str(data.get("priority_after_special") or "NORMAL").upper()
    badge = {"SPECIAL": "🚨 SPECIAL", "WATCH": "👁️ WATCH"}.get(priority, "👁️ 監視中")
    if priority == "SPECIAL" and until:
        badge += f"（<t:{int(until)}:R>まで）"
    if data.get("nationwide_alert") is True:
        badge += " · 全国通知ON"
    return badge


def normalize_watch_entry(value):
    if isinstance(value, dict):
        return str(value.get("label") or "?"), str(value.get("type") or "不明")
    return str(value), "不明"


def lookup_tar1090(registration):
    target = normalize_reg(registration)

    print("Downloading tar1090 aircraft database...")
    raw = request(TAR1090_URL)

    print("Searching database...")
    text = gzip.decompress(raw).decode("utf-8", errors="replace")

    for line in text.splitlines():
        parts = line.split(";", 5)

        if len(parts) < 5:
            continue

        if normalize_reg(parts[1]) != target:
            continue

        icao24 = parts[0].strip().lower()
        canonical_reg = parts[1].strip() or registration.upper()
        typecode = parts[2].strip()
        desc = parts[4].strip()

        if desc and typecode:
            type_name = f"{desc} ({typecode})"
        else:
            type_name = desc or typecode or "不明"

        return icao24, type_name, canonical_reg

    return None


def search_tar1090(query, limit=5, offset=0):
    """登録記号の一部・ICAO24・機種コード・機種名から候補を探す。"""
    target = normalize_reg(query)
    equipment_target = normalize_equipment(query)
    if len(target) < 3:
        return []

    print("Downloading tar1090 aircraft database for candidate search...")
    raw = request(TAR1090_URL)
    text = gzip.decompress(raw).decode("utf-8", errors="replace")
    matches = []
    for line in text.splitlines():
        parts = line.split(";", 5)
        if len(parts) < 5:
            continue
        icao24 = parts[0].strip().lower()
        registration = parts[1].strip()
        typecode = parts[2].strip()
        description = parts[4].strip()
        year_match = re.search(r"(?:19|20)\d{2}", parts[5]) if len(parts) > 5 else None
        year = year_match.group(0) if year_match else ""
        normalized_reg = normalize_reg(registration)
        normalized_icao24 = normalize_reg(icao24)
        normalized_typecode = normalize_equipment(typecode)
        searchable = normalize_reg(f"{icao24} {typecode} {description}")
        if (target not in normalized_reg
                and target not in searchable
                and equipment_target != normalized_typecode):
            continue
        item = {
            "icao24": icao24,
            "registration": registration or "不明",
            "typecode": typecode,
            "description": description,
            "year": year,
        }
        # 登録記号・ICAO24の一致を最優先にする。機種コード検索では、
        # 日本の利用者が探している可能性が高いJA登録機を先に表示する。
        item["_search_rank"] = (
            0 if normalized_reg == target else
            1 if normalized_icao24 == target else
            2 if normalized_reg.startswith(target) else
            3 if equipment_target == normalized_typecode and normalized_reg.startswith("JA") else
            4 if equipment_target == normalized_typecode else
            5
        )
        matches.append(item)

    matches.sort(key=lambda item: (
        item["_search_rank"],
        normalize_reg(item["registration"]),
        item["icao24"],
    ))
    for item in matches:
        item.pop("_search_rank", None)
    return matches[offset:offset + limit]


def enrich_years_from_local_database(items, path="aircraftDatabase.csv"):
    """OpenSkyの同梱DBに年情報があれば候補へ補完する（外部API消費なし）。"""
    missing = {
        str(item.get("icao24") or "").lower(): item
        for item in items
        if item.get("icao24") and not item.get("year")
    }
    if not missing or not os.path.exists(path):
        return items
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as stream:
            for row in csv.DictReader(stream):
                item = missing.get(str(row.get("icao24") or "").lower())
                if not item:
                    continue
                year_match = re.search(
                    r"(?:19|20)\d{2}",
                    " ".join(str(row.get(key) or "") for key in ("built", "firstflightdate", "registered")),
                )
                if year_match:
                    item["year"] = year_match.group(0)
                if not item.get("description") and row.get("model"):
                    item["description"] = row["model"]
                missing.pop(str(row.get("icao24") or "").lower(), None)
                if not missing:
                    break
    except (OSError, csv.Error) as error:
        print(f"Local aircraft year lookup failed: {type(error).__name__}: {error}")
    return items


def looks_like_type_code(query):
    target = normalize_reg(query)
    normalized = normalize_equipment(query)
    return normalized != target or bool(re.fullmatch(r"[A-Z][0-9][A-Z0-9]{2}", normalized))


def airline_matches(aircraft, airline):
    wanted = normalize_reg(airline)
    if not wanted:
        return True
    wanted_icao = IATA_TO_ICAO.get(wanted, wanted)
    callsign = normalize_reg(aircraft.get("flight") or "")
    operator = normalize_reg(aircraft.get("ownOp") or aircraft.get("operator") or "")
    return callsign.startswith(wanted) or callsign.startswith(wanted_icao) or wanted in operator


def lookup_live_type(query, airline=""):
    """機種コードに一致する現在飛行中の機体を取得する。"""
    if not looks_like_type_code(query):
        return []
    typecode = normalize_equipment(query)
    try:
        payload = json.loads(request(
            "https://api.adsb.lol/v2/type/" + urllib.parse.quote(typecode),
            timeout=15,
        ))
    except Exception as error:
        print(f"ADS-B type lookup failed: {type(error).__name__}: {error}")
        return []
    results = []
    for aircraft in payload.get("ac") or []:
        if not airline_matches(aircraft, airline):
            continue
        icao24 = str(aircraft.get("hex") or "").lower()
        registration = str(aircraft.get("r") or "").upper()
        if not icao24 or not registration:
            continue
        results.append({
            "icao24": icao24,
            "registration": registration,
            "typecode": str(aircraft.get("t") or typecode),
            "description": str(aircraft.get("desc") or ""),
            "live": True,
            "callsign": str(aircraft.get("flight") or "").strip(),
        })
    return sorted(results, key=lambda item: (
        not normalize_reg(item["registration"]).startswith("JA"),
        normalize_reg(item["registration"]),
    ))


def search_result_components(results, query="", airline="", next_offset=None):
    buttons = []
    for item in results[:5]:
        registration = item["registration"]
        if registration == "不明":
            continue
        buttons.append({
            "type": 2,
            "style": 1,
            "label": f"{registration} を登録"[:80],
            "custom_id": f"watchadd|{item['icao24']}|{registration}"[:100],
        })
    rows = [{"type": 1, "components": buttons}] if buttons else []
    if next_offset is not None:
        encoded_query = urllib.parse.quote(query, safe="")
        encoded_airline = urllib.parse.quote(airline, safe="")
        custom_id = f"searchpage|{next_offset}|{encoded_query}|{encoded_airline}"
        if len(custom_id.encode("utf-8")) <= 100:
            rows.append({"type": 1, "components": [{
                "type": 2,
                "style": 2,
                "label": "次の5件",
                "emoji": {"name": "➡️"},
                "custom_id": custom_id,
            }]})
    return rows


def format_search_results(query, results, airline="", offset=0):
    lines = [f"🔎 **「{query}」の検索結果**", "登録する機体のボタンを押してください。", ""]
    if airline:
        lines.insert(1, f"航空会社: **{airline}**（現在飛行中の機体）")
    for item in results:
        aircraft_type = item.get("description") or item.get("typecode") or "不明"
        if item.get("description") and item.get("typecode"):
            aircraft_type = f"{item['description']} ({item['typecode']})"
        callsign = item.get("callsign")
        live = (f"🟢 飛行中{' · ' + callsign if callsign else ''}"
                if item.get("live") else "⚪ 機体データベース")
        lines.append(f"**{item['registration']}**｜`{item['icao24']}`｜{aircraft_type}\n{live}")
    if offset:
        lines.append(f"\n{offset + 1}件目から表示")
    lines.append("\n※ watchlistへの登録は管理者のみ実行できます。")
    return "\n".join(lines)


def info_search_result_components(results, query="", next_offset=None):
    buttons = []
    for item in results[:5]:
        registration = item.get("registration") or "不明"
        icao24 = str(item.get("icao24") or "").lower()
        if registration == "不明" or not re.fullmatch(r"[0-9a-f]{6}", icao24):
            continue
        custom_id = "|".join([
            "inforesult",
            icao24,
            urllib.parse.quote(registration, safe=""),
            urllib.parse.quote(str(item.get("typecode") or ""), safe=""),
            urllib.parse.quote(str(item.get("year") or ""), safe=""),
        ])
        buttons.append({
            "type": 2,
            "style": 1,
            "label": f"{registration} の詳細"[:80],
            "custom_id": custom_id[:100],
        })
    rows = [{"type": 1, "components": buttons}] if buttons else []
    if next_offset is not None:
        encoded_query = urllib.parse.quote(query, safe="")
        custom_id = f"infopage|{next_offset}|{encoded_query}"
        if len(custom_id.encode("utf-8")) <= 100:
            rows.append({"type": 1, "components": [{
                "type": 2,
                "style": 2,
                "label": "次の5件",
                "emoji": {"name": "➡️"},
                "custom_id": custom_id,
            }]})
    return rows


def format_info_search_results(query, results, offset=0):
    lines = [
        f"🛩️ **「{query}」の機体情報候補**",
        "詳細を見たい機体のボタンを押してください。",
        "",
    ]
    for item in results:
        aircraft_type = item.get("description") or item.get("typecode") or "機種不明"
        if item.get("description") and item.get("typecode"):
            aircraft_type = f"{item['description']} ({item['typecode']})"
        year = f"｜{item['year']}年" if item.get("year") else ""
        lines.append(f"**{item['registration']}**｜`{item['icao24']}`｜{aircraft_type}{year}")
    if offset:
        lines.append(f"\n{offset + 1}件目から表示")
    return "\n".join(lines)


def github_json(path, method="GET", data=None):
    raw = request(
        API + path,
        method=method,
        data=data,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )

    return json.loads(raw) if raw else None


def add_to_watchlist(icao24, registration, type_name):
    path = f"/repos/{REPO}/contents/watchlist.json"
    info = github_json(path)

    import base64

    content = base64.b64decode(info["content"]).decode()
    watchlist = json.loads(content)

    if icao24 in watchlist:
        return False

    watchlist[icao24] = {
        "label": registration,
        "type": type_name,
    }

    encoded = base64.b64encode(
        (json.dumps(watchlist, ensure_ascii=False, indent=4) + "\n").encode()
    ).decode()

    github_json(
        path,
        method="PUT",
        data={
            "message": f"watchlist: add {registration}",
            "content": encoded,
            "sha": info["sha"],
            "branch": "main",
        },
    )

    return True



AIRPORT_SHORT_NAMES = {
    "NRT": "Narita", "HND": "Haneda", "NGO": "Chubu", "KIX": "Kansai",
    "ITM": "Itami", "CTS": "New Chitose", "FUK": "Fukuoka", "OKA": "Naha",
}


def callsign_candidates(text):
    import re

    value = str(text).strip().upper().replace(" ", "").replace("-", "")
    candidates = []

    m = re.fullmatch(r"([A-Z0-9]{2})(\d{1,4}[A-Z]?)", value)
    if m and m.group(1) in IATA_TO_ICAO:
        candidates.append(IATA_TO_ICAO[m.group(1)] + m.group(2))

    candidates.append(value)
    return list(dict.fromkeys(candidates))


def lookup_live_callsign(query):
    """adsb.lolから検索し、(機体またはNone, API応答あり)を返す。"""
    api_available = False
    for callsign in callsign_candidates(query):
        url = (
            "https://api.adsb.lol/v2/callsign/"
            + urllib.parse.quote(callsign)
        )

        print(f"ADS-B lookup: {callsign}")

        try:
            raw = request(url)
            data = json.loads(raw)
        except urllib.error.HTTPError as e:
            print(f"ADS-B HTTP error: {e.code} ({callsign})")
            if e.code == 404:
                api_available = True
            continue
        except Exception as e:
            print(f"ADS-B lookup failed: {type(e).__name__}: {e}")
            continue

        aircraft = data.get("ac") or []
        api_available = True
        if aircraft:
            return aircraft[0], True

    return None, api_available



def lookup_flight_route(callsign):
    """ADSBDBから便名・航空会社・出発地・到着地を取得する。"""
    callsign = str(callsign or "").strip().upper()

    if not callsign:
        return None

    url = (
        "https://api.adsbdb.com/v0/callsign/"
        + urllib.parse.quote(callsign)
    )

    print(f"Route lookup: {callsign}")

    try:
        raw = request(url)
        data = json.loads(raw)
        return data.get("response", {}).get("flightroute")
    except urllib.error.HTTPError as e:
        print(f"Route HTTP error: {e.code} ({callsign})")
    except Exception as e:
        print(f"Route lookup failed: {type(e).__name__}: {e}")

    return None


def lookup_aircraft_details(icao24):
    """HexDBとADSBDBを併用し、/info相当の機体情報を補完する。"""
    hex_data = {}
    adsb_data = {}
    try:
        hex_data = json.loads(request(f"https://hexdb.io/api/v1/aircraft/{icao24}", timeout=8))
    except Exception as error:
        print(f"HexDB aircraft lookup failed: {type(error).__name__}: {error}")
    try:
        payload = json.loads(request(f"https://api.adsbdb.com/v0/aircraft/{icao24}", timeout=8))
        adsb_data = payload.get("response", {}).get("aircraft") or {}
    except Exception as error:
        print(f"ADSBDB aircraft lookup failed: {type(error).__name__}: {error}")
    year_text = str(hex_data.get("Year") or hex_data.get("YearOfManufacture") or hex_data.get("FirstRegistered") or "")
    year = year_text[:4] if year_text[:4].isdigit() else None
    return {
        "type": " ".join(filter(None, [hex_data.get("Manufacturer"), hex_data.get("Type") or hex_data.get("ICAOTypeCode")]))
                or " ".join(filter(None, [adsb_data.get("manufacturer"), adsb_data.get("type") or adsb_data.get("icao_type")]))
                or None,
        "operator": hex_data.get("RegisteredOwners") or hex_data.get("RegisteredOwnerOperatorName")
                    or hex_data.get("RegisteredOwner") or adsb_data.get("registered_owner"),
        "country": hex_data.get("RegisteredOwnerCountry") or hex_data.get("RegisteredOwnerNationality")
                   or adsb_data.get("registered_owner_country_name") or adsb_data.get("registered_owner_country_iso_name"),
        "year": year,
    }

def format_live_aircraft(ac, watchlist=None):
    callsign = str(ac.get("flight") or "").strip() or "不明"
    registration = ac.get("r") or "不明"
    icao24 = str(ac.get("hex") or "").lower() or "不明"
    aircraft_type = ac.get("desc") or ac.get("t") or "不明"
    details = lookup_aircraft_details(icao24) if icao24 != "不明" else {}
    if aircraft_type == "不明":
        aircraft_type = details.get("type") or "不明"

    route = lookup_flight_route(callsign) if callsign != "不明" else None

    lines = []

    if route:
        callsign_icao = route.get("callsign_icao") or callsign
        callsign_iata = route.get("callsign_iata")

        if callsign_iata:
            lines.append(f"✈️ **{callsign_iata} / {callsign_icao}**")
        else:
            lines.append(f"✈️ **{callsign_icao}**")

        airline = route.get("airline") or {}
        airline_name = airline.get("name")
        if airline_name:
            lines.append(f"航空会社: {airline_name}")

        origin = route.get("origin") or {}
        destination = route.get("destination") or {}

        if origin and destination:
            origin_iata = origin.get("iata_code") or "---"
            destination_iata = destination.get("iata_code") or "---"
            origin_name = (
                AIRPORT_SHORT_NAMES.get(origin_iata.upper())
                or origin.get("name")
                or origin.get("municipality")
                or "不明"
            )
            destination_name = (
                AIRPORT_SHORT_NAMES.get(destination_iata.upper())
                or destination.get("name")
                or destination.get("municipality")
                or "不明"
            )

            lines.append(
                f"区間: {origin_name} ({origin_iata})"
                f" → {destination_name} ({destination_iata})"
            )

        lines.append("")
    else:
        lines.append(f"✈️ **{callsign}** の現在情報")

    lines.extend([
        f"登録記号: `{registration}`",
        f"icao24: `{icao24}`",
        f"機種: {aircraft_type}",
    ])

    if details.get("year"):
        age = datetime.now(timezone.utc).year - int(details["year"])
        lines.append(f"製造年: {details['year']}（機齢 約{age}年）")
    lines.append(f"運航会社/所有者: {details.get('operator') or '不明'}")
    lines.append(f"登録国: {details.get('country') or '不明'}")
    lines.append(f"監視情報: {watchlist_status(watchlist or {}, icao24, registration)}")

    alt = ac.get("alt_baro")
    if alt == "ground":
        lines.append("状態: 地上")
    elif isinstance(alt, (int, float)):
        lines.append(f"高度: {round(alt):,} ft")

    speed = ac.get("gs")
    if isinstance(speed, (int, float)):
        lines.append(
            f"速度: {round(speed * 1.852):,} km/h "
            f"({round(speed):,} kt)"
        )

    track = ac.get("track")
    if isinstance(track, (int, float)):
        lines.append(f"進行方向: {round(track)}°")

    lat = ac.get("lat")
    lon = ac.get("lon")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        lines.append(f"位置: {lat:.4f}, {lon:.4f}")
        lines.append(
            "地図: "
            f"https://globe.adsbexchange.com/?icao={icao24}"
        )

    return "\n".join(lines)


def main():
    payload = json.loads(os.environ["LOOKUP_PAYLOAD"])

    op = payload.get("op")
    args = payload.get("args") or []
    channel_id = str(payload.get("channel_id") or "")

    if not channel_id:
        raise RuntimeError("channel_id is missing")

    if not args:
        raise RuntimeError("args is missing")

    if op == "add":
        registration = str(args[0]).strip().upper()
        supplied_type = str(args[1]).strip() if len(args) > 1 else None

        found = lookup_tar1090(registration)

        if not found:
            discord_send(
                channel_id,
                f"⚠️ `{registration}` のicao24が自動取得できませんでした。"
                f"`/add tail:{registration} icao24:<icao24>` の形で手動指定してください。",
            )
            return

        icao24, db_type, canonical_reg = found
        type_name = supplied_type or db_type or "不明"

        added = add_to_watchlist(
            icao24,
            canonical_reg,
            type_name,
        )

        if added:
            discord_send(
                channel_id,
                f"✅ `{canonical_reg}` ({icao24} / {type_name}) をwatchlistに追加しました。",
            )
        else:
            discord_send(
                channel_id,
                f"ℹ️ `{canonical_reg}` ({icao24}) は既に登録済みです。",
            )

        return

    if op == "flight":
        query = str(args[0]).strip().upper()

        # まずリアルタイムADS-Bを検索
        live, adsb_available = lookup_live_callsign(query)

        if live:
            discord_send(
                channel_id,
                format_live_aircraft(live, load_watchlist()),
            )
            return

        # 登録記号の場合はtar1090の機体DBも検索
        found = lookup_tar1090(query)

        if found:
            icao24, type_name, canonical_reg = found
            details = lookup_aircraft_details(icao24)
            status = watchlist_status(load_watchlist(), icao24, canonical_reg)
            year = details.get("year") or "不明"
            age = datetime.now(timezone.utc).year - int(year) if str(year).isdigit() else None
            discord_send(
                channel_id,
                f"🔎 `{canonical_reg}` の機体情報を確認しました。\n"
                f"icao24: `{icao24}`\n"
                f"機種: {type_name or details.get('type') or '不明'}\n"
                f"製造年: {year}{f'（機齢 約{age}年）' if age is not None else ''}\n"
                f"運航会社/所有者: {details.get('operator') or '不明'}\n"
                f"登録国: {details.get('country') or '不明'}\n"
                f"監視情報: {status}\n"
                + ("現在位置はADS-Bで確認できませんでした。" if adsb_available else
                   "⚠️ 現在位置サービスは現在一時的に利用できません。"),
            )
            return

        if not adsb_available:
            discord_send(
                channel_id,
                "⚠️ 現在一時的に利用できません。ADS-Bデータサービスで障害または混雑が"
                "発生しています。少し待ってから再度お試しください。",
            )
        else:
            discord_send(channel_id, f"❓ `{query}` の現在のADS-B情報を取得できませんでした。")
        return

    if op == "info_search":
        query = str(args[0]).strip().upper()
        try:
            offset = max(0, int(args[1])) if len(args) > 1 else 0
        except (TypeError, ValueError):
            offset = 0
        page = enrich_years_from_local_database(search_tar1090(query, limit=6, offset=offset))
        results = page[:5]
        next_offset = offset + 5 if len(page) > 5 else None
        if not results:
            discord_send(
                channel_id,
                f"❓ `{query}` に一致する機体情報を見つけられませんでした。\n"
                "登録記号は3文字以上で入力してください。",
            )
            return
        discord_send(
            channel_id,
            format_info_search_results(query, results, offset),
            components=info_search_result_components(results, query, next_offset),
        )
        return

    if op == "search":
        query = str(args[0]).strip().upper()
        airline = str(args[1]).strip().upper() if len(args) > 1 else ""
        try:
            offset = max(0, int(args[2])) if len(args) > 2 else 0
        except (TypeError, ValueError):
            offset = 0
        candidates = []

        # 機種コードなら同型の飛行中機をまとめて取得し、最優先にする。
        candidates.extend(lookup_live_type(query, airline))
        if not candidates and not looks_like_type_code(query):
            live, _ = lookup_live_callsign(query)
            if live and live.get("hex") and live.get("r") and airline_matches(live, airline):
                candidates.append({
                    "icao24": str(live["hex"]).lower(),
                    "registration": str(live["r"]).upper(),
                    "typecode": str(live.get("t") or ""),
                    "description": str(live.get("desc") or ""),
                    "live": True,
                    "callsign": str(live.get("flight") or "").strip(),
                })

        # 静的DBには航空会社がないため、航空会社未指定時だけ補完する。
        if not airline:
            candidates.extend(search_tar1090(query, limit=offset + 6))

        unique = []
        seen = set()
        for item in candidates:
            key = item.get("icao24") or normalize_reg(item.get("registration") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)
        page = unique[offset:offset + 6]
        results = page[:5]
        next_offset = offset + 5 if len(page) > 5 else None

        if not results:
            discord_send(
                channel_id,
                f"❓ `{query}` に一致する機体を見つけられませんでした。\n"
                + (f"航空会社 `{airline}` を指定した検索は、現在飛行中の機体が対象です。"
                   if airline else "登録記号、ICAO24、現在飛行中の便名、機種コードで検索できます。"),
            )
            return

        discord_send(
            channel_id,
            format_search_results(query, results, airline, offset),
            components=search_result_components(results, query, airline, next_offset),
        )
        return

    raise RuntimeError(f"unknown operation: {op}")


if __name__ == "__main__":
    try:
        main()
    finally:
        publish_action_usage()
