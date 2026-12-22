import json
import fcntl
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from system_metrics import tracked_get, tracked_request, record_event

from equipment_alerts import IATA_TO_ICAO, canonical_callsign, normalize_equipment, rule_expired
from route_corrections import correct_route
from route_validation import (
    haversine_km,
    heading_difference as _heading_difference,
    initial_bearing as _initial_bearing,
    route_matches_position,
)
from watchlist_sync import (
    build_sync_status,
    read_json_locked,
    replace_local_watchlist,
    save_sync_status,
    watchlist_digest,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# ============ .env 読み込み(依存ライブラリなし) ============

def load_env_file(path):
    """KEY=VALUE 形式の .env を読み込み、未設定の環境変数だけ埋める。"""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# self-hosted GitHub Actionsのチェックアウトから実行するときも、Mac本体に保存した
# Webhook設定を利用する。AIRCRAFT_ENV_FILEを指定すれば別の場所にも移行できる。
PRIMARY_ENV_PATH = os.path.expanduser(
    os.environ.get("AIRCRAFT_ENV_FILE", "~/aircraft-alert/.env")
)
load_env_file(PRIMARY_ENV_PATH)
if os.path.abspath(PRIMARY_ENV_PATH) != os.path.join(BASE_DIR, ".env"):
    load_env_file(os.path.join(BASE_DIR, ".env"))

# ============ CONFIG ============

# 秘密情報は .env(または環境変数)から読む。コードには書かない。
CLIENT_ID = os.environ.get("OPENSKY_CLIENT_ID")
CLIENT_SECRET = os.environ.get("OPENSKY_CLIENT_SECRET")
JAPAN_WEBHOOK_URL = os.environ.get("AIRCRAFT_WEBHOOK_URL")

# 日本全体を1回だけ取得し、最も近い地方の監視範囲へ振り分ける。
JAPAN_BBOX = {
    "lamin": 23.5,
    "lomin": 122.0,
    "lamax": 46.0,
    "lomax": 146.0,
}

REGIONS = {
    "hokkaido": {
        "name": "北海道", "env": "AIRCRAFT_WEBHOOK_HOKKAIDO",
        "bbox": (41.2, 139.0, 45.8, 146.0),
    },
    "tohoku": {
        "name": "東北", "env": "AIRCRAFT_WEBHOOK_TOHOKU",
        "bbox": (36.7, 138.5, 41.6, 142.5),
    },
    "kanto": {
        "name": "関東", "env": "AIRCRAFT_WEBHOOK_KANTO",
        "bbox": (34.7, 138.0, 37.3, 141.8),
    },
    "chubu": {
        "name": "中部", "env": "AIRCRAFT_WEBHOOK_CHUBU",
        "bbox": (34.0, 135.3, 38.7, 140.0),
    },
    "kinki": {
        "name": "近畿", "env": "AIRCRAFT_WEBHOOK_KINKI",
        "bbox": (33.2, 134.0, 36.0, 137.0),
    },
    "chugoku_shikoku": {
        "name": "中国・四国", "env": "AIRCRAFT_WEBHOOK_CHUGOKU_SHIKOKU",
        "bbox": (32.5, 130.5, 35.8, 135.2),
    },
    "kyushu": {
        "name": "九州", "env": "AIRCRAFT_WEBHOOK_KYUSHU",
        "bbox": (29.0, 128.0, 34.5, 132.2),
    },
    "okinawa": {
        "name": "沖縄", "env": "AIRCRAFT_WEBHOOK_OKINAWA",
        "bbox": (23.5, 122.0, 29.0, 131.5),
    },
}

for region in REGIONS.values():
    region["webhook"] = os.environ.get(region["env"]) if region["env"] else None

# 既存関数を直接利用するコード向けの既定表示。
AIRPORT_NAME = "関東"

WATCHLIST_PATH = os.path.join(BASE_DIR, "watchlist.json")
# すべての地方で同じGitHub上のwatchlistを正とする。ネットワーク障害時だけ
# ローカルの最後のコピーへ安全にフォールバックする。
SHARED_WATCHLIST_URL = os.environ.get(
    "SHARED_WATCHLIST_URL",
    "https://raw.githubusercontent.com/japaneseeeeeee/dont-have-name-now-by-me/main/watchlist.json",
)


def _watchlist_backup_dir():
    return os.path.join(os.path.dirname(WATCHLIST_PATH), "watchlist_backups")


def _watchlist_sync_status_path():
    return os.path.join(os.path.dirname(WATCHLIST_PATH), "watchlist_sync_status.json")

# 通知済みの機体を記録しておくファイル(同じ機体を何度も通知しないため)
STATE_PATH = os.path.join(BASE_DIR, "notified.json")
PERSONAL_SPECIALS_PATH = os.path.join(BASE_DIR, "personal_specials.json")
PERSONAL_SPECIAL_STATE_PATH = os.path.join(BASE_DIR, "personal_special_notified.json")
PERSONAL_SPECIAL_EVENTS_PATH = os.path.join(BASE_DIR, "personal_special_events.json")
PERSONAL_DETECTION_HISTORY_PATH = os.path.join(BASE_DIR, "personal_detection_history.json")
SYSTEM_ALERT_EVENTS_PATH = os.path.join(BASE_DIR, "system_alert_events.json")
SYSTEM_ALERT_STATE_PATH = os.path.join(BASE_DIR, "system_alert_state.json")
WATCHLIST_FETCH_HEALTH_PATH = os.path.join(BASE_DIR, "watchlist_fetch_health.json")
RECOVERY_PENDING_PATH = os.path.join(BASE_DIR, "recovery_pending.json")
FLIGHT_CONTEXT_STATE_PATH = os.path.join(BASE_DIR, "flight_context_state.json")
DESTINATION_ALERTS_PATH = os.path.join(BASE_DIR, "destination_alerts.json")
EQUIPMENT_ALERTS_PATH = os.path.join(BASE_DIR, "equipment_alerts.json")
PHOTO_CACHE_PATH = os.path.join(BASE_DIR, "photo_cache.json")
SYSTEM_ALERT_COOLDOWN = 6 * 60 * 60
WATCHLIST_FETCH_FAILURE_THRESHOLD = 3
PERSONAL_HISTORY_RETENTION_SECONDS = 30 * 24 * 60 * 60
PERSONAL_HISTORY_LIMIT_PER_USER = 100
# launchd本体とself-hosted Actionsのcheckout先が異なっても同じロックを使う。
MONITOR_LOCK_PATH = os.environ.get(
    "AIRCRAFT_MONITOR_LOCK", "/tmp/aircraft-alert-monitor.lock"
)

PERSONAL_AIRLINE_ALIASES = IATA_TO_ICAO
AIRPORT_WATCH_POINTS = {
    "HND": (35.5494, 139.7798, "羽田空港"),
    "NRT": (35.7720, 140.3929, "成田空港"),
    "CTS": (42.7752, 141.6923, "新千歳空港"),
    "ITM": (34.7855, 135.4382, "伊丹空港"),
    "KIX": (34.4347, 135.2440, "関西空港"),
    "NGO": (34.8584, 136.8054, "中部空港"),
    "FUK": (33.5859, 130.4507, "福岡空港"),
    "OKA": (26.1958, 127.6459, "那覇空港"),
}

# リトライ設定
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 5
REQUEST_TIMEOUT = 15  # 秒

# 写真取得は通知を遅らせないよう短めにし、失敗時は保存済み写真へ戻す。
PHOTO_TIMEOUT = 3
PHOTO_MAX_ATTEMPTS = 2
PHOTO_CACHE_SECONDS = 7 * 24 * 60 * 60
PLANESPOTTERS_USER_AGENT = os.environ.get(
    "PLANESPOTTERS_USER_AGENT",
    "aircraft-alert/1.1 (+https://github.com/japaneseeeeeee/dont-have-name-now-by-me)",
)
ROUTE_TIMEOUT = 5
CALLSIGN_TIMEOUT = 5
CALLSIGN_CACHE_SECONDS = 10 * 60
CALLSIGN_NEGATIVE_CACHE_SECONDS = 90
ROUTE_CACHE_SECONDS = 30 * 60
DEPARTURE_AIRPORT_RADIUS_KM = 20
DEPARTURE_MAX_ALTITUDE_M = 2000
DEPARTURE_MIN_VERTICAL_RATE_MPS = 1
DEPARTURE_MAX_HEADING_DIFFERENCE = 70
FLIGHT_CONTEXT_MAX_GAP_SECONDS = 45 * 60
FLIGHT_CONTEXT_RETENTION_SECONDS = 6 * 60 * 60
FLIGHT_CONTEXT_STABLE_OBSERVATIONS = 3
FLIGHT_CONTEXT_MAX_GROUND_SPEED_KMH = 1500
FLIGHT_CONTEXT_MAX_VERTICAL_SPEED_MPS = 100
FLIGHT_DATA_STALE_SECONDS = 180

UNKNOWN_TYPE = "不明"

# 前回の通知からこの時間(秒)たって、まだ範囲内にいたら、もう一度通知する。
# 範囲外に出ていた機体も、この時間を過ぎていれば、戻ってきたときに通知する。
RENOTIFY_SECONDS = 20 * 60

# 地上(駐機中など)の機体を再通知するか。Falseなら最初の1回だけ通知し、
# 何時間も駐機している機体から20分おきに通知が来るのを防ぐ。
RENOTIFY_ON_GROUND = False

COLOR_AIRBORNE = 0x3498DB  # 青
COLOR_GROUND = 0x2ECC71    # 緑
COLOR_WATCH = 0xF39C12     # オレンジ
COLOR_SPECIAL = 0xE74C3C   # 赤
PRIORITIES = {"NORMAL", "WATCH", "SPECIAL"}
AIRPORT_SHORT_NAMES = {
    "NRT": "Narita", "HND": "Haneda", "NGO": "Chubu", "KIX": "Kansai",
    "ITM": "Itami", "CTS": "New Chitose", "FUK": "Fukuoka", "OKA": "Naha",
    "ICN": "Incheon", "SLC": "Salt Lake City",
}

# ============ ここまで CONFIG ============


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("aircraft-alert")

# OpenSky側でコールサインが空だった通知だけ、無料の補助ADS-B APIを照会する。
# 同じ機体・便を地方通知、全国通知、個人通知で何度も問い合わせないようキャッシュする。
_callsign_cache = {}
_route_cache = {}
_flight_observations = {}
_photo_cache = None


def normalize_priority(value):
    """不正値や旧形式を安全に NORMAL として扱う。"""
    priority = str(value or "NORMAL").upper()
    return priority if priority in PRIORITIES else "NORMAL"


def effective_priority(entry, now=None):
    """期限付きSPECIALを考慮した現在の優先度を返す。"""
    priority = normalize_priority(entry.get("priority"))
    if priority != "SPECIAL" or not entry.get("special_until"):
        return priority
    try:
        expires_at = float(entry["special_until"])
    except (TypeError, ValueError):
        return priority
    if (time.time() if now is None else now) < expires_at:
        return "SPECIAL"
    return normalize_priority(entry.get("priority_after_special"))


def classify_region(lat, lon):
    """緯度経度を地方キーへ振り分ける。範囲が重なる場合は中心に最も近い地方を選ぶ。"""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    candidates = []
    for key, region in REGIONS.items():
        lamin, lomin, lamax, lomax = region["bbox"]
        if not (lamin <= lat <= lamax and lomin <= lon <= lomax):
            continue
        lat_span = lamax - lamin
        lon_span = lomax - lomin
        lat_center = (lamin + lamax) / 2
        lon_center = (lomin + lomax) / 2
        distance = ((lat - lat_center) / lat_span) ** 2 + ((lon - lon_center) / lon_span) ** 2
        candidates.append((distance, key))
    return min(candidates)[1] if candidates else None


def is_inside_bbox(aircraft, bbox):
    """OpenSky state vectorに位置があり、指定範囲内ならTrue。"""
    lat, lon = aircraft[6], aircraft[5]
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    lamin, lomin, lamax, lomax = bbox
    return lamin <= lat <= lamax and lomin <= lon <= lomax


def redact_webhook_credentials(value):
    return re.sub(r"(/api(?:/v\d+)?/webhooks/\d+/)[A-Za-z0-9._-]+", r"\1[redacted]", str(value), flags=re.I)


def request_with_retry(method, url, **kwargs):
    """requestsのリクエストをリトライ付きで実行する。"""
    kwargs.setdefault("timeout", REQUEST_TIMEOUT)
    last_exc = None

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return tracked_request(method, url, **kwargs)
        except requests.exceptions.RequestException as exc:
            last_exc = exc
            if attempt < MAX_RETRIES:
                wait = RETRY_BACKOFF_SECONDS * attempt
                logger.warning(
                    "リクエスト失敗(%s, %d/%d回目): %s -> %d秒後にリトライ",
                    redact_webhook_credentials(url), attempt, MAX_RETRIES, redact_webhook_credentials(exc), wait,
                )
                time.sleep(wait)
            else:
                logger.error(
                    "リクエスト失敗(%s, %d/%d回目、リトライ上限到達): %s",
                    redact_webhook_credentials(url), attempt, MAX_RETRIES, redact_webhook_credentials(exc),
                )

    raise last_exc


def load_watchlist():
    """GitHubの共通watchlistを読み込む(障害時のみローカルへフォールバック)。"""
    fetched_shared = False
    fetch_error = ""
    try:
        response = tracked_get(SHARED_WATCHLIST_URL, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        raw = response.json()
        if not isinstance(raw, dict):
            raise ValueError("watchlist must be an object")
        fetched_shared = True
    except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
        fetch_error = str(exc)
        logger.warning("共通watchlistを取得できないためローカルコピーを使用: %s", exc)
        status = getattr(getattr(exc, "response", None), "status_code", None)
        raw = read_json_locked(WATCHLIST_PATH, {})
        failure_state, should_alert = record_watchlist_fetch_failure(
            exc,
            status_code=status,
            local_watchlist=raw,
        )
        if should_alert:
            queue_system_alert(
                "GitHub watchlist",
                f"GitHub版を{WATCHLIST_FETCH_FAILURE_THRESHOLD}回連続で取得できません",
                format_watchlist_failure_detail(failure_state),
                status,
            )

    if fetched_shared:
        repaired = cache_shared_watchlist(raw)
        recovery_state = record_watchlist_fetch_success(raw, repaired=repaired)
        if recovery_state:
            recovered_at = float(recovery_state["recovered_at"])
            jst = timezone(timedelta(hours=9))
            queue_system_alert(
                "GitHub watchlist",
                f"GitHub版への接続が復旧しました（{datetime.fromtimestamp(recovered_at, jst):%m/%d %H:%M}）",
                format_watchlist_recovery_detail(recovery_state),
                severity="recovery",
                now=recovered_at,
            )
    else:
        save_sync_status(_watchlist_sync_status_path(), build_sync_status(
            None,
            raw,
            source="local_fallback",
            error=fetch_error,
        ))

    watchlist = {}
    for icao24, value in raw.items():
        if isinstance(value, dict):
            label = value.get("label", icao24)
            aircraft_type = value.get("type") or UNKNOWN_TYPE
            priority = effective_priority(value)
        else:
            label = value
            aircraft_type = UNKNOWN_TYPE
            priority = "NORMAL"
        watchlist[icao24] = {"label": label, "type": aircraft_type, "priority": priority}

    return watchlist


def cache_shared_watchlist(data):
    """GitHub版を障害時用ローカルコピーへ、変更がある時だけ安全に反映する。"""
    outcome = replace_local_watchlist(WATCHLIST_PATH, data, _watchlist_backup_dir())
    local = read_json_locked(WATCHLIST_PATH, {})
    save_sync_status(_watchlist_sync_status_path(), build_sync_status(
        data,
        local,
        source="github",
        repaired=outcome["changed"],
    ))
    if outcome["changed"]:
        logger.info(
            "ローカルwatchlistをGitHub版へ同期: %d機 / backup=%s",
            len(data), outcome["backup"] or "なし",
        )
    return outcome["changed"]


def load_notified():
    """通知済みの機体を {icao24: 最後に通知した時刻(epoch秒)} で返す。旧形式(リスト)も読める。"""
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    now = time.time()
    if isinstance(raw, list):
        return {str(k): now for k in raw}
    if isinstance(raw, dict):
        return {str(k): float(v) for k, v in raw.items()}
    return {}


def save_notified(notified):
    save_shared_json(STATE_PATH, notified)


def valid_position(aircraft, now, *, require_timestamp=False):
    """位置受信時刻と座標が通知に使えることを確認する。"""
    if not isinstance(aircraft, (list, tuple)) or len(aircraft) < 12:
        return False
    if not re.fullmatch(r"[0-9a-fA-F]{6}", str(aircraft[0] or "").strip()):
        return False
    lon, lat = aircraft[5], aircraft[6]
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (lat, lon)):
        return False
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    position_time = aircraft[3]
    if position_time is None:
        return not require_timestamp
    return isinstance(position_time, (int, float)) and -30 <= now - position_time <= FLIGHT_DATA_STALE_SECONDS


def fresh_position_states(states, now):
    """OpenSky応答内の有効な最新位置だけを、機体ごとに一つ選ぶ。"""
    freshest = {}
    for aircraft in states:
        if not valid_position(aircraft, now, require_timestamp=True):
            continue
        icao24 = str(aircraft[0]).lower()
        previous = freshest.get(icao24)
        if previous is None or aircraft[3] > previous[3]:
            freshest[icao24] = aircraft
    return list(freshest.values())


def find_new_detections(states, watchlist, notified, now):
    """範囲内の機体から、今回通知すべきものを選ぶ。

    - 初めて見た機体: 通知する
    - 前回の通知から RENOTIFY_SECONDS 以上たっていて、まだ範囲内にいる機体: 再通知する
      (地上の機体は RENOTIFY_ON_GROUND が True のときだけ)
    - 範囲外にいて、前回の通知から RENOTIFY_SECONDS 以上たった機体は記録から外す
      (次に現れたときは、初めてとして通知する)

    戻り値: ([(icao24, state, 再通知か)], 更新後のnotified, 今回範囲内にいたicao24の集合)
    """
    notified = dict(notified)
    present = set()
    to_notify = []

    for aircraft in states:
        if not valid_position(aircraft, now):
            continue
        icao24 = (aircraft[0] or "").strip().lower()
        if icao24 not in watchlist:
            continue
        present.add(icao24)

        last = notified.get(icao24)
        on_ground = bool(aircraft[8])
        if last is None:
            to_notify.append((icao24, aircraft, False))
            notified[icao24] = now
        elif now - last >= RENOTIFY_SECONDS and (RENOTIFY_ON_GROUND or not on_ground):
            to_notify.append((icao24, aircraft, True))
            notified[icao24] = now

    notified = {
        k: t for k, t in notified.items()
        if k in present or now - t < RENOTIFY_SECONDS
    }
    return to_notify, notified, present


def find_new_region_detections(states, watchlist, notified, now, region_by_icao=None):
    """登録機を地方へ振り分け、地方ごとに重複通知を管理する。"""
    notified = dict(notified)
    present = set()
    to_notify = []

    for aircraft in states:
        if not valid_position(aircraft, now):
            continue
        icao24 = (aircraft[0] or "").strip().lower()
        if icao24 not in watchlist:
            continue
        region_key = (
            region_by_icao.get(icao24)
            if region_by_icao is not None
            else classify_region(aircraft[6], aircraft[5])
        )
        if region_key is None:
            continue
        state_key = f"{region_key}:{icao24}"
        present.add(state_key)

        # 旧形式の通知時刻も初回だけ引き継ぎ、切替直後の重複通知を防ぐ。
        last = notified.get(state_key, notified.get(icao24))
        on_ground = bool(aircraft[8])
        if last is None:
            to_notify.append((region_key, icao24, aircraft, False))
            notified[state_key] = now
        elif now - last >= RENOTIFY_SECONDS and (RENOTIFY_ON_GROUND or not on_ground):
            to_notify.append((region_key, icao24, aircraft, True))
            notified[state_key] = now
        elif state_key not in notified:
            notified[state_key] = last

    region_prefixes = tuple(f"{key}:" for key in REGIONS)
    notified = {
        key: timestamp for key, timestamp in notified.items()
        if not key.startswith(region_prefixes)
        or key in present
        or now - timestamp < RENOTIFY_SECONDS
    }
    return to_notify, notified, present


def find_new_area_detections(states, watchlist, notified, now, scope):
    """日本周辺など、地方とは別の監視範囲の重複通知を管理する。"""
    notified = dict(notified)
    present = set()
    to_notify = []
    prefix = f"{scope}:"
    for aircraft in states:
        if not valid_position(aircraft, now):
            continue
        icao24 = (aircraft[0] or "").strip().lower()
        if icao24 not in watchlist:
            continue
        state_key = f"{prefix}{icao24}"
        present.add(state_key)
        last = notified.get(state_key, notified.get(icao24))
        on_ground = bool(aircraft[8])
        if last is None:
            to_notify.append((icao24, aircraft, False))
            notified[state_key] = now
        elif now - last >= RENOTIFY_SECONDS and (RENOTIFY_ON_GROUND or not on_ground):
            to_notify.append((icao24, aircraft, True))
            notified[state_key] = now
        elif state_key not in notified:
            notified[state_key] = last
    notified = {
        key: timestamp for key, timestamp in notified.items()
        if not key.startswith(prefix) or key in present or now - timestamp < RENOTIFY_SECONDS
    }
    return to_notify, notified, present


def should_send_japan_alert(aircraft, entry):
    """全国通知を明示的に有効化した登録機だけを日本周辺へ通知する。"""
    return isinstance(entry, dict) and entry.get("nationwide_alert") is True


def should_send_japan_outer_alert(aircraft, watchlist):
    """登録機が地方外かつ日本全体の取得範囲内なら、日本周辺通知の対象にする。"""
    icao24 = (aircraft[0] or "").strip().lower()
    if icao24 not in watchlist:
        return False
    return classify_region(aircraft[6], aircraft[5]) is None


def load_shared_json(path, default):
    """Botと共有するJSONをロック付きで読み込む。"""
    lock_path = path + ".lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_SH)
        try:
            if not os.path.exists(path):
                return default.copy() if isinstance(default, dict) else list(default)
            with open(path, "r", encoding="utf-8") as data_file:
                return json.load(data_file)
        except (OSError, ValueError):
            return default.copy() if isinstance(default, dict) else list(default)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def save_shared_json(path, data):
    """Botと共有するJSONをロック付きで安全に置き換える。"""
    lock_path = path + ".lock"
    tmp_path = path + ".tmp"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            with open(tmp_path, "w", encoding="utf-8") as data_file:
                json.dump(data, data_file, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def _github_failure_kind(error, status_code=None):
    """GitHub取得失敗を管理者向けの短い原因説明へ分類する。"""
    text = str(error or "").lower()
    if status_code == 429:
        return "GitHub APIの利用回数制限（HTTP 429）"
    if status_code == 403:
        return "GitHub側のアクセス拒否または利用回数制限（HTTP 403）"
    if isinstance(status_code, int) and status_code >= 500:
        return f"GitHub側の一時障害（HTTP {status_code}）"
    if "timed out" in text or "timeout" in text:
        return "GitHubが制限時間内に応答しなかった通信タイムアウト"
    if "name resolution" in text or "resolve" in text or "dns" in text:
        return "DNS名前解決の失敗"
    if "connection" in text or "network" in text:
        return "GitHubまでのネットワーク接続失敗"
    if "json" in text or "watchlist must be an object" in text:
        return "GitHubから受信したwatchlistデータの形式異常"
    return "GitHub版watchlistの取得または検証失敗"


def record_watchlist_fetch_failure(error, status_code=None, local_watchlist=None, now=None):
    """連続失敗を記録し、しきい値到達時だけ通知対象にする。"""
    current = float(time.time() if now is None else now)
    previous = load_shared_json(WATCHLIST_FETCH_HEALTH_PATH, {})
    previous = previous if isinstance(previous, dict) else {}
    count = int(previous.get("consecutive_failures") or 0) + 1
    first_failure_at = float(previous.get("first_failure_at") or current)
    already_alerted = bool(previous.get("alerted"))
    should_alert = count >= WATCHLIST_FETCH_FAILURE_THRESHOLD and not already_alerted
    local = local_watchlist if isinstance(local_watchlist, dict) else {}
    state = {
        "status": "unavailable",
        "consecutive_failures": count,
        "first_failure_at": first_failure_at,
        "last_failure_at": current,
        "last_error": str(error)[:500],
        "status_code": status_code,
        "failure_kind": _github_failure_kind(error, status_code),
        "local_count": len(local),
        "local_hash": watchlist_digest(local) if local else "",
        "alerted": already_alerted or should_alert,
    }
    save_shared_json(WATCHLIST_FETCH_HEALTH_PATH, state)
    return state, should_alert


def record_watchlist_fetch_success(remote_watchlist, repaired=False, now=None):
    """成功時に連続失敗を解除し、通知済み障害なら復旧情報を返す。"""
    current = float(time.time() if now is None else now)
    previous = load_shared_json(WATCHLIST_FETCH_HEALTH_PATH, {})
    previous = previous if isinstance(previous, dict) else {}
    recovery = None
    if previous.get("alerted"):
        recovery = dict(previous)
        recovery.update({
            "recovered_at": current,
            "duration_seconds": max(0, current - float(previous.get("first_failure_at") or current)),
            "remote_count": len(remote_watchlist) if isinstance(remote_watchlist, dict) else 0,
            "remote_hash": watchlist_digest(remote_watchlist) if isinstance(remote_watchlist, dict) else "",
            "repaired": bool(repaired),
        })
    healthy = {
        "status": "healthy",
        "consecutive_failures": 0,
        "last_success_at": current,
        "remote_count": len(remote_watchlist) if isinstance(remote_watchlist, dict) else 0,
        "remote_hash": watchlist_digest(remote_watchlist) if isinstance(remote_watchlist, dict) else "",
        "alerted": False,
    }
    save_shared_json(WATCHLIST_FETCH_HEALTH_PATH, healthy)
    return recovery


def _jst_timestamp(value):
    jst = timezone(timedelta(hours=9))
    return datetime.fromtimestamp(float(value), jst).strftime("%Y-%m-%d %H:%M:%S JST")


def format_watchlist_failure_detail(state):
    """Discordの詳細欄へ収まる、影響と継続動作を含む障害説明。"""
    status = state.get("status_code")
    status_line = f"\nHTTP状態: {status}" if status is not None else ""
    digest = str(state.get("local_hash") or "")[:12] or "未計算"
    return (
        f"原因判定: {state.get('failure_kind') or '不明'}{status_line}\n"
        f"連続失敗: {state.get('consecutive_failures', 0)}回\n"
        f"最初の失敗: {_jst_timestamp(state.get('first_failure_at'))}\n"
        f"直近の失敗: {_jst_timestamp(state.get('last_failure_at'))}\n"
        f"実際のエラー: {str(state.get('last_error') or '不明')[:220]}\n"
        f"現在使用中: Mac内の最終正常コピー {state.get('local_count', 0)}機（照合値 {digest}）\n"
        "影響: 既存登録機の検知は継続します。GitHubで追加・削除した機体だけ、復旧まで反映が遅れます。\n"
        "安全動作: Mac内データは上書きせず、自動的に約87秒ごとに再試行します。"
    )


def format_watchlist_recovery_detail(state):
    """障害継続時間と同期結果を含む復旧説明。"""
    digest = str(state.get("remote_hash") or "")[:12] or "未計算"
    repair = "GitHub版でMac内コピーを更新しました" if state.get("repaired") else "Mac内コピーはGitHub版と一致していました"
    return (
        f"復旧時刻: {_jst_timestamp(state.get('recovered_at'))}\n"
        f"障害継続: {format_elapsed(state.get('duration_seconds') or 0)}\n"
        f"失敗回数: {state.get('consecutive_failures', 0)}回\n"
        f"同期結果: {state.get('remote_count', 0)}機（照合値 {digest}）\n"
        f"処理: {repair}\n"
        "現在: GitHub版を正として通常監視へ戻り、追加・削除も再び自動反映されます。"
    )


def append_personal_detection_history(events, now=None):
    """個人通知の検知履歴を30日・利用者ごと最大100件だけ保存する。"""
    if not events:
        return
    current_time = float(now if now is not None else time.time())
    cutoff = current_time - PERSONAL_HISTORY_RETENTION_SECONDS
    path = PERSONAL_DETECTION_HISTORY_PATH
    lock_path = path + ".lock"
    tmp_path = path + ".tmp"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            history = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as data_file:
                        loaded = json.load(data_file)
                    if isinstance(loaded, dict):
                        history = loaded
                except (OSError, ValueError):
                    history = {}

            for event in events:
                user_id = str(event.get("user_id") or "")
                if not user_id:
                    continue
                route = event.get("route") if isinstance(event.get("route"), dict) else {}
                origin = route.get("origin") if isinstance(route.get("origin"), dict) else {}
                destination = route.get("destination") if isinstance(route.get("destination"), dict) else {}
                record = {
                    "detected_at": float(event.get("detected_at") or current_time),
                    "icao24": str(event.get("icao24") or "").lower(),
                    "label": str(event.get("label") or event.get("icao24") or "不明"),
                    "type": str(event.get("type") or "不明"),
                    "region": str(event.get("region") or "不明"),
                    "priority": str(event.get("priority") or "NORMAL").upper(),
                    "callsign": str(event.get("callsign") or "").strip().upper(),
                    "alert_kind": str(event.get("alert_kind") or ("airport" if event.get("airport") else "aircraft")),
                    "repeat": bool(event.get("repeat")),
                    "flight": str(route.get("flight_iata") or "").strip().upper(),
                    "origin": str(origin.get("iata_code") or origin.get("icao_code") or "").upper(),
                    "destination": str(destination.get("iata_code") or destination.get("icao_code") or "").upper(),
                    "route_confidence": str(route.get("_confidence") or ""),
                }
                entries = history.get(user_id)
                if not isinstance(entries, list):
                    entries = []
                entries = [
                    item for item in entries
                    if isinstance(item, dict) and float(item.get("detected_at") or 0) >= cutoff
                ]
                # 監視処理が直後に再実行されても同一検知を二重記録しない。
                duplicate = next((
                    item for item in reversed(entries[-5:])
                    if item.get("icao24") == record["icao24"]
                    and item.get("region") == record["region"]
                    and abs(float(item.get("detected_at") or 0) - record["detected_at"]) < 60
                ), None)
                if duplicate is None:
                    entries.append(record)
                history[user_id] = entries[-PERSONAL_HISTORY_LIMIT_PER_USER:]

            # 30日より古い履歴しかない利用者の空キーも整理する。
            cleaned = {}
            for user_id, entries in history.items():
                if not isinstance(entries, list):
                    continue
                recent = [
                    item for item in entries
                    if isinstance(item, dict) and float(item.get("detected_at") or 0) >= cutoff
                ][-PERSONAL_HISTORY_LIMIT_PER_USER:]
                if recent:
                    cleaned[str(user_id)] = recent
            with open(tmp_path, "w", encoding="utf-8") as data_file:
                json.dump(cleaned, data_file, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def append_personal_special_events(events):
    """検出イベントをBotのDM送信キューへ追加する。

    同じ検出キーが既にキューにある場合は追加しない。監視処理の異常終了後に
    再実行されても、未送信の同一イベントが積み重なるのを防ぐ。
    """
    if not events:
        return
    path = PERSONAL_SPECIAL_EVENTS_PATH
    lock_path = path + ".lock"
    tmp_path = path + ".tmp"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            queued = []
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as data_file:
                        queued = json.load(data_file)
                except (OSError, ValueError):
                    queued = []
            queued = queued if isinstance(queued, list) else []
            queued_keys = {
                item.get("event_key") for item in queued if isinstance(item, dict)
            }
            events = [
                item for item in events
                if not item.get("event_key") or item.get("event_key") not in queued_keys
            ]
            with open(tmp_path, "w", encoding="utf-8") as data_file:
                json.dump(queued + events, data_file, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


def queue_system_alert(service, summary, detail="", status_code=None, now=None, severity="error"):
    """管理者DM用の障害イベントを、同じ内容は6時間に1回だけキューへ積む。"""
    now = time.time() if now is None else float(now)
    status = str(status_code) if status_code is not None else "error"
    alert_key = f"{service}:{status}:{summary}"
    state = load_shared_json(SYSTEM_ALERT_STATE_PATH, {})
    if alert_key in state and now - float(state[alert_key]) < SYSTEM_ALERT_COOLDOWN:
        return False
    event = {
        "event_key": alert_key, "service": str(service), "summary": str(summary),
        "detail": redact_webhook_credentials(detail)[:800], "status_code": status_code, "detected_at": now,
        "severity": str(severity or "error"),
    }
    path = SYSTEM_ALERT_EVENTS_PATH
    lock_path, tmp_path = path + ".lock", path + ".tmp"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            queued = []
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as data_file:
                        queued = json.load(data_file)
                except (OSError, ValueError):
                    queued = []
            queued = queued if isinstance(queued, list) else []
            if not any(item.get("event_key") == alert_key for item in queued if isinstance(item, dict)):
                queued.append(event)
            with open(tmp_path, "w", encoding="utf-8") as data_file:
                json.dump(queued, data_file, ensure_ascii=False, indent=2)
            os.replace(tmp_path, path)
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
    state[alert_key] = now
    save_shared_json(SYSTEM_ALERT_STATE_PATH, state)
    return True


def format_elapsed(seconds):
    """停止時間を読みやすい日本語へ変換する。"""
    total = max(0, int(round(float(seconds))))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}時間")
    if minutes:
        parts.append(f"{minutes}分")
    if seconds or not parts:
        parts.append(f"{seconds}秒")
    return "".join(parts)


def complete_recovery_notice(now=None):
    """復旧後の監視成功を確認してから、管理者DMキューへ積む。"""
    pending = load_shared_json(RECOVERY_PENDING_PATH, {})
    if not isinstance(pending, dict) or not pending.get("last_seen"):
        return False
    try:
        last_seen = float(pending["last_seen"])
        recovered_at = float(pending["recovered_at"])
        duration = float(pending.get("duration_seconds") or (recovered_at - last_seen))
        completed_at = float(now if now is not None else time.time())
    except (TypeError, ValueError):
        save_shared_json(RECOVERY_PENDING_PATH, {})
        return False

    jst = timezone(timedelta(hours=9))
    detail = (
        f"最終生存確認: {datetime.fromtimestamp(last_seen, jst):%Y-%m-%d %H:%M:%S JST}\n"
        f"Bot復旧時刻: {datetime.fromtimestamp(recovered_at, jst):%Y-%m-%d %H:%M:%S JST}\n"
        f"監視確認完了: {datetime.fromtimestamp(completed_at, jst):%Y-%m-%d %H:%M:%S JST}\n"
        f"推定停止時間: {format_elapsed(duration)}\n"
        "復旧後の最新ADS-Bデータで登録機の検知処理を実行しました。"
        "停止中に飛行を終えた機体は、無料の現在位置データだけでは復元できません。"
    )
    summary = f"Mac/Botが復旧しました（{datetime.fromtimestamp(recovered_at, jst):%m/%d %H:%M}）"
    queued = queue_system_alert(
        "Mac監視", summary, detail, now=completed_at, severity="recovery"
    )
    if queued:
        save_shared_json(RECOVERY_PENDING_PATH, {})
    return queued


def _in_quiet_hours(config, now):
    quiet = config.get("quiet_hours") or {}
    try:
        start_hour, start_minute = map(int, str(quiet["start"]).split(":"))
        end_hour, end_minute = map(int, str(quiet["end"]).split(":"))
    except (KeyError, TypeError, ValueError):
        return False
    current = datetime.fromtimestamp(now, timezone(timedelta(hours=9)))
    minute = current.hour * 60 + current.minute
    start = start_hour * 60 + start_minute
    end = end_hour * 60 + end_minute
    return start <= minute < end if start < end else minute >= start or minute < end


def _compact_filter(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _personal_filters_match(config, entry, aircraft):
    filters = config.get("filters") or {}
    status = str(filters.get("status") or "all").lower()
    on_ground = bool(aircraft[8])
    if status == "airborne" and on_ground:
        return False
    if status == "ground" and not on_ground:
        return False

    airlines = [_compact_filter(value) for value in filters.get("airlines") or []]
    if airlines:
        callsign = _compact_filter(aircraft[1])
        accepted = [PERSONAL_AIRLINE_ALIASES.get(value, value) for value in airlines]
        if not any(callsign.startswith(value) for value in accepted):
            return False

    types = [_compact_filter(value) for value in filters.get("types") or []]
    if types:
        aircraft_type = _compact_filter(entry.get("type"))
        normalized = normalize_equipment(aircraft_type)
        if not any(normalize_equipment(value) == normalized or value in aircraft_type for value in types):
            return False
    return True


def _distance_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    value = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def build_aircraft_index(states):
    """1回のAPI応答をicao24で索引化し、位置の地方判定も1回だけ行う。"""
    aircraft_by_icao = {}
    region_by_icao = {}
    for aircraft in states:
        if not isinstance(aircraft, (list, tuple)) or len(aircraft) < 12 or not aircraft[0]:
            continue
        icao24 = str(aircraft[0]).strip().lower()
        aircraft_by_icao[icao24] = aircraft
        region_by_icao[icao24] = classify_region(aircraft[6], aircraft[5])
    return aircraft_by_icao, region_by_icao


def build_personal_subscriptions(settings):
    """機体→購読ユーザーの逆引きを作り、全ユーザー総当たりを避ける。"""
    subscriptions = {}
    active_configs = {}
    for user_id, config in settings.items():
        if not isinstance(config, dict):
            continue
        user_id = str(user_id)
        category_enabled = config.get("category_enabled") or {}
        aircraft_enabled = category_enabled.get("aircraft", config.get("enabled", True)) is not False
        if aircraft_enabled:
            for icao24, entry in (config.get("aircraft") or {}).items():
                subscriptions.setdefault(str(icao24).lower(), []).append(
                    (user_id, entry if isinstance(entry, dict) else {})
                )
        if any(category_enabled.get(category, config.get("enabled", True)) is not False
               for category in ("aircraft", "region", "airport")):
            active_configs[user_id] = config
    return subscriptions, active_configs


def build_personal_region_subscriptions(active_configs):
    """機体＋地方の個人通知を機体から逆引きできる形にする。"""
    subscriptions = {}
    for user_id, config in active_configs.items():
        category_enabled = config.get("category_enabled") or {}
        if category_enabled.get("region", config.get("enabled", True)) is False:
            continue
        for icao24, raw in (config.get("region_alerts") or {}).items():
            entry = raw if isinstance(raw, dict) else {}
            regions = [
                str(value).lower()
                for value in (entry.get("regions") or [])
                if str(value).lower() in REGIONS
            ]
            if not regions:
                continue
            subscriptions.setdefault(str(icao24).lower(), []).append(
                (str(user_id), entry, set(regions))
            )
    return subscriptions


def find_personal_special_events(states, settings, notified, now, watchlist=None):
    """個人登録機を条件に従って検出し、ユーザー別DMイベントを作る。"""
    notified = dict(notified)
    aircraft_by_icao, region_by_icao = build_aircraft_index(
        [aircraft for aircraft in states if valid_position(aircraft, now)]
    )
    subscriptions, active_configs = build_personal_subscriptions(settings)
    region_subscriptions = build_personal_region_subscriptions(active_configs)
    active_keys = set()
    events = []
    regular_deliveries = set()
    watchlist = watchlist or {}
    # APIに現れた登録機だけを、逆引きした購読者へ照合する。
    for icao24, subscribers in subscriptions.items():
        aircraft = aircraft_by_icao.get(icao24)
        if aircraft is None:
            continue
        region_key = region_by_icao.get(icao24)
        if region_key is None:
            continue
        for user_id, entry in subscribers:
            config = active_configs[user_id]
            if float(config.get("muted_until") or 0) > now:
                continue
            selected_regions = config.get("regions") or []
            if selected_regions and region_key not in selected_regions:
                continue
            priority = str(entry.get("priority") or "SPECIAL").upper()
            if _in_quiet_hours(config, now) and priority != "SPECIAL":
                continue
            if not _personal_filters_match(config, entry, aircraft):
                continue
            state_key = f"{user_id}:{icao24}"
            active_keys.add(state_key)
            last = notified.get(state_key)
            on_ground = bool(aircraft[8])
            repeat = last is not None
            if last is not None and (
                now - last < RENOTIFY_SECONDS or (on_ground and not RENOTIFY_ON_GROUND)
            ):
                continue
            notified[state_key] = now
            regular_deliveries.add((user_id, icao24))
            events.append({
                "event_key": state_key,
                "user_id": user_id,
                "icao24": icao24,
                "label": entry.get("label") or icao24,
                "type": entry.get("type") or "不明",
                "priority": priority,
                "region": REGIONS[region_key]["name"],
                "repeat": repeat,
                "callsign": (aircraft[1] or "").strip(),
                "longitude": aircraft[5],
                "latitude": aircraft[6],
                "altitude": aircraft[7],
                "on_ground": on_ground,
                "velocity": aircraft[9],
                "track": aircraft[10],
                "vertical_rate": aircraft[11],
                "detected_at": now,
            })

    # 「特定の機体が特定の地方へ入った時」だけ通知する個人ルール。
    # 同じ機体の通常個人通知も現在地を対象にしている場合は、DMを二重送信しない。
    for icao24, subscribers in region_subscriptions.items():
        aircraft = aircraft_by_icao.get(icao24)
        if aircraft is None:
            continue
        region_key = region_by_icao.get(icao24)
        # 実測で他地域へ出た場合は、20分以内でも次回の進入通知を許可する。
        # 受信が途切れただけのときは直前の状態を引き継ぐ。
        for user_id, _, selected_regions in subscribers:
            for exited_region in selected_regions - {region_key}:
                notified.pop(f"region:{user_id}:{icao24}:{exited_region}", None)
        if region_key is None:
            continue
        for user_id, entry, selected_regions in subscribers:
            if region_key not in selected_regions:
                continue
            config = active_configs[user_id]
            if float(config.get("muted_until") or 0) > now:
                continue
            if _in_quiet_hours(config, now):
                continue
            if not _personal_filters_match(config, entry, aircraft):
                continue
            state_key = f"region:{user_id}:{icao24}:{region_key}"
            active_keys.add(state_key)
            last = notified.get(state_key)
            on_ground = bool(aircraft[8])
            # 地方通知は「進入」を知らせるため、同じ地方に滞在中は再通知しない。
            # 監視範囲から離れると状態が整理され、再進入時に再び通知できる。
            if last is not None:
                continue
            notified[state_key] = now
            if (user_id, icao24) in regular_deliveries:
                continue
            events.append({
                "event_key": state_key,
                "alert_kind": "region",
                "target_region": region_key,
                "user_id": user_id,
                "icao24": icao24,
                "label": entry.get("label") or icao24,
                "type": entry.get("type") or "不明",
                "priority": "NORMAL",
                "region": REGIONS[region_key]["name"],
                "repeat": False,
                "callsign": (aircraft[1] or "").strip(),
                "longitude": aircraft[5],
                "latitude": aircraft[6],
                "altitude": aircraft[7],
                "on_ground": on_ground,
                "velocity": aircraft[9],
                "track": aircraft[10],
                "vertical_rate": aircraft[11],
                "detected_at": now,
            })

    for user_id, config in active_configs.items():
        if float(config.get("muted_until") or 0) > now:
            continue
        if (config.get("category_enabled") or {}).get(
                "airport", config.get("enabled", True)) is False:
            continue
        # 空港ウォッチは、サーバーwatchlist内の注目機が指定空港へ近づいた時に通知する。
        for code, airport_config in (config.get("airports") or {}).items():
            airport_config = airport_config if isinstance(airport_config, dict) else {}
            point = AIRPORT_WATCH_POINTS.get(str(code).upper())
            if point is None:
                continue
            airport_lat, airport_lon, airport_name = point
            radius_km = max(10, min(float((airport_config or {}).get("radius_km", 50)), 200))
            for icao24, aircraft in aircraft_by_icao.items():
                if icao24 not in watchlist:
                    continue
                if aircraft[5] is None or aircraft[6] is None:
                    continue
                distance = _distance_km(aircraft[6], aircraft[5], airport_lat, airport_lon)
                if distance > radius_km:
                    continue
                entry = watchlist[icao24] if isinstance(watchlist[icao24], dict) else {"label": watchlist[icao24]}
                if not _personal_filters_match(config, entry, aircraft):
                    continue
                priority = str(entry.get("priority") or "NORMAL").upper()
                if _in_quiet_hours(config, now) and priority != "SPECIAL":
                    continue
                state_key = f"airport:{user_id}:{code}:{icao24}"
                active_keys.add(state_key)
                last = notified.get(state_key)
                if last is not None and now - last < RENOTIFY_SECONDS:
                    continue
                notified[state_key] = now
                if (str(user_id), icao24) in regular_deliveries:
                    continue
                events.append({
                    "event_key": state_key,
                    "user_id": str(user_id), "icao24": icao24,
                    "label": entry.get("label") or icao24, "type": entry.get("type") or "不明",
                    "priority": priority, "region": f"{airport_name}から約{distance:.0f}km",
                    "airport": str(code).upper(), "repeat": last is not None,
                    "callsign": (aircraft[1] or "").strip(), "longitude": aircraft[5],
                    "latitude": aircraft[6], "altitude": aircraft[7], "on_ground": bool(aircraft[8]),
                    "velocity": aircraft[9], "track": aircraft[10], "vertical_rate": aircraft[11],
                    "detected_at": now,
                })

    notified = {
        key: timestamp for key, timestamp in notified.items()
        if key in active_keys or now - timestamp < (
            FLIGHT_CONTEXT_RETENTION_SECONDS if key.startswith("region:") else RENOTIFY_SECONDS
        )
    }
    return events, notified


# ============ 通知(Embed) ============

_COMPASS = ["北", "北東", "東", "南東", "南", "南西", "西", "北西"]


def compass(deg):
    return _COMPASS[int((deg + 22.5) // 45) % 8]


def _load_photo_cache():
    """写真キャッシュを初回だけ読み込み、壊れていても空の状態で継続する。"""
    global _photo_cache
    if _photo_cache is None:
        raw = load_shared_json(PHOTO_CACHE_PATH, {})
        _photo_cache = raw if isinstance(raw, dict) else {}
    return _photo_cache


def _cached_photo(icao24):
    entry = _load_photo_cache().get(icao24)
    if not isinstance(entry, dict):
        return None, 0
    photo = entry.get("photo")
    if not isinstance(photo, dict) or not photo.get("src"):
        return None, 0
    try:
        cached_at = float(entry.get("cached_at") or 0)
    except (TypeError, ValueError):
        cached_at = 0
    return photo, cached_at


def _store_photo_cache(icao24, photo, now):
    cache = _load_photo_cache()
    cache[icao24] = {"photo": photo, "cached_at": now}
    save_shared_json(PHOTO_CACHE_PATH, cache)


def fetch_photo(icao24, now=None):
    """Planespottersから写真を取得し、一時障害時は保存済み写真を返す。"""
    key = str(icao24 or "").strip().lower()
    if not key:
        return None
    current_time = time.time() if now is None else float(now)
    cached, cached_at = _cached_photo(key)
    if cached and current_time - cached_at < PHOTO_CACHE_SECONDS:
        return cached

    url = f"https://api.planespotters.net/pub/photos/hex/{key}"
    for attempt in range(PHOTO_MAX_ATTEMPTS):
        try:
            response = tracked_get(
                url,
                timeout=PHOTO_TIMEOUT,
                headers={"User-Agent": PLANESPOTTERS_USER_AGENT},
            )
            if response.status_code == 200:
                photos = response.json().get("photos") or []
                if not photos:
                    return cached
                item = photos[0]
                thumbnail = (
                    item.get("thumbnail_large") or item.get("thumbnail") or {}
                ).get("src")
                if not thumbnail:
                    return cached
                photo = {
                    "src": thumbnail,
                    "link": item.get("link"),
                    "photographer": item.get("photographer"),
                }
                _store_photo_cache(key, photo, current_time)
                return photo

            retryable = response.status_code == 429 or response.status_code >= 500
            logger.warning(
                "写真API応答エラー: %s / HTTP %s%s",
                key,
                response.status_code,
                "（保存済み写真を使用）" if cached else "",
            )
            if not retryable:
                break
        except (requests.RequestException, ValueError) as exc:
            logger.warning(
                "写真取得に失敗: %s (%d/%d)%s: %s",
                key,
                attempt + 1,
                PHOTO_MAX_ATTEMPTS,
                "（保存済み写真を使用）" if cached else "",
                exc,
            )
        if attempt + 1 < PHOTO_MAX_ATTEMPTS:
            time.sleep(0.2)
    return cached


def fetch_route(callsign):
    """adsbdb のコールサイン→予定ルートDBから、出発地・到着地を取得する。なければNone。

    ADS-B の電波には出発地/到着地は含まれないので、コールサイン(JAL123など)から
    「その便の予定ルート」を引いている。不定期便・軍用機・貨物・プライベート機は
    載っていないことが多く、同じコールサインで複数区間を飛ぶ便は外れることもある。
    """
    callsign = (callsign or "").strip()
    if not callsign:
        return None
    try:
        r = tracked_get(
            f"https://api.adsbdb.com/v0/callsign/{callsign}",
            timeout=ROUTE_TIMEOUT,
            headers={"User-Agent": "aircraft-alert/1.0"},
        )
        if r.status_code != 200:
            return None
        body = r.json().get("response")
        flightroute = body.get("flightroute") if isinstance(body, dict) else None
        if not flightroute or not flightroute.get("origin") or not flightroute.get("destination"):
            return None
        route = {
            "origin": flightroute["origin"],
            "destination": flightroute["destination"],
            "flight_iata": flightroute.get("callsign_iata"),
            "airline": (flightroute.get("airline") or {}).get("name"),
        }
        return correct_route(callsign, route)
    except (requests.RequestException, ValueError, AttributeError):
        return None


def _cache_get(cache, key):
    item = cache.get(key)
    if item and item[0] > time.monotonic():
        return True, item[1]
    cache.pop(key, None)
    return False, None


def fetch_fallback_callsign(icao24):
    """OpenSkyのコールサインが空の時、icao24から補助ADS-Bデータを1回だけ引く。"""
    key = str(icao24 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{6}", key):
        return ""
    cached, value = _cache_get(_callsign_cache, key)
    if cached:
        return value
    callsign = ""
    for base in ("https://opendata.adsb.fi/api", "https://api.adsb.lol"):
        try:
            headers = {"User-Agent": "aircraft-alert/1.0"}
            if base.endswith("adsb.lol") and os.environ.get("ADSB_LOL_API_KEY"):
                headers["x-api-key"] = os.environ["ADSB_LOL_API_KEY"]
            response = tracked_get(f"{base}/v2/hex/{key}", timeout=CALLSIGN_TIMEOUT, headers=headers)
            if response.status_code != 200:
                continue
            aircraft = next((
                item for item in (response.json().get("ac") or [])
                if str(item.get("hex") or "").strip().lower() == key
            ), None)
            if not any(isinstance((aircraft or {}).get(field), (int, float))
                       and (aircraft or {})[field] > FLIGHT_DATA_STALE_SECONDS for field in ("seen", "seen_pos")):
                callsign = str((aircraft or {}).get("flight") or (aircraft or {}).get("callsign") or "").strip().upper()
            if callsign:
                break
        except (requests.RequestException, ValueError, AttributeError):
            continue
    lifetime = CALLSIGN_CACHE_SECONDS if callsign else CALLSIGN_NEGATIVE_CACHE_SECONDS
    _callsign_cache[key] = (time.monotonic() + lifetime, callsign)
    if callsign:
        logger.info("補助ADS-Bからコールサインを補完: %s -> %s", key, callsign)
    return callsign


def fetch_route_cached(callsign, icao24=None, now=None):
    """同じ便名でも日付・機体が異なるルートを混同しないように保存する。"""
    key = str(callsign or "").strip().upper()
    if not key:
        return None
    aircraft_key = str(icao24 or "").strip().lower()
    current_time = time.time() if now is None else float(now)
    japan_time = timezone(timedelta(hours=9))
    flight_day = datetime.fromtimestamp(current_time, japan_time).date().isoformat()
    cache_key = (key, flight_day, aircraft_key)
    cached, value = _cache_get(_route_cache, cache_key)
    if cached:
        return value
    route = fetch_route(key)
    _route_cache[cache_key] = (time.monotonic() + ROUTE_CACHE_SECONDS, route)
    return route


def _airport_code(airport):
    if not isinstance(airport, dict):
        return ""
    return str(airport.get("iata_code") or "").strip().upper()


def observed_departure_airport(lat, lon, track=None, altitude=None, vertical_rate=None):
    """離陸直後の位置・高度・上昇方向から、実際に離陸した主要空港を求める。"""
    try:
        lat_value, lon_value = float(lat), float(lon)
        altitude_value = float(altitude)
        vertical_rate_value = float(vertical_rate)
    except (TypeError, ValueError):
        return None
    if altitude_value > DEPARTURE_MAX_ALTITUDE_M:
        return None
    if vertical_rate_value < DEPARTURE_MIN_VERTICAL_RATE_MPS:
        return None

    candidates = []
    for code, (airport_lat, airport_lon, airport_name) in AIRPORT_WATCH_POINTS.items():
        distance = haversine_km(lat_value, lon_value, airport_lat, airport_lon)
        if distance <= DEPARTURE_AIRPORT_RADIUS_KM:
            candidates.append((distance, code, airport_lat, airport_lon, airport_name))
    if not candidates:
        return None
    distance, code, airport_lat, airport_lon, airport_name = min(candidates)

    # 空港から十分離れた後は、機首が空港から現在地へ向かう方向と大きく
    # 食い違う場合を除外する。空港上空では方位が不安定なので判定しない。
    try:
        track_value = float(track) % 360
    except (TypeError, ValueError):
        track_value = None
    if track_value is not None and distance >= 2:
        outbound_bearing = _initial_bearing(airport_lat, airport_lon, lat_value, lon_value)
        if _heading_difference(track_value, outbound_bearing) > DEPARTURE_MAX_HEADING_DIFFERENCE:
            return None

    return {
        "iata_code": code,
        "name": AIRPORT_SHORT_NAMES.get(code) or airport_name,
        "latitude": airport_lat,
        "longitude": airport_lon,
    }


def reconcile_route_departure(route, lat, lon, track=None, altitude=None, vertical_rate=None):
    """予定出発地と離陸直後の実測空港が違う場合だけ、安全に出発地を補正する。"""
    if not isinstance(route, dict):
        return route
    observed = observed_departure_airport(
        lat, lon, track=track, altitude=altitude, vertical_rate=vertical_rate,
    )
    if observed is None:
        return route
    scheduled_origin = route.get("origin") or {}
    destination = route.get("destination") or {}
    observed_code = _airport_code(observed)
    scheduled_code = _airport_code(scheduled_origin)
    destination_code = _airport_code(destination)
    if not observed_code or observed_code == scheduled_code:
        return route
    # 到着空港付近で上昇するゴーアラウンドは、出発便として補正しない。
    if observed_code == destination_code:
        return route

    corrected = dict(route)
    corrected["origin"] = observed
    corrected["_scheduled_origin"] = dict(scheduled_origin)
    corrected["_origin_corrected"] = True
    return corrected


def resolve_flight_context(
    icao24, callsign, lat, lon, track=None, altitude=None, vertical_rate=None,
    observation=None,
):
    """コールサインを補完し、現在位置と矛盾しない区間だけを返す。"""
    resolved = str(callsign or "").strip().upper()
    route = fetch_route_cached(resolved, icao24) if resolved else None
    route = reconcile_route_departure(
        route, lat, lon, track=track, altitude=altitude,
        vertical_rate=vertical_rate,
    )
    verified_route = route if route_matches_position(
        route, lat, lon, track=track, altitude=altitude,
        vertical_rate=vertical_rate,
    ) else None

    # 独立したADS-B受信網でもコールサインを照合する。便名が急変した直後は、
    # 一致を確認できるか、位置と合う別候補が得られるまで経路を表示しない。
    fallback = fetch_fallback_callsign(icao24)
    source_agreement = bool(resolved and fallback and resolved == fallback)
    fallback_verified = None
    if fallback and fallback != resolved:
        fallback_route = fetch_route_cached(fallback, icao24)
        fallback_route = reconcile_route_departure(
            fallback_route, lat, lon, track=track, altitude=altitude,
            vertical_rate=vertical_rate,
        )
        fallback_verified = fallback_route if route_matches_position(
            fallback_route, lat, lon, track=track, altitude=altitude,
            vertical_rate=vertical_rate,
        ) else None
        if fallback_verified is not None and verified_route is None:
            resolved = fallback
            verified_route = fallback_verified

    observation = observation if isinstance(observation, dict) else None
    if observation:
        if not observation.get("position_consistent", True):
            verified_route = None
        if not observation.get("data_fresh", True):
            verified_route = None
        if observation.get("callsign_abrupt") and not source_agreement:
            previous = str(observation.get("previous_callsign") or "").upper()
            if fallback and fallback == previous and fallback_verified is not None:
                resolved = fallback
                verified_route = fallback_verified
            else:
                verified_route = None

    if verified_route is not None:
        confidence = (
            "corrected" if verified_route.get("_origin_corrected")
            else "high" if (
                source_agreement
                or (observation and observation.get("callsign_stable"))
            ) else "estimated"
        )
        verified_route = dict(verified_route)
        verified_route["_confidence"] = confidence

    return resolved, verified_route


def enrich_personal_event_flight_context(events):
    """個人通知イベントにも、サーバー通知と同じコールサイン・区間補完を付ける。"""
    for event in events:
        callsign, route = resolve_flight_context(
            event.get("icao24"),
            event.get("callsign"),
            event.get("latitude"),
            event.get("longitude"),
            event.get("track"),
            event.get("altitude"),
            event.get("vertical_rate"),
            _flight_observations.get(str(event.get("icao24") or "").lower()),
        )
        if callsign:
            event["callsign"] = callsign
        if route:
            event["route"] = route
    return events


def format_airport(airport):
    iata = (airport.get("iata_code") or "").upper()
    code = iata or airport.get("icao_code") or "?"
    name = AIRPORT_SHORT_NAMES.get(iata) or airport.get("name") or airport.get("municipality") or ""
    return f"{name} ({code})" if name else code


def _tracked_icaos(watchlist, personal_settings):
    tracked = {str(value).strip().lower() for value in watchlist}
    for config in (personal_settings or {}).values():
        if not isinstance(config, dict):
            continue
        tracked.update(
            str(value).strip().lower()
            for value in (config.get("aircraft") or {})
        )
        tracked.update(
            str(value).strip().lower()
            for value in (config.get("region_alerts") or {})
        )
    return {value for value in tracked if re.fullmatch(r"[0-9a-f]{6}", value)}


def active_monitor_rules(rules, personal_settings, category):
    enabled = []
    for rule in rules:
        if not isinstance(rule, dict) or rule_expired(rule):
            continue
        config = personal_settings.get(str(rule.get("owner_id"))) or {}
        active = ((config.get("category_enabled") or {}).get(category, config.get("enabled", True))
                  if rule.get("scope") == "personal" else rule.get("enabled", True))
        if rule.get("scope") == "personal" and float(config.get("muted_until") or 0) > time.time():
            continue
        if active is not False:
            enabled.append(rule)
    return enabled


def destination_context_icaos(states, rules, personal_settings):
    """行き先監視の対象も、通常のOpenSky観測から共有する。"""
    enabled = active_monitor_rules(rules, personal_settings, "destination")
    tracked = {rule.get("icao24") for rule in enabled if rule.get("icao24")}
    airlines = {rule.get("airline") for rule in enabled if rule.get("airline")}
    for aircraft in states:
        if not isinstance(aircraft, (list, tuple)) or len(aircraft) < 2:
            continue
        callsign = str(aircraft[1] or "").strip().upper()
        match = re.match(r"^([A-Z]{3}|[A-Z0-9]{2})\d", callsign)
        if match and IATA_TO_ICAO.get(match.group(1), match.group(1)) in airlines:
            tracked.add(str(aircraft[0] or "").lower())
    return {value for value in tracked if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{6}", value)}


def equipment_context_icaos(states, rules, personal_settings):
    flights = {
        canonical_callsign(rule.get("flight"))
        for rule in active_monitor_rules(rules, personal_settings, "equipment")
        if rule.get("flight")
    }
    return {
        str(aircraft[0]).lower() for aircraft in states
        if aircraft and len(aircraft) >= 2 and canonical_callsign(aircraft[1]) in flights
        and re.fullmatch(r"[0-9a-fA-F]{6}", str(aircraft[0]))
    }


def update_flight_context_state(states, tracked_icaos, previous_state, now):
    """直前観測との連続性を確認し、次回へ渡す小さな状態を作る。"""
    previous_state = previous_state if isinstance(previous_state, dict) else {}
    next_state = {}
    for key, value in previous_state.items():
        if not isinstance(value, dict):
            continue
        try:
            age = now - float(value.get("last_seen") or 0)
        except (TypeError, ValueError):
            continue
        if age <= FLIGHT_CONTEXT_RETENTION_SECONDS:
            next_state[key] = value
    observations = {}

    for aircraft in states:
        if not valid_position(aircraft, now):
            if isinstance(aircraft, (list, tuple)) and aircraft:
                icao24 = str(aircraft[0] or "").strip().lower()
                if icao24 in tracked_icaos:
                    observations[icao24] = {"position_consistent": False, "data_fresh": False}
            continue
        icao24 = str(aircraft[0] or "").strip().lower()
        if icao24 not in tracked_icaos:
            continue
        lat, lon = aircraft[6], aircraft[5]
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue

        callsign = str(aircraft[1] or "").strip().upper()
        on_ground = bool(aircraft[8])
        previous = previous_state.get(icao24)
        previous = previous if isinstance(previous, dict) else None
        elapsed = now - float((previous or {}).get("last_seen") or 0)
        continuous = bool(
            previous and 0 < elapsed <= FLIGHT_CONTEXT_MAX_GAP_SECONDS
        )

        position_consistent = True
        if continuous:
            try:
                distance = haversine_km(
                    float(previous["latitude"]), float(previous["longitude"]), lat, lon,
                )
                implied_speed = distance * 3600 / elapsed
                altitude_change_rate = abs(
                    float(aircraft[7]) - float(previous["altitude"])
                ) / elapsed
                position_consistent = (
                    implied_speed <= FLIGHT_CONTEXT_MAX_GROUND_SPEED_KMH
                    and altitude_change_rate <= FLIGHT_CONTEXT_MAX_VERTICAL_SPEED_MPS
                )
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                position_consistent = True

        last_contact = aircraft[4]
        position_time = aircraft[3]
        data_fresh = True
        if isinstance(last_contact, (int, float)):
            data_fresh = -30 <= now - last_contact <= FLIGHT_DATA_STALE_SECONDS

        previous_callsign = str((previous or {}).get("callsign") or "").upper()
        same_callsign = bool(callsign and callsign == previous_callsign)
        reset_allowed = bool(
            not continuous or on_ground or (previous and previous.get("on_ground"))
        )
        if not callsign:
            consecutive = int((previous or {}).get("consecutive") or 0)
            callsign_abrupt = bool((previous or {}).get("callsign_abrupt"))
        elif same_callsign:
            consecutive = int((previous or {}).get("consecutive") or 1) + 1
            callsign_abrupt = bool(
                (previous or {}).get("callsign_abrupt")
                and consecutive < FLIGHT_CONTEXT_STABLE_OBSERVATIONS
            )
        else:
            consecutive = 1
            callsign_abrupt = bool(previous_callsign and not reset_allowed)

        observation = {
            "callsign_stable": bool(
                callsign and (
                    consecutive >= FLIGHT_CONTEXT_STABLE_OBSERVATIONS
                    or reset_allowed and on_ground
                )
            ),
            "callsign_abrupt": callsign_abrupt,
            "previous_callsign": previous_callsign,
            "position_consistent": position_consistent,
            "data_fresh": data_fresh,
            "consecutive": consecutive,
        }
        observations[icao24] = observation

        # 明らかな位置飛びは保存せず、次回も最後の正常位置と比較する。
        if not position_consistent or not data_fresh:
            continue
        next_state[icao24] = {
            "callsign": callsign or previous_callsign,
            "callsign_observed_at": now if callsign else (previous or {}).get("callsign_observed_at"),
            "consecutive": consecutive,
            "callsign_abrupt": callsign_abrupt,
            "latitude": lat,
            "longitude": lon,
            "altitude": aircraft[7],
            "velocity": aircraft[9],
            "track": aircraft[10],
            "vertical_rate": aircraft[11],
            "on_ground": on_ground,
            "last_contact": last_contact,
            "position_time": position_time if isinstance(position_time, (int, float)) else last_contact,
            "last_seen": now,
        }

    return observations, next_state


def format_detection_reason(priority, region_name, repeat=False):
    """通知レベルと検出状態を、自然な日本語の説明にする。"""
    aircraft_label = {
        "SPECIAL": "特別注目機（SPECIAL）",
        "WATCH": "注目機（WATCH）",
        "NORMAL": "登録機",
    }.get(priority, "登録機")
    status = "引き続き検出しています" if repeat else "新たに検出しました"
    return f"{aircraft_label}を{region_name}の監視範囲内で{status}。"


def build_embed(
    icao24, entry, aircraft, photo=None, route=None, repeat=False,
    region_name=AIRPORT_NAME,
):
    """OpenSkyの state vector から Discord Embed(dict)を組み立てる。"""
    label = entry["label"]
    aircraft_type = entry["type"]
    priority = effective_priority(entry)

    callsign = (aircraft[1] or "").strip()
    lon, lat = aircraft[5], aircraft[6]
    altitude = aircraft[7]
    on_ground = aircraft[8]
    velocity = aircraft[9]
    track = aircraft[10]
    vrate = aircraft[11]

    fields = [
        {"name": "機種", "value": aircraft_type, "inline": True},
        {"name": "コールサイン", "value": f"`{callsign or '不明'}`", "inline": True},
        {"name": "icao24", "value": f"`{icao24}`", "inline": True},
        {"name": "通知レベル", "value": priority, "inline": True},
        {
            "name": "検出理由",
            "value": format_detection_reason(priority, region_name, repeat),
            "inline": False,
        },
    ]
    if route and route_matches_position(
        route, lat, lon, track=track, altitude=altitude, vertical_rate=vrate,
    ):
        flight = f"{route['flight_iata']} · " if route.get("flight_iata") else ""
        confidence = route.get("_confidence")
        field_name = (
            "区間(高信頼)" if confidence == "high"
            else "区間(実測補正)" if confidence == "corrected"
            else "区間(推定)"
        )
        value = f"{flight}{format_airport(route['origin'])} → {format_airport(route['destination'])}"
        if confidence == "corrected" and route.get("_scheduled_origin"):
            value += (
                f"\n予定情報は {format_airport(route['_scheduled_origin'])} 発でしたが、"
                f"{format_airport(route['origin'])}付近からの上昇を検知したため補正"
            )
        fields.append({
            "name": field_name,
            "value": value,
            "inline": False,
        })

    if not on_ground:
        if altitude is not None:
            fields.append({
                "name": "高度",
                "value": f"{altitude:,.0f} m ({altitude * 3.28084:,.0f} ft)",
                "inline": True,
            })
        if velocity is not None:
            fields.append({
                "name": "速度",
                "value": f"{velocity * 3.6:,.0f} km/h ({velocity * 1.94384:,.0f} kt)",
                "inline": True,
            })
        if track is not None:
            fields.append({
                "name": "進行方向",
                "value": f"{compass(track)} ({track:.0f}°)",
                "inline": True,
            })
        if vrate is not None and abs(vrate) >= 1:
            arrow = "↑ 上昇" if vrate > 0 else "↓ 降下"
            fields.append({
                "name": "垂直速度",
                "value": f"{arrow} {abs(vrate):.1f} m/s",
                "inline": True,
            })

    if priority == "SPECIAL":
        title_prefix, color = "🚨 SPECIAL AIRCRAFT", COLOR_SPECIAL
    elif priority == "WATCH":
        title_prefix, color = "🟠 WATCH AIRCRAFT", COLOR_WATCH
    else:
        title_prefix = "✈️"
        color = COLOR_GROUND if on_ground else COLOR_AIRBORNE

    embed = {
        "title": f"{title_prefix} {label} を検知" + ("(範囲内に継続中)" if repeat else ""),
        "url": f"https://globe.adsbexchange.com/?icao={icao24}",
        "description": (
            f"**{'地上(到着/駐機中)' if on_ground else '飛行中'}** · {region_name}"
            + (f"\n位置: {lat:.3f}, {lon:.3f}" if lat is not None and lon is not None else "")
        ),
        "color": color,
        "fields": fields,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if photo:
        embed["image"] = {"url": photo["src"]}
        credit = photo.get("photographer") or "不明"
        embed["footer"] = {"text": f"Photo: {credit} / Planespotters.net"}
    else:
        embed["footer"] = {"text": "タイトルをタップで地図(ADS-B Exchange)"}

    return embed


def notify_discord(icao24, entry, aircraft, webhook_url, region_name, repeat=False):
    label = entry["label"]
    aircraft_type = entry["type"]
    priority = effective_priority(entry)
    photo = fetch_photo(icao24)
    callsign, route_verified = resolve_flight_context(
        icao24, aircraft[1], aircraft[6], aircraft[5],
        aircraft[10], aircraft[7], aircraft[11],
        _flight_observations.get(str(icao24).lower()),
    )
    enriched_aircraft = list(aircraft)
    enriched_aircraft[1] = callsign or aircraft[1]
    embed = build_embed(
        icao24, entry, enriched_aircraft, photo, route_verified, repeat, region_name
    )

    payload = {
        # スマホのプッシュ通知プレビューはcontentが表示されるため入れておく
        "content": (
            ("🚨 **SPECIAL**" if priority == "SPECIAL" else "🟠 **WATCH**" if priority == "WATCH" else "✈️")
            + f" **{label}** ({aircraft_type}) を検知"
            + ("(範囲内に継続中)" if repeat else "")
        ),
        "embeds": [embed],
    }
    try:
        response = request_with_retry("post", webhook_url, json=payload)
        if response.status_code >= 400:
            queue_system_alert("Discord", "航空機通知の送信に失敗", f"{region_name} / HTTP {response.status_code}", response.status_code)
            response.raise_for_status()
        logger.info(
            "Discord通知: %s (%s / %s) %s 写真=%s 区間=%s",
            response.status_code, f"{region_name}/{label}", aircraft_type,
            "再通知" if repeat else "初回",
            "あり" if photo else "なし", "あり" if route_verified else "不一致/なし",
        )
        record_event("server_notification_sent")
        return True
    except requests.exceptions.RequestException as exc:
        logger.error("Discord通知に失敗しました(%s): %s", label, redact_webhook_credentials(exc))
        status = getattr(getattr(exc, "response", None), "status_code", None)
        queue_system_alert("Discord", "航空機通知の送信に失敗", str(exc), status)
        record_event("server_notification_failed")
        return False


def run_monitor():
    global _flight_observations
    logger.info("チェック開始")

    missing = [name for name, value in (
        ("OPENSKY_CLIENT_ID", CLIENT_ID),
        ("OPENSKY_CLIENT_SECRET", CLIENT_SECRET),
        ("AIRCRAFT_WEBHOOK_URL", JAPAN_WEBHOOK_URL),
        *((region["env"], region["webhook"]) for region in REGIONS.values() if region["env"]),
    ) if not value]
    if missing:
        logger.error(".env に次の設定がありません: %s", ", ".join(missing))
        queue_system_alert("設定", "必須設定が不足", ", ".join(missing))
        return

    watchlist = load_watchlist()
    notified = load_notified()
    original_notified = notified

    # 1. OAuth2 トークンの取得
    token_url = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
    token_data = {
        "grant_type": "client_credentials",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }

    try:
        token_res = request_with_retry("post", token_url, data=token_data)
    except requests.exceptions.RequestException as exc:
        logger.error("トークン取得に失敗しました(リトライ上限到達): %s", exc)
        queue_system_alert("OpenSky", "認証サーバーへ接続できません", str(exc))
        return

    if token_res.status_code != 200:
        logger.error("トークン取得エラー: %d / 詳細: %s", token_res.status_code, token_res.text)
        queue_system_alert("OpenSky", "認証または利用制限エラー", token_res.text, token_res.status_code)
        return

    access_token = token_res.json().get("access_token")

    # 2. API へデータ要求
    url = "https://opensky-network.org/api/states/all"
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        response = request_with_retry("get", url, params=JAPAN_BBOX, headers=headers)
    except requests.exceptions.RequestException as exc:
        logger.error("API取得に失敗しました(リトライ上限到達): %s", exc)
        queue_system_alert("OpenSky", "航空機データAPIへ接続できません", str(exc))
        return

    if response.status_code != 200:
        logger.error("APIエラー: %d / 詳細: %s", response.status_code, response.text)
        queue_system_alert("OpenSky", "航空機データAPIの利用制限または障害", response.text, response.status_code)
        return

    data = response.json()
    now = time.time()
    states = fresh_position_states(data.get("states") or [], now)

    # メンバーごとの個人SPECIALを通常通知とは独立して判定し、
    # Botが本人へDMするためのイベントキューへ渡す。
    personal_settings = load_shared_json(PERSONAL_SPECIALS_PATH, {})
    destination_rules = load_shared_json(DESTINATION_ALERTS_PATH, {}).get("rules") or []
    equipment_rules = load_shared_json(EQUIPMENT_ALERTS_PATH, {}).get("rules") or []
    previous_flight_state = load_shared_json(FLIGHT_CONTEXT_STATE_PATH, {})
    _flight_observations, next_flight_state = update_flight_context_state(
        states,
        _tracked_icaos(watchlist, personal_settings)
        | destination_context_icaos(states, destination_rules, personal_settings)
        | equipment_context_icaos(states, equipment_rules, personal_settings),
        previous_flight_state,
        now,
    )
    if next_flight_state != previous_flight_state:
        save_shared_json(FLIGHT_CONTEXT_STATE_PATH, next_flight_state)
    states = [
        aircraft for aircraft in states
        if _flight_observations.get(str(aircraft[0]).lower(), {}).get("position_consistent", True)
    ]
    _, region_by_icao = build_aircraft_index(states)
    personal_notified = load_shared_json(PERSONAL_SPECIAL_STATE_PATH, {})
    original_personal_notified = personal_notified
    personal_events, personal_notified = find_personal_special_events(
        states, personal_settings, personal_notified, now, watchlist
    )
    enrich_personal_event_flight_context(personal_events)
    append_personal_special_events(personal_events)
    append_personal_detection_history(personal_events, now)
    if personal_notified != original_personal_notified:
        save_shared_json(PERSONAL_SPECIAL_STATE_PATH, personal_notified)

    to_notify, notified, currently_present = find_new_region_detections(
        states, watchlist, notified, now, region_by_icao
    )
    region_notifications = set()
    for region_key, icao24, aircraft, repeat in to_notify:
        region = REGIONS[region_key]
        if not region["webhook"]:
            continue
        if notify_discord(
            icao24, watchlist[icao24], aircraft,
            region["webhook"], region["name"], repeat,
        ):
            region_notifications.add((icao24, region["webhook"]))
        else:
            key = f"{region_key}:{icao24}"
            if key in original_notified:
                notified[key] = original_notified[key]
            else:
                notified.pop(key, None)

    # 地方の範囲外にいる登録機は「日本周辺」へ先行通知する。
    # 地方へ入った後は地方通知へ切り替わるため、通常機が両方へ重複しない。
    outer_states = [
        aircraft for aircraft in states
        if (
            (aircraft[0] or "").strip().lower() in watchlist
            and region_by_icao.get((aircraft[0] or "").strip().lower()) is None
        )
    ]
    outer_notify, notified, outer_present = find_new_area_detections(
        outer_states, watchlist, notified, now, "japan_outer"
    )
    for icao24, aircraft, repeat in outer_notify:
        if not notify_discord(
            icao24, watchlist[icao24], aircraft,
            JAPAN_WEBHOOK_URL,
            "日本周辺",
            repeat,
        ):
            key = f"japan_outer:{icao24}"
            if key in original_notified:
                notified[key] = original_notified[key]
            else:
                notified.pop(key, None)

    # /nationwide がONの機体だけは、地方の範囲内でも地方と日本周辺の両方へ通知する。
    # 地方外の機体は上の日本周辺通知で処理済みなので、ここでは除外する。
    nationwide_states = []
    for aircraft in states:
        icao24 = (aircraft[0] or "").strip().lower()
        entry = watchlist.get(icao24)
        if (
            entry
            and should_send_japan_alert(aircraft, entry)
            and region_by_icao.get(icao24) is not None
        ):
            nationwide_states.append(aircraft)
    nationwide_notify, notified, nationwide_present = find_new_area_detections(
        nationwide_states, watchlist, notified, now, "nationwide"
    )
    for icao24, aircraft, repeat in nationwide_notify:
        # Webhookの設定ミスで日本周辺と地方が同じチャンネルを指していても、
        # 1回の監視中に同じ機体を同じ送信先へ二重投稿しない。
        if (icao24, JAPAN_WEBHOOK_URL) in region_notifications:
            logger.warning(
                "日本周辺通知を省略: %s は同じWebhookへ地方通知済みです", icao24
            )
            continue
        if not notify_discord(
            icao24, watchlist[icao24], aircraft,
            JAPAN_WEBHOOK_URL,
            "日本国内(全国通知)",
            repeat,
        ):
            key = f"nationwide:{icao24}"
            if key in original_notified:
                notified[key] = original_notified[key]
            else:
                notified.pop(key, None)

    if notified != original_notified:
        save_notified(notified)

    # Mac/Botの停止を検知していた場合も、この実行で最新ADS-Bデータの処理が
    # 最後まで成功したことを確認してから管理者へ復旧通知する。
    complete_recovery_notice(now=time.time())

    logger.info(
        "チェック完了。地方別=%s / 日本周辺=%s / 個人SPECIAL=%d件",
        currently_present or "なし",
        (outer_present | nationwide_present) or "なし",
        len(personal_events),
    )
    record_event("personal_detected", len(personal_events))
    record_event("position_samples", len(states))
    return True


def main():
    """同時起動を拒否して、API取得・状態更新・通知の二重実行を防ぐ。"""
    with open(MONITOR_LOCK_PATH, "a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.warning("別の監視処理が実行中のため、今回の重複実行を省略します")
            record_event("monitor_overlap")
            return
        record_event("monitor_started")
        try:
            result = run_monitor()
        except Exception:
            record_event("monitor_failed")
            raise
        record_event("monitor_ok" if result else "monitor_failed")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logger.exception("監視処理が予期せず停止しました")
        queue_system_alert("監視システム", "監視処理が予期せず停止", repr(exc))
        raise
