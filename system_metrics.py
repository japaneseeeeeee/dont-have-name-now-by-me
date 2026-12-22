"""航空機監視の匿名化された運用メトリクス。通知判定から独立したローカル集計。"""

import json
import logging
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

JST = timezone(timedelta(hours=9))
METRICS_PATH = os.environ.get(
    "AIRCRAFT_METRICS_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "system_metrics.sqlite3")
)
logger = logging.getLogger("aircraft-metrics")
_last_warning = 0.0


def service_for_url(url):
    parsed = urlsplit(str(url))
    host = parsed.hostname or ""
    if "opensky-network.org" in host:
        return "OpenSky 認証" if host.startswith("auth.") else "OpenSky 位置情報"
    if "adsb.fi" in host:
        return "adsb.fi"
    if "adsb.lol" in host:
        return "adsb.lol"
    if "adsb.one" in host:
        return "adsb.one"
    if "adsbdb.com" in host:
        return "ADSBDB 経路"
    if "hexdb.io" in host:
        return "HexDB"
    if "planespotters.net" in host:
        return "Planespotters"
    if "aerodatabox" in host:
        return "AeroDataBox"
    if host.endswith(".workers.dev"):
        return "Worker 到着予定" if "/internal/destination-arrivals/" in parsed.path else "Cloudflare Worker"
    if host == "api.github.com" or host.endswith("githubusercontent.com") or host == "github.com":
        return "GitHub"
    if host in {"discord.com", "discordapp.com"} or host.endswith(".discord.com"):
        return "Discord Webhook" if "/webhooks/" in parsed.path else "Discord API"
    if "ourairports" in parsed.path:
        return "空港データ"
    return "その他 API"


@contextmanager
def _connect():
    connection = sqlite3.connect(METRICS_PATH, timeout=1)
    try:
        connection.execute("PRAGMA busy_timeout=1000")
        connection.execute(
            """CREATE TABLE IF NOT EXISTS usage (
                bucket TEXT NOT NULL, service TEXT NOT NULL, attempts INTEGER NOT NULL,
                success INTEGER NOT NULL, errors INTEGER NOT NULL, limited INTEGER NOT NULL,
                duration REAL NOT NULL, last_status TEXT NOT NULL, last_at REAL NOT NULL,
                PRIMARY KEY (bucket, service)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS events (
                bucket TEXT NOT NULL, kind TEXT NOT NULL, count INTEGER NOT NULL,
                last_at REAL NOT NULL, PRIMARY KEY (bucket, kind)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS adsb_limits (
                service TEXT PRIMARY KEY, utc_day INTEGER NOT NULL, used INTEGER NOT NULL,
                next_at REAL NOT NULL, blocked_until REAL NOT NULL, reason TEXT NOT NULL
            )"""
        )
        with connection:
            yield connection
    finally:
        connection.close()


def _warn(exc):
    global _last_warning
    now = time.time()
    if now - _last_warning > 1800:
        logger.warning("メトリクス記録に失敗: %s", type(exc).__name__)
        _last_warning = now


def _bucket(now):
    return datetime.fromtimestamp(now, JST).strftime("%Y-%m-%dT%H")


def record_api(service, status, elapsed=0, now=None):
    if os.environ.get("AIRCRAFT_METRICS_DISABLED") == "1":
        return
    now = time.time() if now is None else now
    successful = isinstance(status, int) and 200 <= status < 400
    try:
        with _connect() as db:
            db.execute(
                """INSERT INTO usage VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bucket, service) DO UPDATE SET
                attempts=attempts+1, success=success+excluded.success,
                errors=errors+excluded.errors, limited=limited+excluded.limited,
                duration=duration+excluded.duration, last_status=excluded.last_status,
                last_at=excluded.last_at""",
                (_bucket(now), service, int(successful), int(not successful), int(status == 429),
                 max(0, float(elapsed)), str(status), now),
            )
    except (OSError, sqlite3.Error, ValueError) as exc:
        _warn(exc)


