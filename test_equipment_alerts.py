import unittest

from equipment_alerts import add_rule, aircraft_matches, empty_store, normalize_equipment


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


if __name__ == "__main__":
    unittest.main()
