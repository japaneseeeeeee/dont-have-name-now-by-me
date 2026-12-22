import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord_bot


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeContext:
    def __init__(self, user_id=123):
        self.guild = None
        self.author = SimpleNamespace(id=user_id)
        self.messages = []

    async def send(self, message, **kwargs):
        self.messages.append(message)

    def typing(self):
        return _Typing()


class PersonalCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = {}
        self.ctx = FakeContext()
        self.load_patch = patch.object(
            discord_bot, "load_locked_json", side_effect=lambda path, default: self.store
        )
        self.save_patch = patch.object(
            discord_bot, "save_locked_json", side_effect=self._save
        )
        self.load_patch.start()
        self.save_patch.start()

    def tearDown(self):
        self.load_patch.stop()
        self.save_patch.stop()

    def _save(self, path, value):
        self.store = value

    def test_bulk_input_accepts_spaces_commas_and_newlines(self):
        self.assertEqual(
            discord_bot.split_bulk_values("JA001, ja002\nJA003、JA001"),
            ["JA001", "ja002", "JA003"],
        )

    async def test_normal_watch_add_list_and_remove(self):
        resolved = Mock(return_value=("abc123", "JA0001", "B77W"))
        with patch.object(discord_bot, "resolve_personal_aircraft", resolved):
            await discord_bot.my_watch_add.callback(self.ctx, "JA0001")
        entry = self.store["123"]["aircraft"]["abc123"]
        self.assertEqual(entry["priority"], "NORMAL")
        await discord_bot.my_watch_list.callback(self.ctx)
        self.assertIn("JA0001", self.ctx.messages[-1])
        await discord_bot.my_watch_remove.callback(self.ctx, "JA0001")
        self.assertEqual(self.store["123"]["aircraft"], {})

    async def test_special_add_keeps_special_priority(self):
        with patch.object(
            discord_bot, "resolve_personal_aircraft", return_value=("abc123", "JA0001", "B77W")
        ):
            await discord_bot.my_special_add.callback(self.ctx, "JA0001")
        self.assertEqual(self.store["123"]["aircraft"]["abc123"]["priority"], "SPECIAL")

    async def test_region_command_sets_and_clears_regions(self):
        await discord_bot.my_watch_regions.callback(self.ctx, "関東", "中部")
        self.assertEqual(self.store["123"]["regions"], ["kanto", "chubu"])
        await discord_bot.my_watch_regions.callback(self.ctx, "all")
        self.assertEqual(self.store["123"]["regions"], [])

    async def test_quiet_hours_command_sets_and_clears_period(self):
        await discord_bot.my_watch_quiet.callback(self.ctx, "23:00", "07:00")
        self.assertEqual(self.store["123"]["quiet_hours"], {"start": "23:00", "end": "07:00"})
        await discord_bot.my_watch_quiet.callback(self.ctx, "off")
        self.assertNotIn("quiet_hours", self.store["123"])

    async def test_filter_commands_set_show_and_reset(self):
        await discord_bot.my_watch_filter.callback(self.ctx, "status", "airborne")
        await discord_bot.my_watch_filter.callback(self.ctx, "airline", "ANA", "JAL")
        await discord_bot.my_watch_filter.callback(self.ctx, "type", "B77W", "A359")
        filters = self.store["123"]["filters"]
        self.assertEqual(filters["status"], "airborne")
        self.assertEqual(filters["airlines"], ["ANA", "JAL"])
        self.assertEqual(filters["types"], ["B77W", "A359"])
        await discord_bot.my_watch_filter.callback(self.ctx, "show")
        self.assertIn("ANA, JAL", self.ctx.messages[-1])
        await discord_bot.my_watch_filter.callback(self.ctx, "reset")
        self.assertNotIn("filters", self.store["123"])

    async def test_legacy_global_settings_command_points_to_item_controls(self):
        await discord_bot.my_special_settings.callback(self.ctx, "off")
        self.assertEqual(self.store, {})
        self.assertIn("全体ON/OFFは廃止", self.ctx.messages[-1])

    def test_personal_category_status_preserves_legacy_setting(self):
        disabled = {"enabled": False}
        self.assertFalse(discord_bot.personal_category_enabled(disabled, "aircraft"))
        disabled["category_enabled"] = {"aircraft": True}
        self.assertTrue(discord_bot.personal_category_enabled(disabled, "aircraft"))

    def test_category_toggle_only_changes_selected_notification_function(self):
        self.store = {"123": {"enabled": False, "aircraft": {}}}
        self.assertTrue(discord_bot.toggle_personal_category(123, "aircraft"))
        config = self.store["123"]
        self.assertTrue(discord_bot.personal_category_enabled(config, "aircraft"))
        self.assertFalse(discord_bot.personal_category_enabled(config, "region"))

    def test_personal_alert_buttons_have_worker_routable_ids(self):
        view = discord_bot.PersonalAlertView(123, "87C003")
        custom_ids = {item.label: item.custom_id for item in view.children if item.custom_id}
        self.assertEqual(
            custom_ids["この機体の通知を停止"],
            "personal_alert|stop|123|87c003|",
        )
        self.assertEqual(
            custom_ids["1時間休止"],
            "personal_alert|mute|123|1h",
        )
        self.assertEqual(custom_ids["6時間休止"], "personal_alert|mute|123|6h")
        self.assertEqual(
            custom_ids["翌朝7時まで休止"], "personal_alert|mute|123|morning"
        )
        self.assertEqual(custom_ids["24時間休止"], "personal_alert|mute|123|24h")

        region_view = discord_bot.PersonalAlertView(123, "87C003", region="kyushu")
        region_ids = {item.label: item.custom_id for item in region_view.children if item.custom_id}
        self.assertEqual(
            region_ids["九州の地方通知を停止"],
            "personal_alert|stop|123|87c003||kyushu",
        )

    def test_personal_control_panel_has_clear_grouped_buttons(self):
        view = discord_bot.PersonalControlPanelView()
        buttons = {item.label: item.custom_id for item in view.children if item.custom_id}
        self.assertEqual(buttons["個人通知を設定"], "personal_panel:notifications")
        self.assertEqual(buttons["登録・状態"], "personal_panel:overview")
        self.assertEqual(buttons["履歴・ヘルプ"], "personal_panel:support")
        self.assertEqual(buttons["その他"], "personal_panel:manage")
        self.assertEqual(len(buttons), 4)

    def test_personal_detection_history_is_formatted_newest_first(self):
        self.store = {"123": [
            {"detected_at": 100, "label": "JA0001", "region": "関東", "callsign": "ANA1"},
            {"detected_at": 200, "label": "JA0002", "region": "九州", "flight": "NH2", "origin": "FUK", "destination": "HND"},
        ]}
        result = discord_bot.format_personal_detection_history(123)
        self.assertLess(result.index("JA0002"), result.index("JA0001"))
        self.assertIn("FUK→HND", result)

    def test_destination_eta_requires_heading_toward_destination(self):
        aircraft = {"lat": 35.0, "lon": 139.0, "gs": 400, "track": 90}
        route = {"destination": {"latitude": 35.0, "longitude": 140.0}}
        minutes = discord_bot._destination_eta_minutes(aircraft, route)
        self.assertIsNotNone(minutes)
        self.assertGreater(minutes, 0)
        aircraft["track"] = 270
        self.assertIsNone(discord_bot._destination_eta_minutes(aircraft, route))

    def test_recovery_gap_is_recorded_only_after_five_minutes(self):
        self.assertIsNone(discord_bot.build_recovery_pending(1000, 1299, 300))
        pending = discord_bot.build_recovery_pending(1000, 1300, 300)
        self.assertEqual(pending["duration_seconds"], 300)
        self.assertEqual(pending["reason"], "heartbeat_gap")

    def test_general_menu_keeps_refresh_button_visible(self):
        view = discord_bot.GeneralMenuView()
        buttons = {item.label: item.custom_id for item in view.children if item.custom_id}
        self.assertEqual(buttons["検索・運航情報"], "menu|category-search")
        self.assertEqual(buttons["登録・一覧"], "menu|category-watchlist")
        self.assertEqual(buttons["ヘルプ"], "menu|category-other")
        self.assertEqual(buttons["最新位置へ移動"], "menu|refresh")
        self.assertEqual(buttons["管理者専用の設定"], "menu|admin")
        self.assertEqual(buttons["管理サイトを開く"], "admin|status")
        self.assertEqual(len(buttons), 6)
        self.assertEqual([button.label for button in view.children if button.row == 1],
                         ["管理者専用の設定", "管理サイトを開く"])

    def test_personal_region_aliases_and_rule_count(self):
        self.assertEqual(discord_bot.normalize_personal_region("九州"), "kyushu")
        self.assertEqual(discord_bot.normalize_personal_region("Kansai"), "kinki")
        config = {"region_alerts": {
            "abc123": {"regions": ["kyushu", "kanto"]},
            "def456": {"regions": ["hokkaido"]},
        }}
        self.assertEqual(discord_bot.personal_region_rule_count(config), 3)

    def test_personal_alert_stop_removes_only_selected_region_rule(self):
        self.store = {"123": {
            "aircraft": {"87c003": {"label": "80-1112"}},
            "region_alerts": {
                "87c003": {"label": "80-1112", "regions": ["kyushu", "kanto"]},
            },
        }}
        result = discord_bot.apply_personal_alert_action(
            123, "alert_stop", "87c003", region="kyushu",
        )
        self.assertIn("九州の地方通知を停止", result)
        self.assertEqual(self.store["123"]["region_alerts"]["87c003"]["regions"], ["kanto"])
        self.assertIn("87c003", self.store["123"]["aircraft"])

    def test_personal_alert_bridge_actions_update_settings(self):
        self.store = {
            "123": {
                "aircraft": {"87c003": {"label": "80-1112"}},
                "airports": {"CTS": {"radius_km": 50}},
            }
        }
        result = discord_bot.apply_personal_alert_action(123, "alert_stop", "87c003")
        self.assertIn("停止しました", result)
        self.assertEqual(self.store["123"]["aircraft"], {})
        result = discord_bot.apply_personal_alert_action(123, "alert_mute")
        self.assertIn("24時間休止", result)
        self.assertGreater(self.store["123"]["muted_until"], 0)

    def test_personal_alert_queue_marker_is_parsed(self):
        queued = discord_bot.parse_personal_alert_bridge(
            "⏳ 通知設定の変更を受け付けました。\n"
            "||__PERSONAL_ALERT__|123|alert_stop|456789|87c003|CTS||"
        )
        self.assertEqual(queued["user_id"], 123)
        self.assertEqual(queued["operation"], "alert_stop")
        self.assertEqual(queued["action_id"], "456789")
        self.assertEqual(queued["args"], ["87c003", "CTS"])

    def test_mute_replay_keeps_the_same_deadline(self):
        self.store = {"123": {"aircraft": {}}}
        clicked_at = 1_700_000_000
        action_id = str(((clicked_at * 1000) - 1420070400000) << 22)
        discord_bot.apply_personal_alert_action(123, "alert_mute", action_id=action_id)
        first_deadline = self.store["123"]["muted_until"]
        discord_bot.apply_personal_alert_action(123, "alert_mute", action_id=action_id)
        self.assertEqual(self.store["123"]["muted_until"], first_deadline)
        self.assertEqual(first_deadline, clicked_at + 24 * 3600)

    def test_all_personal_mute_durations(self):
        clicked_at = 1_700_000_000
        action_id = str(((clicked_at * 1000) - 1420070400000) << 22)
        for duration, seconds, text in (
            ("1h", 3600, "1時間"),
            ("6h", 6 * 3600, "6時間"),
            ("24h", 24 * 3600, "24時間"),
        ):
            result = discord_bot.apply_personal_alert_action(
                123, "alert_mute", duration, action_id=action_id
            )
            self.assertEqual(self.store["123"]["muted_until"], clicked_at + seconds)
            self.assertIn(text, result)

    def test_mute_until_next_morning_uses_japan_time(self):
        jst = timezone(timedelta(hours=9))
        clicked = datetime(2026, 10, 6, 20, 0, tzinfo=jst).timestamp()
        deadline, label = discord_bot.personal_mute_deadline("morning", clicked)
        self.assertEqual(
            datetime.fromtimestamp(deadline, tz=jst),
            datetime(2026, 10, 7, 7, 0, tzinfo=jst),
        )
        self.assertEqual(label, "翌朝7時まで")

    async def test_flight_command_explains_adsb_outage(self):
        with patch.object(
            discord_bot, "find_live_aircraft", side_effect=discord_bot.AdsbUnavailableError
        ):
            await discord_bot.flight_lookup.callback(self.ctx, query="JL123")
        self.assertIn("現在一時的に利用できません", self.ctx.messages[-1])

    async def test_destination_dispatch_survives_adsb_outage(self):
        with (
            patch.object(
                discord_bot,
                "_destination_alert_dispatch_once",
                AsyncMock(side_effect=discord_bot.AdsbUnavailableError("temporary outage")),
            ) as dispatch,
            patch.object(discord_bot.logger, "warning") as warning,
        ):
            await discord_bot.destination_alert_dispatch.coro()
        dispatch.assert_awaited_once()
        warning.assert_called_once()

    def test_destination_callsign_rejects_provider_conflict(self):
        self.assertEqual(
            discord_bot.choose_destination_callsign(
                "CAL104", {"provider-a": "CAL104", "provider-b": "CAL105"}
            ),
            "",
        )
        self.assertEqual(
            discord_bot.choose_destination_callsign(
                "", {"provider-a": "CAL104", "provider-b": "CAL104"}
            ),
            "CAL104",
        )

    def test_destination_route_rejects_wrong_direction(self):
        route = {
            "origin": {"latitude": 25.0797, "longitude": 121.2342},
            "destination": {"latitude": 35.7720, "longitude": 140.3929},
        }
        aircraft = {
            "lat": 30.0,
            "lon": 130.0,
            "alt_baro": 35000,
            "baro_rate": 0,
            "track": 240,
        }
        self.assertFalse(discord_bot.destination_route_matches_position(aircraft, route))
        aircraft["track"] = 55
        self.assertTrue(discord_bot.destination_route_matches_position(aircraft, route))

    async def test_destination_dispatch_sends_only_after_two_valid_checks(self):
        store = {
            "next_id": 2,
            "rules": [{
                "id": 1,
                "registration": "B-18007",
                "icao24": "899020",
                "type": "Boeing 777-300ER",
                "destination": "NRT",
                "owner_id": "123",
                "scope": "personal",
            }],
            "notified": {},
        }
        settings = {"123": {"category_enabled": {"destination": True}}}
        aircraft = {
            "hex": "899020",
            "r": "B-18007",
            "flight": "CAL104",
            "lat": 30.0,
            "lon": 130.0,
            "alt_baro": 35000,
            "baro_rate": 0,
            "track": 55,
            "gs": 450,
        }
        route = {
            "origin": {
                "iata_code": "TPE", "latitude": 25.0797, "longitude": 121.2342,
            },
            "destination": {
                "iata_code": "NRT", "icao_code": "RJAA",
                "latitude": 35.7720, "longitude": 140.3929,
            },
            "flight_iata": "CI104",
        }
        recipient = AsyncMock()
        board = [{
            "number": "CI104", "callSign": "CAL104", "status": "EnRoute",
            "aircraft": {"reg": "B-18007", "modeS": "899020"},
            "departure": {"airport": {"iata": "TPE"}},
            "arrival": {"scheduledTime": {"utc": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()}},
        }]

        def load(path, default):
            return store if path == discord_bot.DESTINATION_ALERTS_PATH else settings

        with (
            patch.object(discord_bot, "load_locked_json", side_effect=load),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", return_value=[aircraft]),
            patch.object(discord_bot, "fetch_route", return_value=route),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=board)),
            patch.object(
                discord_bot,
                "fetch_destination_callsign_evidence",
                return_value={"provider-a": "CAL104", "provider-b": "CAL104"},
            ),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_not_awaited()
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
        self.assertEqual(len(store["notified"]), 1)
        self.assertEqual(store.get("pending"), {})

    async def test_wgn9804_recovery_from_opensky_with_unknown_origin(self):
        now = datetime(2026, 12, 21, 4, 33, tzinfo=timezone.utc).timestamp()
        actual = datetime(2026, 12, 21, 3, 55, tzinfo=timezone.utc)
        store = discord_bot.empty_destination_store()
        settings = {"123": {"enabled": False, "category_enabled": {"destination": True}}}
        context = {"aaf256": {
            "callsign": "WGN9804", "callsign_abrupt": False,
            "latitude": 35.7424, "longitude": 140.3914, "altitude": 0,
            "track": 329.25, "on_ground": False, "last_contact": actual.timestamp() + 32,
        }}
        arrival = {
            "number": "KD 9804", "callSign": "WGN9804", "status": "Arrived",
            "aircraft": {"reg": "N804SN", "modeS": "AAF256"},
            "departure": {"airport": {"name": "Unknown"}},
            "arrival": {"runwayTime": {"utc": actual.isoformat()},
                        "scheduledTime": {"utc": actual.isoformat()}},
        }
        airport = discord_bot.resolve_destination_airport("NRT")
        recipient = AsyncMock()

        def load(path, default):
            return {
                discord_bot.DESTINATION_ALERTS_PATH: store,
                discord_bot.PERSONAL_SPECIALS_PATH: settings,
                discord_bot.FLIGHT_CONTEXT_STATE_PATH: context,
            }.get(path, default)

        with (
            patch.object(discord_bot, "load_locked_json", side_effect=load),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", side_effect=discord_bot.AdsbUnavailableError),
            patch.object(discord_bot, "fetch_destination_area_aircraft", return_value=[]),
            patch.object(discord_bot, "monitor_aircraft_metadata", return_value={
                "aaf256": ("N804SN", "MD11", "MD-11"),
            }),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=[arrival])),
            patch.object(discord_bot.time, "time", return_value=now),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            discord_bot.create_personal_fleet_destination_rule(123, "KD", "MD-11", "NRT")
            rule = store["rules"][0]
            candidate = discord_bot.monitor_destination_candidates([rule], now)["aaf256"][0]
            for wrong in (
                {**arrival, "aircraft": {"reg": "N999SN"}},
                {**arrival, "aircraft": {}},
                {**arrival, "status": "Diverted"},
            ):
                self.assertIsNone(discord_bot.match_scheduled_arrival(
                    [wrong], candidate, "WGN9804", discord_bot.IATA_TO_ICAO,
                    airport=airport, now=now, eta_minutes=0, arrived=True,
                ))
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            embed = recipient.send.await_args.kwargs["embed"]
            self.assertIn("到着しました", embed.title)
            self.assertIn("出発地不明", embed.description)
            self.assertIn("実際の到着（確認）", [field.name for field in embed.fields])
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
        self.assertEqual(len(store["notified"]), 1)

    def test_fleet_destination_registration_normalizes_codes_and_deduplicates(self):
        store = discord_bot.empty_destination_store()
        with patch.object(discord_bot, "load_locked_json", return_value=store):
            result = discord_bot.create_personal_fleet_destination_rule(123, "FedEx", "MD-11", "NRT")
            self.assertIn("`FDX` ＋ `MD11`", result)
            result = discord_bot.create_personal_fleet_destination_rule(123, "FX", "MD11F", "NRT")
            self.assertIn("登録済み", result)
            self.assertEqual(len(store["rules"]), 1)
            self.assertEqual(store["rules"][0]["scope"], "personal")
            self.assertEqual(store["rules"][0]["icao24"], "")
            self.assertEqual(discord_bot.normalize_destination_type("773"), "B773")
            self.assertEqual(discord_bot.normalize_destination_type("77W"), "B77W")

    def test_western_global_destination_accepts_iata_icao_and_name(self):
        store = discord_bot.empty_destination_store()
        with patch.object(discord_bot, "load_locked_json", return_value=store):
            result = discord_bot.create_personal_fleet_destination_rule(123, "Kd", "MD-11", "Nrt")
            self.assertIn("`WGN` ＋ `MD11` → `NRT`", result)
            for airline in ("Wgn", "Western Global Airlines"):
                result = discord_bot.create_personal_fleet_destination_rule(123, airline, "MD11", "NRT")
                self.assertIn("登録済み", result)
            result = discord_bot.create_personal_fleet_destination_rule(123, "ZZ", "MD-11", "NRT")
            self.assertIn("IATAコード `ZZ` は未対応", result)
            self.assertEqual(len(store["rules"]), 1)
            self.assertEqual(store["rules"][0]["airline"], "WGN")
            self.assertEqual(discord_bot.callsign_candidates("KD123"), ["WGN123", "KD123"])

    async def test_fleet_destination_uses_airport_fallback_and_notifies_only_for_match(self):
        store = discord_bot.empty_destination_store()
        route = {
            "origin": {"iata_code": "TPE", "latitude": 25.0797, "longitude": 121.2342},
            "destination": {
                "iata_code": "NRT", "icao_code": "RJAA",
                "latitude": 35.7720, "longitude": 140.3929,
            },
        }
        fedex = {
            "hex": "abc123", "r": "N123FE", "flight": "FDX101", "t": "MD11",
            "lat": 33, "lon": 136, "alt_baro": 27000, "baro_rate": -400, "track": 55, "gs": 450,
        }
        board = [{
            "number": "FX101", "callSign": "FDX101", "status": "EnRoute",
            "aircraft": {"reg": "N123FE", "modeS": "abc123", "model": "MD-11"},
            "departure": {"airport": {"iata": "TPE"}},
            "arrival": {"scheduledTime": {"utc": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}},
        }]
        def load(path, default):
            return store if path == discord_bot.DESTINATION_ALERTS_PATH else {}

        with (
            patch.object(discord_bot, "load_locked_json", side_effect=load),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", return_value=[
                {**fedex, "hex": "abc124", "flight": "UPS101"},
            ]),
            patch.object(discord_bot, "fetch_destination_area_aircraft", return_value=[
                fedex,
                {**fedex, "hex": "abc124", "flight": "UPS101"},
                {**fedex, "hex": "abc125", "flight": "FDX102", "t": "B77L"},
                {**fedex, "hex": "abc126", "flight": "FDX103", "alt_baro": "ground"},
                {**fedex, "hex": "abc127", "flight": "FDX104"},
            ]) as fetch_area,
            patch.object(discord_bot, "fetch_route", side_effect=lambda value: route if value == "FDX101" else {
                **route, "destination": {**route["destination"], "iata_code": "HND", "icao_code": "RJTT"},
            }) as fetch_route,
            patch.object(discord_bot, "fetch_destination_callsign_evidence", return_value={}),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=board)),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=AsyncMock())) as fetch_user,
        ):
            discord_bot.create_personal_fleet_destination_rule(123, "FedEx", "MD-11", "RJAA")
            rule = store["rules"][0]
            await discord_bot._destination_alert_dispatch_once()
            fetch_user.assert_not_awaited()
            self.assertIn("再確認中（到着予定と実機を確認）", discord_bot.format_personal_destination_rule(rule, True))
            await discord_bot._destination_alert_dispatch_once()
            fetch_user.assert_awaited_once_with(123)
            self.assertIn("DM送信済み", discord_bot.format_personal_destination_rule(rule, True))
            dm = fetch_user.return_value.send
            dm.assert_awaited_once()
            embed = dm.await_args.kwargs["embed"]
            self.assertIn("RJAA", embed.title)
            self.assertIn("`N123FE`", [field.value for field in embed.fields])
            await discord_bot._destination_alert_dispatch_once()
            dm.assert_awaited_once()
        fetch_area.assert_called_with(35.7720, 140.3929)
        self.assertEqual({call.args[0] for call in fetch_route.call_args_list}, {"FDX101", "FDX104"})

    async def test_registration_destination_displays_fallback_and_unavailable_states(self):
        store = discord_bot.empty_destination_store()
        rule, _ = discord_bot.add_destination_rule(
            store, registration="B-18007", icao24="899020", aircraft_type="B77W",
            destination="NRT", owner_id=123, scope="personal",
        )
        aircraft = {"hex": "899020", "lat": 35.0, "lon": 140.0, "flight": "CAL104", "alt_baro": 12000}
        def load(path, default):
            return store if path == discord_bot.DESTINATION_ALERTS_PATH else {}

        with (
            patch.object(discord_bot, "load_locked_json", side_effect=load),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", side_effect=discord_bot.AdsbUnavailableError),
            patch.object(discord_bot, "fetch_destination_area_aircraft", return_value=[]) as nearby,
            patch.object(discord_bot, "fetch_route", return_value=None),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock()) as fetch_user,
        ):
            await discord_bot._destination_alert_dispatch_once()
            self.assertIn("該当機なし（空港周辺のみ）", discord_bot.format_personal_destination_rule(rule, True))
            nearby.return_value = [aircraft]
            await discord_bot._destination_alert_dispatch_once()
            self.assertIn("行き先未確認（空港周辺のみ）", discord_bot.format_personal_destination_rule(rule, True))
            nearby.side_effect = discord_bot.requests.RequestException("unavailable")
            await discord_bot._destination_alert_dispatch_once()
            self.assertIn("位置データ取得失敗", discord_bot.format_personal_destination_rule(rule, True))
            fetch_user.assert_not_awaited()

    async def test_kansai_arrival_board_confirms_a_live_unscheduled_cargo_flight(self):
        store = discord_bot.empty_destination_store()
        now = datetime(2026, 12, 1, 14, 42, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("RJBB")
        plane = {
            "hex": "abc123", "r": "N123KD", "flight": "WGN4870", "t": "MD11",
            "lat": 34.1, "lon": 132.9, "track": 80, "gs": 350, "alt_baro": 15000,
        }
        arrival = {
            "number": "KD 4870", "status": "EnRoute",
            "aircraft": {"reg": "N-123KD"},
            "departure": {"airport": {"iata": "ICN", "icao": "RKSI"}},
            "arrival": {"airport": {"iata": "KIX"}, "revisedTime": {"local": "2026-12-02T00:07:00"}},
        }

        def load(path, default):
            return store if path == discord_bot.DESTINATION_ALERTS_PATH else {}

        recipient = AsyncMock()
        with (
            patch.object(discord_bot, "load_locked_json", side_effect=load),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", return_value=[plane]),
            patch.object(discord_bot, "fetch_destination_area_aircraft", return_value=[]),
            patch.object(discord_bot, "fetch_route", return_value=None),
            patch.object(discord_bot, "fetch_destination_callsign_evidence", return_value={}),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=[arrival])) as board,
            patch.object(discord_bot.time, "time", return_value=now),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            discord_bot.create_personal_fleet_destination_rule(123, "KD", "MD-11", "RJBB")
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_not_awaited()
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            self.assertIn("到着予定（AeroDataBox）", [field.name for field in recipient.send.await_args.kwargs["embed"].fields])
            board.assert_awaited_with(airport, now)

        for bad in (
            {**arrival, "status": "Cancelled"},
            {**arrival, "status": "Diverted"},
            {**arrival, "aircraft": {"reg": "N999KD"}},
            {**arrival, "callSign": "WGN999"},
            {**arrival, "arrival": {**arrival["arrival"], "airport": {"icao": "RJTT"}}},
            {**arrival, "arrival": {"scheduledTime": {"local": "2026-12-01T00:07:00"}}},
        ):
            self.assertIsNone(discord_bot.match_scheduled_arrival(
                [bad], plane, plane["flight"], discord_bot.IATA_TO_ICAO, airport=airport, now=now, eta_minutes=25,
            ))
        ambiguous = {**arrival, "departure": {"airport": {"iata": "ANC"}}}
        self.assertIsNone(discord_bot.match_scheduled_arrival(
            [arrival, ambiguous], plane, plane["flight"], discord_bot.IATA_TO_ICAO, airport=airport, now=now, eta_minutes=25,
        ))

    async def test_arrival_board_shares_daily_budget_and_caches_by_airport(self):
        now = datetime(2026, 12, 1, 1, tzinfo=timezone.utc).timestamp()
        store = {"narita_arrival_budget": {"date": "2026-12-01", "count": 2}}
        nrt = discord_bot.resolve_destination_airport("NRT")
        kix = discord_bot.resolve_destination_airport("KIX")
        rjbb = discord_bot.resolve_destination_airport("RJBB")
        self.assertEqual(kix, rjbb)
        with (
            patch.object(discord_bot, "TOKEN", "test-token"),
            patch.object(discord_bot, "_destination_arrivals_cache", {}),
            patch.object(discord_bot, "load_locked_json", return_value=store),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "fetch_destination_arrivals", side_effect=lambda code: [{"airport": code}]) as fetch,
            patch.object(discord_bot, "get_airlabs_destination_arrivals", AsyncMock(return_value=[])),
        ):
            self.assertEqual(await discord_bot.get_destination_arrivals(nrt, now), [{"airport": "NRT"}])
            self.assertEqual(await discord_bot.get_destination_arrivals(kix, now), [{"airport": "KIX"}])
            self.assertEqual(await discord_bot.get_destination_arrivals(rjbb, now + 30), [{"airport": "KIX"}])
            self.assertEqual(await discord_bot.get_destination_arrivals(nrt, now + 3601), [{"airport": "NRT"}])
            # 再起動してインメモリキャッシュが消えても当日の保存データを使う。
            discord_bot._destination_arrivals_cache.clear()
            self.assertEqual(await discord_bot.get_destination_arrivals(nrt, now + 7200), [{"airport": "NRT"}])
            self.assertEqual([call.args for call in fetch.call_args_list], [("NRT",), ("KIX",)])
            self.assertNotIn("narita_arrival_budget", store)
            self.assertEqual(store["destination_arrival_budget"]["count"], 4)

    async def test_airlabs_fallback_uses_separate_cache_after_adb_limit(self):
        now = datetime(2026, 12, 22, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("NRT")
        primary = {"number": "OZ106"}
        secondary = {"number": "KD9804", "_arrival_provider": "AirLabs"}
        self.store = {"destination_arrival_budget": {"date": "2026-12-22", "count": 4},
                      "arrival_snapshots": {"RJAA": {"fetched_at": now - 7200, "rows": [primary]}}}
        with (
            patch.object(discord_bot, "TOKEN", "test-token"),
            patch.object(discord_bot, "_destination_arrivals_cache", {}),
            patch.object(discord_bot, "_airlabs_arrivals_cache", {}),
            patch.object(discord_bot, "fetch_destination_arrivals") as adb,
            patch.object(discord_bot, "fetch_airlabs_destination_arrivals", return_value={
                "arrivals": [secondary], "source": "AirLabs", "fetched_at": now,
            }) as airlabs,
        ):
            self.assertEqual(await discord_bot.get_destination_arrivals(airport, now), [primary, secondary])
            self.assertEqual(await discord_bot.get_destination_arrivals(airport, now + 30), [primary, secondary])
            adb.assert_not_called()
            airlabs.assert_called_once_with("NRT")
        self.assertEqual(self.store["destination_arrival_budget"]["count"], 4)
        self.assertEqual(self.store["arrival_snapshots"]["RJAA"]["rows"], [primary])
        self.assertEqual(self.store["airlabs_arrival_snapshots"]["RJAA"]["rows"], [secondary])

    async def test_airlabs_filters_are_independently_cached_and_available_to_destination_matcher(self):
        now = datetime(2026, 12, 22, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("NRT")
        row = {"number": "KD9804", "_arrival_provider": "AirLabs"}
        with (
            patch.object(discord_bot, "_airlabs_arrivals_cache", {}),
            patch.object(discord_bot, "fetch_airlabs_destination_arrivals", return_value={
                "arrivals": [row], "source": "AirLabs", "fetched_at": now,
            }) as fetch,
        ):
            self.assertEqual(await discord_bot.get_airlabs_destination_arrivals(airport, now, airline="WGN"), [row])
            self.assertEqual(await discord_bot.get_airlabs_destination_arrivals(airport, now + 60, flight="WGN9804"), [row])
            self.assertEqual(await discord_bot.get_airlabs_destination_arrivals(airport, now + 120, airline="WGN"), [row])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(discord_bot.saved_airlabs_rows(self.store, "RJAA", now + 120), [row])
        self.assertIn("RJAA|airline:WGN", self.store["airlabs_arrival_snapshots"])
        self.assertIn("RJAA|flight:WGN9804", self.store["airlabs_arrival_snapshots"])

    async def test_airlabs_fallback_after_aerodatabox_error(self):
        now = datetime(2026, 12, 22, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("KIX")
        row = {"number": "KD9804", "_arrival_provider": "AirLabs"}
        with (
            patch.object(discord_bot, "TOKEN", "test-token"),
            patch.object(discord_bot, "_destination_arrivals_cache", {}),
            patch.object(discord_bot, "_airlabs_arrivals_cache", {}),
            patch.object(discord_bot, "fetch_destination_arrivals", side_effect=discord_bot.requests.RequestException()),
            patch.object(discord_bot, "fetch_airlabs_destination_arrivals", return_value={
                "arrivals": [row], "source": "AirLabs", "fetched_at": now,
            }) as airlabs,
        ):
            self.assertEqual(await discord_bot.get_destination_arrivals(airport, now), [row])
            airlabs.assert_called_once_with("KIX")
        self.assertEqual(self.store["destination_arrival_budget"]["count"], 1)
        self.assertEqual(self.store["airlabs_arrival_snapshots"]["RJBB"]["rows"], [row])

    def test_airlabs_no_aircraft_info_does_not_override_existing_adb_aircraft_mismatch(self):
        now = datetime(2026, 12, 22, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("NRT")
        airlabs_row = {"number": "KD9804", "status": "Unknown", "_arrival_provider": "AirLabs",
                       "departure": {"airport": {"iata": "ICN"}},
                       "arrival": {"airport": {"iata": "NRT"}, "scheduledTime": {"local": "2026-12-22T11:00"}}}
        wrong_aircraft = {**airlabs_row, "_arrival_provider": "AeroDataBox", "aircraft": {"reg": "N805SN"}}
        aircraft = {"r": "N804SN", "hex": "aaf256"}
        def match(rows):
            return discord_bot.match_scheduled_arrival(rows, aircraft, "WGN9804", discord_bot.IATA_TO_ICAO,
                                                       airport=airport, now=now, eta_minutes=60)
        self.assertEqual(match([airlabs_row])["arrival_provider"], "AirLabs")
        self.assertIsNone(match([wrong_aircraft, airlabs_row]))
        self.assertEqual(match([{**wrong_aircraft, "aircraft": {"reg": "N804SN"}}, airlabs_row])["arrival_provider"], "AeroDataBox")

    def test_airport_directory_resolves_an_airport_outside_the_local_set(self):
        csv_data = (
            "type,iata_code,icao_code,name,latitude_deg,longitude_deg,iso_country\n"
            "large_airport,ICN,RKSI,Incheon,37.469,126.451,KR\n"
        ).encode()
        with (
            patch.object(discord_bot, "_destination_airport_cache", (0, {})),
            patch.object(discord_bot.requests, "get", return_value=Mock(content=csv_data)) as fetch,
        ):
            airport = discord_bot.resolve_destination_airport("ICN")
            self.assertEqual(airport["country"], "KR")
            self.assertEqual(airport, discord_bot.resolve_destination_airport("RKSI"))
            fetch.assert_called_once()

    async def test_equipment_dispatch_survives_unexpected_error(self):
        with (
            patch.object(
                discord_bot,
                "_equipment_alert_dispatch_once",
                AsyncMock(side_effect=RuntimeError("temporary failure")),
            ) as dispatch,
            patch.object(discord_bot.logger, "exception") as logged,
        ):
            await discord_bot.equipment_alert_dispatch.coro()
        dispatch.assert_awaited_once()
        logged.assert_called_once()

    async def test_equipment_dispatch_keeps_checking_rules_after_failed_lookup(self):
        store = {"rules": [
            {"id": 1, "owner_id": "123", "scope": "personal", "flight": "KD9804", "equipment": "MD11"},
            {"id": 2, "owner_id": "123", "scope": "personal", "flight": "KE703", "equipment": "747-8"},
        ], "notified": {}}
        plane = {"hex": "abc123", "flight": "KAL703", "t": "B748", "lat": 35.0, "lon": 139.5,
                 "alt_baro": 12000, "seen_pos": 2}
        recipient = AsyncMock()
        with (
            patch.object(discord_bot, "load_locked_json", side_effect=lambda path, default: store if path == discord_bot.EQUIPMENT_ALERTS_PATH else {}),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "find_live_aircraft", side_effect=[discord_bot.AdsbUnavailableError(), []]),
            patch.object(discord_bot, "monitor_equipment_candidates", return_value={"KAL703": [plane]}),
            patch.object(discord_bot, "fetch_route", return_value=None),
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            await discord_bot._equipment_alert_dispatch_once()
        recipient.send.assert_awaited_once()
        self.assertEqual(len(store["notified"]), 1)
        self.assertEqual(discord_bot._equipment_rule_checks[1][1], "data_failed")
        self.assertEqual(discord_bot._equipment_rule_checks[2][1], "sent")

    async def test_equipment_notifies_for_two_actual_operations_on_same_day(self):
        now = 1800000000
        rule = {"id": 1, "scope": "personal", "owner_id": "123", "flight": "KE703", "equipment": "B748"}
        store = {"rules": [rule], "notified": {}}
        plane = {"hex": "abc123", "flight": "KAL703", "t": "B748", "lat": 35.0,
                 "lon": 139.5, "alt_baro": 30000, "seen_pos": 1}
        recipient = AsyncMock()
        with (
            patch.object(discord_bot, "load_locked_json", side_effect=lambda path, default: store if path == discord_bot.EQUIPMENT_ALERTS_PATH else {}),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "monitor_equipment_candidates", return_value={}),
            patch.object(discord_bot, "find_live_aircraft", return_value=[plane]) as lookup,
            patch.object(discord_bot, "fetch_route", return_value=None),
            patch.object(discord_bot.time, "time", return_value=now) as timer,
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            await discord_bot._equipment_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            timer.return_value = now + 7200
            lookup.return_value = [{**plane, "alt_baro": "ground"}]
            await discord_bot._equipment_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            timer.return_value = now + 9000
            lookup.return_value = [{**plane, "alt_baro": 4000}]
            await discord_bot._equipment_alert_dispatch_once()
            self.assertEqual(recipient.send.await_count, 2)
            timer.return_value += 120
            await discord_bot._equipment_alert_dispatch_once()
            self.assertEqual(recipient.send.await_count, 2)

    async def test_destination_notifies_repeat_flight_with_new_planned_arrival_within_20h(self):
        now = 1800000000
        rule = {"id": 1, "scope": "personal", "owner_id": "123", "icao24": "abc123",
                "registration": "N804SN", "type": "MD11", "destination": "NRT"}
        store = {"rules": [rule], "notified": {}, "pending": {}}
        plane = {"hex": "abc123", "flight": "WGN9804", "r": "N804SN", "t": "MD11",
                 "lat": 34.5, "lon": 135.5, "alt_baro": 30000, "gs": 450, "track": 75}
        route = {"origin": {"latitude": 37.469, "longitude": 126.451},
                 "destination": discord_bot.resolve_destination_airport("NRT")}
        recipient = AsyncMock()

        def arrival(time_value):
            return [{"number": "KD9804", "callSign": "WGN9804", "status": "EnRoute",
                     "aircraft": {"reg": "N804SN"}, "departure": {"airport": {"iata": "ICN"}},
                     "arrival": {"scheduledTime": {"utc": datetime.fromtimestamp(time_value + 3600, timezone.utc).isoformat()}}}]

        with (
            patch.object(discord_bot, "load_locked_json", side_effect=lambda path, default: store if path == discord_bot.DESTINATION_ALERTS_PATH else {}),
            patch.object(discord_bot, "save_locked_json"),
            patch.object(discord_bot, "adsb_lookup", return_value=[plane]),
            patch.object(discord_bot, "fetch_route", return_value=route),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=arrival(now))) as board,
            patch.object(discord_bot, "fetch_destination_callsign_evidence", return_value={}),
            patch.object(discord_bot.time, "time", return_value=now) as timer,
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=recipient)),
        ):
            await discord_bot._destination_alert_dispatch_once()
            timer.return_value += 120
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            timer.return_value = now + 18 * 3600
            board.return_value = arrival(timer.return_value)
            await discord_bot._destination_alert_dispatch_once()
            recipient.send.assert_awaited_once()
            timer.return_value += 120
            await discord_bot._destination_alert_dispatch_once()
            self.assertEqual(recipient.send.await_count, 2)
            timer.return_value += 120
            await discord_bot._destination_alert_dispatch_once()
            self.assertEqual(recipient.send.await_count, 2)

    async def test_destination_progress_updates_existing_message_only_once(self):
        rule = {"id": 1, "owner_id": "123", "scope": "personal", "destination": "NRT", "icao24": "abc123"}
        aircraft = {"hex": "abc123", "flight": "WGN9804", "r": "N804SN", "lat": 35.77, "lon": 140.39, "alt_baro": "ground"}
        route = {"origin": {"iata_code": "ICN"}, "destination": discord_bot.resolve_destination_airport("NRT"),
                 "confirmed_arrival": discord_bot.time.time(), "arrivals_source": True}
        message = SimpleNamespace(id=123, channel=SimpleNamespace(id=456), edit=AsyncMock())
        reference = discord_bot.destination_message_reference(message, aircraft, route)
        self.assertEqual(reference["stage"], "arrived")
        refs = {"test": {**reference, "stage": "enroute"}}
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
        with (
            patch.object(discord_bot, "dispatch_rule_active", return_value=True),
            patch.object(discord_bot.bot, "get_channel", return_value=channel),
            patch.object(discord_bot, "load_locked_json", return_value={}),
            patch.object(discord_bot, "save_locked_json"),
        ):
            await discord_bot.refresh_destination_message("test", refs, rule, aircraft, route)
            await discord_bot.refresh_destination_message("test", refs, rule, aircraft, route)
        self.assertEqual(refs["test"]["stage"], "arrived")
        message.edit.assert_awaited_once()

    def test_expired_personal_rule_is_inactive(self):
        rule = {"scope": "personal", "owner_id": "123", "expires_at": 100}
        with patch.object(discord_bot.time, "time", return_value=101):
            self.assertFalse(discord_bot.personal_rule_enabled(rule, {}, "destination"))
            self.assertFalse(discord_bot.personal_rule_enabled(rule, {}, "equipment"))

    def test_personal_queue_keeps_failed_event_until_success(self):
        now = 1800000000
        event = {"event_key": "123:abc123", "detected_at": now, "label": "TEST"}
        other = {"event_key": "123:abc124", "detected_at": now}
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "queue.json")
            def read_queue(path, default):
                with open(path) as stream:
                    return json.load(stream)
            with open(path, "w") as stream:
                json.dump([event, other], stream)
            with (
                patch.object(discord_bot, "PERSONAL_SPECIAL_EVENTS_PATH", path),
                patch.object(discord_bot, "load_locked_json", side_effect=read_queue),
                patch.object(discord_bot.time, "time", return_value=now) as timer,
            ):
                self.assertEqual(discord_bot.consume_personal_special_events(), [event, other])
                self.assertEqual(discord_bot.consume_personal_special_events(), [event, other])
                discord_bot.finish_personal_special_event(event, retry_delay=30)
                self.assertEqual(discord_bot.consume_personal_special_events(), [other])
                timer.return_value = now + 31
                ready = discord_bot.consume_personal_special_events()
                self.assertEqual(len(ready), 2)
                discord_bot.finish_personal_special_event(ready[0])
                self.assertEqual(discord_bot.consume_personal_special_events(), [other])

    async def test_schedule_fallback_uses_actual_overseas_aircraft(self):
        now = datetime(2026, 12, 21, 1, tzinfo=timezone.utc).timestamp()
        rule = {"id": 1, "airline": "WGN", "type": "MD11", "destination": "NRT"}
        board = [{"number": "KD9804", "status": "EnRoute", "aircraft": {"model": "MD-11", "reg": "N804SN"}}]
        store = {"arrival_snapshots": {"RJAA": {"fetched_at": now, "rows": board}}}
        aircraft = {"hex": "aaf256", "flight": "WGN9804", "r": "N804SN", "t": "MD11",
                    "lat": 35.0, "lon": 115.0, "alt_baro": 32000, "gs": 450, "track": 80}
        unrelated = {**aircraft, "hex": "abc123", "flight": "WGN111"}
        candidates, checks = {"abc123": (unrelated, [rule])}, {}
        with (
            patch.object(discord_bot, "load_locked_json", return_value=store),
            patch.object(discord_bot, "lookup_destination_aircraft", AsyncMock(return_value=[aircraft])),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock()) as fetch,
        ):
            await discord_bot.find_scheduled_fleet_candidates([rule], candidates, checks, now)
        self.assertIn("aaf256", candidates)
        self.assertTrue(candidates["aaf256"][0]["_schedule_candidate"])
        fetch.assert_not_awaited()

    async def test_partial_wide_lookup_still_checks_destination_area(self):
        rule = {"id": 1, "airline": "WGN", "type": "MD11", "destination": "NRT"}
        wide = {"hex": "abc123", "flight": "WGN111", "t": "MD11", "lat": 38, "lon": -90, "alt_baro": 30000}
        nearby = {"hex": "aaf256", "flight": "WGN9804", "t": "MD11", "lat": 35.7, "lon": 140.3, "alt_baro": 3000}
        with (
            patch.object(discord_bot, "lookup_destination_aircraft", AsyncMock(return_value=[wide])),
            patch.object(discord_bot, "lookup_destination_area", AsyncMock(return_value=[nearby])) as area,
        ):
            candidates = await discord_bot.find_fleet_destination_candidates({"MD11": {"WGN": [rule]}}, {}, {})
        self.assertEqual(set(candidates), {"abc123", "aaf256"})
        area.assert_awaited_once()

    async def test_nearby_airport_requires_independent_arrival_confirmation(self):
        now = datetime(2026, 12, 21, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("NRT")
        plane = {"hex": "aaf256", "r": "N804SN", "flight": "WGN9804", "lat": 35.45,
                 "lon": 139.65, "alt_baro": 4000, "baro_rate": -800, "track": 85, "gs": 200}
        route = {"origin": {"latitude": 37.469, "longitude": 126.451}, "destination": airport}
        self.assertTrue(discord_bot.destination_route_matches_position(plane, route))
        with (
            patch.object(discord_bot, "load_locked_json", return_value={}),
            patch.object(discord_bot, "get_destination_arrivals", AsyncMock(return_value=[])) as board,
            patch.object(discord_bot, "_destination_arrivals_status", {}),
        ):
            result = await discord_bot.verify_destination_arrival(plane, "WGN9804", [{"destination": "NRT"}], route, now)
            self.assertIsNone(result)
            board.assert_awaited_once()
            self.assertEqual(plane["_arrival_check_status"]["NRT"], "airport_unconfirmed")

    def test_arrival_board_rejects_different_flight_with_same_registration(self):
        now = datetime(2026, 12, 21, 1, tzinfo=timezone.utc).timestamp()
        airport = discord_bot.resolve_destination_airport("NRT")
        aircraft = {"hex": "aaf256", "r": "N804SN", "flight": "WGN9804"}
        row = {"number": "KD9999", "status": "EnRoute", "aircraft": {"reg": "N804SN"},
               "departure": {"airport": {"iata": "ICN"}},
               "arrival": {"scheduledTime": {"utc": datetime.fromtimestamp(now + 1800, timezone.utc).isoformat()}}}
        self.assertIsNone(discord_bot.match_scheduled_arrival(
            [row], aircraft, "WGN9804", discord_bot.IATA_TO_ICAO, airport=airport, now=now, eta_minutes=30))
        self.assertIsNotNone(discord_bot.match_scheduled_arrival(
            [{**row, "callSign": "WGN9804"}], aircraft, "WGN9804", discord_bot.IATA_TO_ICAO,
            airport=airport, now=now, eta_minutes=30))

    async def test_queued_notifications_are_canceled_when_registration_is_disabled(self):
        event = {"event_key": "123:abc123", "user_id": "123", "icao24": "abc123",
                 "label": "TEST", "region": "関東", "detected_at": discord_bot.time.time()}
        settings = {"123": {"category_enabled": {"aircraft": False}, "aircraft": {"abc123": {}}}}
        with (
            patch.object(discord_bot, "load_locked_json", return_value=settings),
            patch.object(discord_bot, "consume_personal_special_events", return_value=[event]),
            patch.object(discord_bot, "finish_personal_special_event") as finish,
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock()) as fetch_user,
        ):
            await discord_bot.personal_special_dispatch.coro()
            fetch_user.assert_not_awaited()
            finish.assert_called_once_with(event)
        settings["123"] = {"muted_until": discord_bot.time.time() + 3600}
        rule = {"scope": "personal", "owner_id": "123"}
        for category in ("destination", "equipment"):
            self.assertFalse(discord_bot.personal_rule_enabled(rule, settings, category))

    def test_stale_equipment_data_cannot_count_as_live_aircraft(self):
        plane = {"hex": "abc123", "flight": "KE703", "t": "B748", "lat": 35, "lon": 139,
                 "seen": 1200, "seen_pos": 5}
        self.assertFalse(discord_bot.valid_live_aircraft(plane, 1800000000))
        self.assertFalse(discord_bot.valid_live_aircraft({**plane, "seen": 5, "lat": None}, 1800000000))
        self.assertTrue(discord_bot.valid_live_aircraft({**plane, "seen": 5}, 1800000000))

    def test_adsb_provider_waits_after_access_limit(self):
        with patch.object(discord_bot, "_adsb_provider_retry_at", {}), patch.object(discord_bot.time, "monotonic", return_value=100) as clock:
            discord_bot.record_adsb_provider_response("provider", "type", 403)
            self.assertFalse(discord_bot.adsb_provider_ready("provider", "type"))
            self.assertTrue(discord_bot.adsb_provider_ready("provider", "hex"))
            clock.return_value = 701
            self.assertTrue(discord_bot.adsb_provider_ready("provider", "type"))

    async def test_destination_registrations_use_one_batch_request(self):
        rows = [{"hex": "899020", "lat": 35.0, "lon": 139.0, "seen_pos": 1}]
        response = Mock(status_code=200)
        response.json.return_value = {"ac": rows}
        with patch.object(discord_bot, "adsb_fi_request", return_value=response) as fetch:
            result = await discord_bot.lookup_destination_registrations(["899020", "71bf32", "899020"])
        fetch.assert_called_once_with("/v2/icao/71bf32,899020")
        self.assertEqual([row["hex"] for row in result], ["899020"])
        self.assertTrue(result[0]["_position_timestamp_verified"])

    async def test_wide_type_refresh_waits_and_does_not_reuse_old_position(self):
        now = 1800000000
        aircraft = {"hex": "aaf256", "lat": 35.0, "lon": 139.0, "_position_observed_at": now}
        with (patch.object(discord_bot, "_destination_wide_cache", {}),
              patch.object(discord_bot.time, "time", return_value=now) as clock,
              patch.object(discord_bot, "lookup_destination_aircraft", AsyncMock(return_value=[aircraft])) as query):
            self.assertEqual(await discord_bot.lookup_destination_wide_type("MD11"), [aircraft])
            clock.return_value = now + 120
            self.assertEqual(await discord_bot.lookup_destination_wide_type("MD11"), [aircraft])
            clock.return_value = now + 240
            self.assertIsNone(await discord_bot.lookup_destination_wide_type("MD11"))
            self.assertEqual(query.await_count, 1)
            clock.return_value = now + 360
            await discord_bot.lookup_destination_wide_type("MD11")
            self.assertEqual(query.await_count, 2)

    def test_adsb_fi_global_lookup_succeeds_without_other_providers(self):
        aircraft = {"hex": "aaf256", "flight": "WGN9804", "t": "MD11", "lat": 35, "lon": 115}
        response = Mock(status_code=200)
        response.json.return_value = {"ac": [aircraft]}
        with (
            patch.object(discord_bot, "adsb_fi_request", return_value=response) as fetch,
            patch.object(discord_bot.requests, "get") as other,
        ):
            self.assertEqual(discord_bot.adsb_lookup("callsign", "WGN9804"),
                             [dict(aircraft, _destination_source="adsb.fi")])
        fetch.assert_called_once_with("/v2/callsign/WGN9804")
        other.assert_not_called()

    def test_registration_lookup_uses_current_hexdb_endpoint(self):
        response = Mock(status_code=200, text="4010EE")
        with patch.object(discord_bot.requests, "get", return_value=response) as get:
            self.assertEqual(discord_bot.lookup_icao24("g-ezbz"), "4010ee")
        get.assert_called_once_with(
            "https://hexdb.io/reg-hex", params={"reg": "G-EZBZ"}, timeout=5
        )

    async def test_airport_watch_add_list_and_remove(self):
        await discord_bot.my_airport_add.callback(self.ctx, "HND", 75)
        self.assertEqual(self.store["123"]["airports"]["HND"]["radius_km"], 75)
        await discord_bot.my_airport_list.callback(self.ctx)
        self.assertIn("HND", self.ctx.messages[-1])
        await discord_bot.my_airport_remove.callback(self.ctx, "HND")
        self.assertEqual(self.store["123"]["airports"], {})

    def test_data_quality_finds_invalid_duplicate_and_unknown_entries(self):
        anomalies = discord_bot.find_watchlist_anomalies({
            "bad": {"label": "JA0001", "type": "不明"},
            "abc123": {"label": "JA0001", "type": "B77W"},
        })
        self.assertTrue(any("不正なICAO24" in item for item in anomalies))
        self.assertTrue(any("機種不明" in item for item in anomalies))
        self.assertTrue(any("登録記号重複" in item for item in anomalies))

    def test_legacy_watchlist_read_uses_shared_copy_and_refreshes_local_cache(self):
        remote = {"8691aa": {"label": "JA784A", "type": "B77W"}}
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = remote
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "watchlist.json")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump({}, stream)
            with (
                patch.object(discord_bot, "WATCHLIST_PATH", path),
                patch.object(discord_bot, "WATCHLIST_LOCK_PATH", path + ".lock"),
                patch.object(discord_bot.requests, "get", return_value=response),
            ):
                loaded = discord_bot.load_watchlist()
            with open(path, encoding="utf-8") as stream:
                cached = json.load(stream)
        self.assertEqual(loaded, remote)
        self.assertEqual(cached, remote)

    def test_data_quality_uses_shared_watchlist(self):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "3c4a15": {"label": "D-ABPU", "type": "BOEING 787-9 Dreamliner (B789)"}
        }
        with patch.object(discord_bot.requests, "get", return_value=response) as get:
            watchlist = discord_bot.load_shared_watchlist_for_quality_check()
        self.assertEqual(watchlist["3c4a15"]["type"], "BOEING 787-9 Dreamliner (B789)")
        get.assert_called_once_with(
            discord_bot.SHARED_WATCHLIST_URL,
            headers={
                "Accept": "application/vnd.github.raw+json",
                "User-Agent": "aircraft-alert-bot/1.0",
            },
            timeout=8,
        )

    def test_data_quality_skips_when_shared_watchlist_is_unavailable(self):
        with patch.object(
            discord_bot.requests,
            "get",
            side_effect=discord_bot.requests.RequestException("offline"),
        ):
            self.assertIsNone(discord_bot.load_shared_watchlist_for_quality_check())

    def test_watchlist_sync_audit_repairs_mac_copy_and_creates_backup(self):
        remote = {"8691aa": {"label": "JA784A", "type": "B77W"}}
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = remote
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "watchlist.json")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump({"abc123": {"label": "OLD", "type": "TEST"}}, stream)
            with (
                patch.object(discord_bot, "WATCHLIST_PATH", path),
                patch.object(discord_bot.requests, "get", return_value=response),
            ):
                status = discord_bot.inspect_watchlist_sync(True)
                message = discord_bot.format_watchlist_sync_status(status)
            with open(path, encoding="utf-8") as stream:
                cached = json.load(stream)

        self.assertEqual(cached, remote)
        self.assertTrue(status["in_sync"])
        self.assertTrue(status["repaired"])
        self.assertEqual(status["remote_count"], 1)
        self.assertEqual(status["local_count"], 1)
        self.assertEqual(status["backup_count"], 1)
        self.assertIn("自動修復", message)

    async def test_watchlist_status_bridge_accepts_friendly_progress_text(self):
        member = SimpleNamespace(
            guild_permissions=SimpleNamespace(administrator=True),
            send=AsyncMock(),
        )
        guild = SimpleNamespace(get_member=lambda user_id: member, fetch_member=AsyncMock())
        message = SimpleNamespace(
            content=(
                "__WATCHLIST_STATUS__|123\n"
                "⏳ watchlistの同期状態を確認しています。結果は管理者DMへ送ります。"
            ),
            guild=guild,
            delete=AsyncMock(),
        )
        status = {
            "remote_count": 1,
            "local_count": 1,
            "in_sync": True,
            "source": "github",
            "last_success_at": "2026-10-14T00:00:00+00:00",
            "anomalies": [],
            "backup_count": 2,
        }
        with patch.object(discord_bot, "inspect_watchlist_sync", return_value=status):
            handled = await discord_bot.handle_watchlist_status_bridge(message)

        self.assertTrue(handled)
        member.send.assert_awaited_once()
        self.assertIn("✅ 一致", member.send.await_args.args[0])
        message.delete.assert_awaited_once()

    async def test_personal_channel_uses_second_category_when_first_is_full(self):
        first = SimpleNamespace(name="🔒｜個人設定", channels=[object()] * 50)
        second = SimpleNamespace(name="🔒｜個人設定2", channels=[])
        panel = SimpleNamespace(pin=AsyncMock())
        created_channel = SimpleNamespace(send=AsyncMock(return_value=panel))
        guild = SimpleNamespace(
            text_channels=[], categories=[first, second], default_role=Mock(), me=Mock(),
            create_category=AsyncMock(), create_text_channel=AsyncMock(return_value=created_channel),
        )
        member = Mock(id=456, display_name="User")

        channel, created = await discord_bot.create_personal_settings_channel(guild, member)

        self.assertIs(channel, created_channel)
        self.assertTrue(created)
        self.assertIs(guild.create_text_channel.await_args.kwargs["category"], second)
        guild.create_category.assert_not_awaited()

    async def test_personal_channel_stops_at_150_users(self):
        channels = [SimpleNamespace(topic=f"aircraft-personal-panel:{index}") for index in range(150)]
        guild = SimpleNamespace(text_channels=channels, categories=[])
        member = SimpleNamespace(id=999, display_name="User")

        channel, created = await discord_bot.create_personal_settings_channel(guild, member)

        self.assertIsNone(channel)
        self.assertFalse(created)

    async def test_personal_channel_limit_notifies_owner_once_per_hour(self):
        owner = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(id=10, name="Test Server")
        member = SimpleNamespace(id=999, display_name="Limit User")
        discord_bot._personal_limit_notified_at.clear()
        with (
            patch.object(discord_bot.bot, "is_ready", return_value=True),
            patch.object(discord_bot.bot, "is_closed", return_value=False),
            patch.object(discord_bot.bot, "fetch_user", AsyncMock(return_value=owner)) as fetch_user,
        ):
            await discord_bot.notify_personal_channel_limit(guild, member, 150)
            await discord_bot.notify_personal_channel_limit(guild, member, 150)

        fetch_user.assert_awaited_once_with(discord_bot.FEEDBACK_OWNER_ID)
        owner.send.assert_awaited_once()