def record_event(kind, count=1, now=None):
    if os.environ.get("AIRCRAFT_METRICS_DISABLED") == "1":
        return
    now = time.time() if now is None else now
    try:
        with _connect() as db:
            db.execute(
                """INSERT INTO events VALUES (?, ?, ?, ?)
                ON CONFLICT(bucket, kind) DO UPDATE SET
                count=count+excluded.count, last_at=excluded.last_at""",
                (_bucket(now), kind, int(count), now),
            )
    except (OSError, sqlite3.Error, ValueError) as exc:
        _warn(exc)


def tracked_request(method, url, **kwargs):
    import requests
    started = time.monotonic()
    service = service_for_url(url)
    status = "通信失敗"
    try:
        response = requests.request(method, url, **kwargs)
        status = response.status_code
        return response
    finally:
        record_api(service, status, time.monotonic() - started)


ADSB_SERVICES = {"adsb.fi", "adsb.lol", "adsb.one"}
ADSB_LOL_KEYLESS_DAILY_LIMIT = 450


def reserve_adsb_request(service, now=None):
    """Macの監視とBotで同じ利用枠・再試行時刻を共有する。"""
    if service not in ADSB_SERVICES or os.environ.get("AIRCRAFT_METRICS_DISABLED") == "1":
        return 0, ""
    now = time.time() if now is None else now
    day = int(now // 86400)
    day_end = (day + 1) * 86400
    try:
        with _connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT utc_day,used,next_at,blocked_until,reason FROM adsb_limits WHERE service=?", (service,)).fetchone()
            if row:
                old_day, used, next_at, blocked_until, reason = row
                if old_day != day:
                    used = 0
            else:
                used = 0
                next_at = blocked_until = 0
                reason = ""
                if service == "adsb.lol":
                    used = db.execute("SELECT COALESCE(SUM(attempts),0) FROM usage WHERE service=? AND bucket>=? AND bucket<?",
                                      (service, _bucket(day * 86400), _bucket(day_end))).fetchone()[0]
                previous = db.execute("SELECT last_status,last_at FROM usage WHERE service=? ORDER BY last_at DESC LIMIT 1", (service,)).fetchone()
                if previous and previous[0] in {"401", "403"} and now - previous[1] < 21600:
                    blocked_until, reason = previous[1] + 21600, "アクセス制限"
            if service == "adsb.lol" and used >= ADSB_LOL_KEYLESS_DAILY_LIMIT and not os.environ.get("ADSB_LOL_API_KEY"):
                blocked_until = max(blocked_until, day_end)
                reason = "日次上限"
            if blocked_until > now:
                db.execute("INSERT OR REPLACE INTO adsb_limits VALUES (?,?,?,?,?,?)",
                           (service, day, used, next_at, blocked_until, reason))
                return blocked_until - now, reason
            if next_at > now:
                return next_at - now, "間隔調整"
            spacing = 1.3 if service == "adsb.fi" else 1.05
            db.execute("INSERT OR REPLACE INTO adsb_limits VALUES (?,?,?,?,?,?)",
                       (service, day, used + 1, now + spacing, 0, ""))
        return 0, ""
    except (OSError, sqlite3.Error, ValueError) as exc:
        _warn(exc)
        return 60, "利用枠集計待ち"


def note_adsb_response(service, response, now=None):
    if service not in ADSB_SERVICES or os.environ.get("AIRCRAFT_METRICS_DISABLED") == "1":
        return
    now = time.time() if now is None else now
    status = response.status_code
    if status not in (401, 403, 429):
        return
    if status == 429:
        retry = response.headers.get("Retry-After")
        try:
            delay = float(retry)
        except (ValueError, TypeError):
            try:
                delay = parsedate_to_datetime(retry).timestamp() - now
            except (ValueError, TypeError, OverflowError):
                delay = (int(now // 86400) + 1) * 86400 - now if service == "adsb.lol" else 60
        delay = max(60, delay)
        reason = "利用制限"
    else:
        delay, reason = 21600, "アクセス制限"
    try:
        with _connect() as db:
            db.execute("UPDATE adsb_limits SET blocked_until=MAX(blocked_until,?),reason=? WHERE service=?",
                       (now + delay, reason, service))
    except (OSError, sqlite3.Error, ValueError) as exc:
        _warn(exc)


def tracked_get(url, **kwargs):
    import requests
    service = service_for_url(url)
    delay, reason = reserve_adsb_request(service)
    if reason == "間隔調整" and delay <= 5:
        time.sleep(delay + 0.05)
        delay, reason = reserve_adsb_request(service)
    if delay > 0:
        response = requests.Response()
        response.status_code = 429
        response.url = str(url)
        response.headers["Retry-After"] = str(math.ceil(delay))
        response._content = b"Provider retry postponed locally"
        return response
    started = time.monotonic()
    status = "通信失敗"
    try:
        response = requests.get(url, **kwargs)
        status = response.status_code
        note_adsb_response(service, response)
        return response
    finally:
        record_api(service, status, time.monotonic() - started)


def usage_snapshot(now=None):
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, JST).date()
    first = min(today.replace(day=1), today - timedelta(days=6)).isoformat()
    data = {"today": today.isoformat(), "providers": [], "days": [], "events": {}, "last_events": {}}
    try:
        with _connect() as db:
            db.execute("DELETE FROM usage WHERE bucket < ?", ((today - timedelta(days=30)).isoformat(),))
            db.execute("DELETE FROM events WHERE bucket < ?", ((today - timedelta(days=30)).isoformat(),))
            rows = db.execute(
                "SELECT bucket, service, attempts, success, errors, limited, duration, last_status, last_at "
                "FROM usage WHERE bucket >= ? ORDER BY last_at",
                (first,),
            ).fetchall()
            days = {}
            providers = {}
            for bucket, service, attempts, success, errors, limited, duration, status, last_at in rows:
                day = bucket[:10]
                totals = days.setdefault(day, {"date": day, "attempts": 0, "errors": 0})
                totals["attempts"] += attempts
                totals["errors"] += errors
                provider = providers.setdefault(service, {"name": service, "attempts": 0, "month_attempts": 0, "success": 0,
                                                           "errors": 0, "limited": 0, "duration": 0})
                provider.update(last_status=status, last_at=last_at)
                if day[:7] == today.isoformat()[:7]:
                    provider["month_attempts"] += attempts
                if day == today.isoformat():
                    for key, value in (("attempts", attempts), ("success", success), ("errors", errors),
                                       ("limited", limited), ("duration", duration)):
                        provider[key] += value
            for service, blocked_until, reason in db.execute("SELECT service,blocked_until,reason FROM adsb_limits WHERE blocked_until>?", (now,)):
                if service in providers:
                    providers[service].update(retry_at=blocked_until, retry_reason=reason)
            data["providers"] = sorted(providers.values(), key=lambda item: (-item["attempts"], item["name"]))
            data["days"] = [days.get((today - timedelta(days=i)).isoformat(),
                                     {"date": (today - timedelta(days=i)).isoformat(), "attempts": 0, "errors": 0})
                            for i in range(6, -1, -1)]
            for bucket, kind, count, last_at in db.execute(
                "SELECT bucket, kind, count, last_at FROM events WHERE bucket >= ? ORDER BY last_at", (first,)
            ):
                if bucket[:10] == today.isoformat():
                    data["events"][kind] = data["events"].get(kind, 0) + count
                data["last_events"][kind] = last_at
    except (OSError, sqlite3.Error, ValueError) as exc:
        _warn(exc)
        data["error"] = "集計データを読み込めません"
    return data


def read_state(directory, name, default):
    try:
        with open(os.path.join(directory, name), encoding="utf-8") as stream:
            value = json.load(stream)
        return value if isinstance(value, type(default)) else default
    except (OSError, ValueError):
        return default


def build_admin_snapshot(directory, checks=None, arrivals=None, now=None, equipment_checks=None):
    now = time.time() if now is None else now
    destination = read_state(directory, "destination_alerts.json", {})
    equipment = read_state(directory, "equipment_alerts.json", {})
    personal = read_state(directory, "personal_specials.json", {})
    watchlist = read_state(directory, "watchlist.json", {})
    queue = read_state(directory, "personal_special_events.json", [])
    history = read_state(directory, "personal_detection_history.json", {})
    budget = destination.get("destination_arrival_budget") or destination.get("narita_arrival_budget") or {}
    today = datetime.fromtimestamp(now, JST).date().isoformat()
    check_counts = {}
    for checked_at, status, coverage in (checks or {}).values():
        name = status if now - checked_at <= 600 else "stale"
        check_counts[name] = check_counts.get(name, 0) + 1
    equipment_counts = {}
    for checked_at, status in (equipment_checks or {}).values():
        name = status if now - checked_at <= 600 else "stale"
        equipment_counts[name] = equipment_counts.get(name, 0) + 1

    def active_rule_count(store, category):
        count = 0
        for rule in store.get("rules") or []:
            if isinstance(rule.get("expires_at"), (int, float)) and rule["expires_at"] <= now:
                continue
            if rule.get("scope") == "personal":
                config = personal.get(str(rule.get("owner_id"))) or {}
                if ((config.get("category_enabled") or {}).get(category, config.get("enabled", True)) is False
                        or float(config.get("muted_until") or 0) > now):
                    continue
            elif rule.get("enabled", True) is False:
                continue
            count += 1
        return count

    active_counts = {}
    for config in personal.values():
        if not isinstance(config, dict):
            continue
        for category in ("aircraft", "region", "airport", "destination", "equipment"):
            if (config.get("category_enabled") or {}).get(category, config.get("enabled", True)) is not False:
                active_counts[category] = active_counts.get(category, 0) + 1
    try:
        heartbeat = os.path.getmtime(os.path.join(directory, "bot_heartbeat"))
    except OSError:
        heartbeat = None
    snapshot = usage_snapshot(now)
    snapshot.update({
        "generated_at": now, "heartbeat": heartbeat,
        "watchlist": len(watchlist), "users": len(personal),
        "destination_rules": len(destination.get("rules") or []),
        "equipment_rules": len(equipment.get("rules") or []),
        "active_destination_rules": active_rule_count(destination, "destination"),
        "active_equipment_rules": active_rule_count(equipment, "equipment"),
        "enabled_categories": active_counts,
        "destination_checks": check_counts,
        "equipment_checks": equipment_counts,
        "pending_dms": len(queue),
        "pending_retries": sum(bool(item.get("retry_count")) for item in queue if isinstance(item, dict)),
        "history_entries": sum(len(items) for items in history.values() if isinstance(items, list)),
        "arrival_budget": {"used": int(budget.get("count") or 0) if budget.get("date") == today else 0,
                           "limit": 4, "date": today},
        "arrival_snapshots": [{"airport": code, "source": provider, "fetched_at": item.get("fetched_at"),
                               "rows": len(item.get("rows") or []), "partial": bool(item.get("partial"))}
                              for source, provider in (("arrival_snapshots", "AeroDataBox"), ("airlabs_arrival_snapshots", "AirLabs"))
                              for code, item in (destination.get(source) or {}).items() if isinstance(item, dict)],
        "arrivals": list(arrivals or [])[:50],
        "latest_sync": read_state(directory, "watchlist_fetch_health.json", {}),
    })
    # 同期状態ファイル内の詳細エラーにはURL等が含まれ得るため、外部へは送らない。
    snapshot["latest_sync"] = {key: value for key, value in snapshot["latest_sync"].items()
                               if key in {"last_success_at", "last_failure_at", "consecutive_failures"}
                               and isinstance(value, (int, float))}
    sync = read_state(directory, "watchlist_sync_status.json", {})
    snapshot["watchlist_sync"] = {key: value for key, value in sync.items()
                                   if key in {"in_sync", "last_success_at", "local_count", "remote_count", "updated_at"}
                                   and isinstance(value, (int, float, bool))}
    for key in ("last_success_at", "updated_at"):
        if isinstance(sync.get(key), str):
            try:
                snapshot["watchlist_sync"][key] = datetime.fromisoformat(sync[key]).timestamp()
            except ValueError:
                pass
    return snapshot
