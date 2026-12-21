import unittest

from equipment_alerts import add_rule, aircraft_matches, empty_store, normalize_equipment, track_flight_operation, parse_monitor_expiry, rule_expired


class EquipmentAlertsTest(unittest.TestCase):
    def test_b77w_aliases_match_adsb_data(self):
        self.assertEqual(normalize_equipment("77W"), "B77W")
        self.assertTrue(aircraft_matches({"t": "B77W"}, "77W"))
        self.assertTrue(aircraft_matches({"desc": "Boeing 777-300ER"}, "B77W"))
        self.assertFalse(aircraft_matches({"t": "B772"}, "B77W"))

    def test_duplicate_rule_is_not_added(self):
        store = empty_store()
        first, created = add_rule(
            store, owner_id="1", scope="personal", flight="JL12", equipment="77W"
        )
        second, created_again = add_rule(
            store, owner_id="1", scope="personal", flight="jl-12", equipment="B77W"
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first, second)
        self.assertEqual(len(store["rules"]), 1)

    def test_full_names_and_old_saved_aliases(self):
        for value in ("747-8", "Boeing 747-8F", "B748", "74N"):
            self.assertTrue(aircraft_matches({"t": "B748"}, value))
        self.assertTrue(aircraft_matches({"t": "MD11"}, "McDonnell Douglas MD-11F"))
        self.assertFalse(aircraft_matches({"t": "B744"}, "747-8"))

    def test_new_operation_after_landing_and_redeparture_uses_new_token(self):
        operations = {}
        now = 1800000000
        aircraft = {"hex": "abc123", "flight": "KE703", "alt_baro": "ground"}
        initial, new, _ = track_flight_operation(operations, aircraft, now)
        self.assertFalse(new)
        airborne = {**aircraft, "flight": "KAL703", "alt_baro": 30000}
        self.assertEqual(track_flight_operation(operations, airborne, now + 600)[0], initial)
        self.assertEqual(track_flight_operation(operations, aircraft, now + 3600)[0], initial)
        second, new, _ = track_flight_operation(operations, airborne, now + 7200)
        self.assertTrue(new)
        self.assertNotEqual(initial, second)
        self.assertEqual(track_flight_operation(operations, airborne, now + 7300)[0], second)

    def test_long_flight_does_not_reset_only_because_time_passed(self):
        operations = {}
        now = 1800000000
        aircraft = {"hex": "abc123", "flight": "WGN9804", "alt_baro": 36000, "baro_rate": 0}
        first = track_flight_operation(operations, aircraft, now)[0]
        second = track_flight_operation(operations, aircraft, now + 18 * 3600)[0]
        self.assertEqual(first, second)

    def test_temporary_monitoring_expires_at_requested_time(self):
        now = 1800000000
        expires_at = parse_monitor_expiry("24h", now)
        self.assertEqual(expires_at, now + 86400)
        self.assertFalse(rule_expired({"expires_at": expires_at}, now))
        self.assertTrue(rule_expired({"expires_at": expires_at}, now + 86400))
        self.assertIsNone(parse_monitor_expiry("", now))
        with self.assertRaises(ValueError):
            parse_monitor_expiry("999d", now)


if __name__ == "__main__":
    unittest.main()
