import os
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
