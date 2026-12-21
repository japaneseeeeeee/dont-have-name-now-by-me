import unittest
from destination_alerts import (
    add_rule,
    empty_store,
    event_fingerprint,
    observe_candidate,
    prune_pending,
    route_matches_destination,
    should_notify,
)

class DestinationAlertTests(unittest.TestCase):
    def test_add_and_deduplicate_rule(self):
        store = empty_store()
        first, created = add_rule(store, registration="A7-BBA", icao24="06a0aa", aircraft_type="B77L", destination="nrt", owner_id=1)
        second, created_again = add_rule(store, registration="A7-BBA", icao24="06a0aa", aircraft_type="B77L", destination="NRT", owner_id=1)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first["id"], second["id"])

    def test_personal_rules_are_separate_per_user(self):
        store = empty_store()
        first, _ = add_rule(store, registration="A7-BBA", icao24="06a0aa", aircraft_type="B77L", destination="NRT", owner_id=1, scope="personal")
        second, created = add_rule(store, registration="A7-BBA", icao24="06a0aa", aircraft_type="B77L", destination="NRT", owner_id=2, scope="personal")
        self.assertTrue(created)
        self.assertNotEqual(first["id"], second["id"])

    def test_matches_iata_or_icao_exactly(self):
        route = {"destination": {"iata_code": "NRT", "icao_code": "RJAA"}}
        self.assertTrue(route_matches_destination(route, "NRT"))
        self.assertTrue(route_matches_destination(route, "RJAA"))
        self.assertFalse(route_matches_destination(route, "HND"))

    def test_same_operation_is_suppressed_across_midnight(self):
        rule = {"icao24": "06a0aa"}
        aircraft = {"flight": "QTR806"}
        route = {"origin": {"iata_code": "DOH", "icao_code": "OTHH"}, "destination": {"iata_code": "NRT", "icao_code": "RJAA"}}
        key = event_fingerprint(rule, aircraft, route)
        self.assertFalse(should_notify({key: 1000}, key, now=2000))
        self.assertTrue(should_notify({key: 1000}, key, now=1000 + 20 * 3600))

    def test_destination_requires_two_consecutive_confirmations(self):
        pending = {}
        self.assertFalse(observe_candidate(pending, "flight-a", now=1000))
        self.assertTrue(observe_candidate(pending, "flight-a", now=1120))

    def test_confirmation_resets_after_a_long_gap(self):
        pending = {}
        self.assertFalse(observe_candidate(pending, "flight-a", now=1000))
        self.assertFalse(observe_candidate(pending, "flight-a", now=1400))

    def test_repeated_same_position_is_not_two_confirmations(self):
        pending = {}
        self.assertFalse(observe_candidate(pending, "flight-a", now=1000, position_time=995))
        self.assertFalse(observe_candidate(pending, "flight-a", now=1120, position_time=995))
        self.assertTrue(observe_candidate(pending, "flight-a", now=1240, position_time=1235))

    def test_old_or_invalid_pending_candidates_are_removed(self):
        pending = {
            "recent": {"count": 1, "last_seen": 1000},
            "old": {"count": 2, "last_seen": 1},
            "broken": "invalid",
        }
        self.assertEqual(prune_pending(pending, now=1100), {
            "recent": {"count": 1, "last_seen": 1000.0},
        })

if __name__ == "__main__":
    unittest.main()