class PersonalDataDeletionTests(unittest.TestCase):
    def test_delete_personal_notification_data_keeps_other_users_and_server_rules(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = {
                "PERSONAL_SPECIALS_PATH": os.path.join(temp_dir, "personal.json"),
                "PERSONAL_SPECIAL_EVENTS_PATH": os.path.join(temp_dir, "events.json"),
                "PERSONAL_SPECIAL_NOTIFIED_PATH": os.path.join(temp_dir, "notified.json"),
                "PERSONAL_DETECTION_HISTORY_PATH": os.path.join(temp_dir, "detection-history.json"),
                "DESTINATION_ALERTS_PATH": os.path.join(temp_dir, "destinations.json"),
                "EQUIPMENT_ALERTS_PATH": os.path.join(temp_dir, "equipment.json"),
            }
            fixtures = {
                "PERSONAL_SPECIALS_PATH": {"123": {"aircraft": {"abc123": {}}}, "456": {"aircraft": {"def456": {}}}},
                "PERSONAL_SPECIAL_EVENTS_PATH": [{"user_id": "123"}, {"user_id": "456"}],
                "PERSONAL_SPECIAL_NOTIFIED_PATH": {"123:abc123": 1, "456:def456": 2},
                "PERSONAL_DETECTION_HISTORY_PATH": {"123": [{"icao24": "abc123"}], "456": [{"icao24": "def456"}]},
                "DESTINATION_ALERTS_PATH": {"next_id": 4, "rules": [
                    {"id": 1, "scope": "personal", "owner_id": "123"},
                    {"id": 2, "scope": "personal", "owner_id": "456"},
                    {"id": 3, "scope": "server", "owner_id": "0"},
                ], "notified": {"opaque": 1}},
                "EQUIPMENT_ALERTS_PATH": {"next_id": 4, "rules": [
                    {"id": 1, "scope": "personal", "owner_id": "123"},
                    {"id": 2, "scope": "personal", "owner_id": "456"},
                    {"id": 3, "scope": "server", "owner_id": "0"},
                ], "notified": {"1:today": 1, "2:today": 2, "3:today": 3}},
            }
            for name, value in fixtures.items():
                with open(paths[name], "w", encoding="utf-8") as handle:
                    json.dump(value, handle)
            with patch.multiple(discord_bot, **paths):
                removed = discord_bot.delete_personal_notification_data(123)
            self.assertEqual(removed["settings"], 1)
            self.assertEqual(removed["destinations"], 1)
            self.assertEqual(removed["equipment"], 1)
            self.assertEqual(removed["detections"], 1)
            with open(paths["PERSONAL_SPECIALS_PATH"], encoding="utf-8") as handle:
                self.assertEqual(set(json.load(handle)), {"456"})
            with open(paths["PERSONAL_SPECIAL_EVENTS_PATH"], encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), [{"user_id": "456"}])
            with open(paths["PERSONAL_SPECIAL_NOTIFIED_PATH"], encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"456:def456": 2})
            with open(paths["PERSONAL_DETECTION_HISTORY_PATH"], encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"456": [{"icao24": "def456"}]})
            with open(paths["DESTINATION_ALERTS_PATH"], encoding="utf-8") as handle:
                self.assertEqual([rule["id"] for rule in json.load(handle)["rules"]], [2, 3])
            with open(paths["EQUIPMENT_ALERTS_PATH"], encoding="utf-8") as handle:
                equipment = json.load(handle)
            self.assertEqual([rule["id"] for rule in equipment["rules"]], [2, 3])
            self.assertEqual(set(equipment["notified"]), {"2:today", "3:today"})


