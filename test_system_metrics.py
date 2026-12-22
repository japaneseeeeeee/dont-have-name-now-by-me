import os
import tempfile
import unittest
import requests
from unittest.mock import patch

import system_metrics as metrics


class SystemMetricsTests(unittest.TestCase):
    def test_daily_counts_and_privacy(self):
        now = 1800000000
        with tempfile.TemporaryDirectory() as directory, patch.object(metrics, "METRICS_PATH", os.path.join(directory, "metrics.sqlite3")), patch.dict(os.environ, {"AIRCRAFT_METRICS_DISABLED": "0"}):
            metrics.record_api("OpenSky 位置情報", 200, 0.5, now)
            metrics.record_api("OpenSky 位置情報", 429, 0.2, now)
            metrics.record_event("monitor_ok", now=now)
            snapshot = metrics.build_admin_snapshot(directory, now=now)
            self.assertEqual(snapshot["providers"][0]["attempts"], 2)
            self.assertEqual(snapshot["providers"][0]["limited"], 1)
            self.assertEqual(snapshot["events"]["monitor_ok"], 1)
            self.assertEqual(snapshot["arrival_budget"]["limit"], 4)
            self.assertEqual(metrics.service_for_url("https://discord.com/api/v10/webhooks/secret"), "Discord Webhook")


    def test_adsb_provider_limits_are_shared_and_respect_retry_after(self):
        now = 1800000000
        with tempfile.TemporaryDirectory() as directory, patch.object(metrics, "METRICS_PATH", os.path.join(directory, "metrics.sqlite3")), patch.dict(os.environ, {"AIRCRAFT_METRICS_DISABLED": "0", "ADSB_LOL_API_KEY": ""}):
            self.assertEqual(metrics.reserve_adsb_request("adsb.fi", now), (0, ""))
            delay, reason = metrics.reserve_adsb_request("adsb.fi", now + 0.5)
            self.assertGreater(delay, 0)
            self.assertEqual(reason, "間隔調整")
            response = requests.Response()
            response.status_code = 429
            response.headers["Retry-After"] = "240"
            metrics.note_adsb_response("adsb.fi", response, now + 2)
            self.assertEqual(metrics.reserve_adsb_request("adsb.fi", now + 60), (182, "利用制限"))
            self.assertEqual(metrics.reserve_adsb_request("adsb.fi", now + 243), (0, ""))
            with patch.object(metrics, "ADSB_LOL_KEYLESS_DAILY_LIMIT", 2):
                metrics.record_api("adsb.lol", 200, now=now)
                metrics.record_api("adsb.lol", 200, now=now + 1)
                delay, reason = metrics.reserve_adsb_request("adsb.lol", now + 2)
                self.assertGreater(delay, 0)
                self.assertEqual(reason, "日次上限")
                next_day = (int(now // 86400) + 1) * 86400 + 2
                self.assertEqual(metrics.reserve_adsb_request("adsb.lol", next_day), (0, ""))

    def test_locally_suppressed_requests_are_not_counted_as_provider_failures(self):
        with patch.object(metrics, "reserve_adsb_request", return_value=(3600, "日次上限")), patch("requests.get") as get, patch.object(metrics, "record_api") as record:
            response = metrics.tracked_get("https://api.adsb.lol/v2/hex/abcdef")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "3600")
        get.assert_not_called()
        record.assert_not_called()


if __name__ == "__main__":
    unittest.main()