class LifecycleBridgeTests(unittest.TestCase):
    def test_parse_lifecycle_bridge(self):
        parsed = discord_bot.parse_lifecycle_bridge(
            "⏳ 反映中\n||__LIFECYCLE__|1083347827041771561|livery|remove|JA339J|12345||"
        )
        self.assertEqual(parsed["kind"], "livery")
        self.assertEqual(parsed["target"], "JA339J")

    def test_retirement_remove_records_completed_decision(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "lifecycle.json")
            with open(state_path, "w", encoding="utf-8") as stream:
                json.dump({"retirement": {"abc123": {"registration": "JA0001"}}}, stream)
            queued = {
                "kind": "retirement", "action": "remove", "target": "abc123",
                "action_id": "123", "owner_id": discord_bot.FEEDBACK_OWNER_ID,
            }
            with patch.object(discord_bot, "LIFECYCLE_REVIEW_STATE_PATH", state_path):
                result = discord_bot.apply_lifecycle_bridge_action(queued)
            self.assertIn("削除しました", result)
            with open(state_path, encoding="utf-8") as stream:
                self.assertEqual(json.load(stream)["retirement"]["abc123"]["decision"], "remove")

    def test_livery_remove_keeps_aircraft_watchlist(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = os.path.join(directory, "lifecycle.json")
            with open(state_path, "w", encoding="utf-8") as stream:
                json.dump({"livery": {"JA339J:2027-04-30": {}}}, stream)
            queued = {
                "kind": "livery", "action": "remove", "target": "JA339J",
                "action_id": "124", "owner_id": discord_bot.FEEDBACK_OWNER_ID,
            }
            with patch.object(discord_bot, "LIFECYCLE_REVIEW_STATE_PATH", state_path):
                result = discord_bot.apply_lifecycle_bridge_action(queued)
            self.assertIn("機体はwatchlistに残しています", result)


if __name__ == "__main__":
    unittest.main()
