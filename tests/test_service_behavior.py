import unittest

from service.domain import policy

from . import test_policy


class FarmSessionEligibility(unittest.TestCase):
    setUp = test_policy.ServicePolicy.setUp
    bootstrap = test_policy.ServicePolicy.bootstrap

    def test_repeating_an_intent_token_cannot_amplify_weak_evidence(self):
        rules = self.config["policy"] | {"threshold": 2}
        self.assertEqual(policy.intent(("goat", "goat", "goat"), rules), (None, "weak"))

    def test_old_attendance_falls_back_without_overbooking(self):
        self.bootstrap()
        self.app.dispatch("record-signal", {"event": "old", "subject": "goat-meet", "kind": "attendance",
                          "time": 100, "value": 9, "details": {"key": "main", "group": 2}})
        result, _ = self.app.dispatch(policy.ACTION, self.call | {"query": "barn buddy", "party": 7,
                                                               "shelter": True})
        self.assertTrue(result["candidates"][0]["fallback"])
        self.assertEqual(result["candidates"][0]["remaining"], 8)

    def test_rest_endpoint_retains_operator_explanation(self):
        self.bootstrap()
        self.app.dispatch("record-signal", {"event": "extension", "subject": "goat-meet",
                          "kind": "rest-extension", "time": 220, "value": 60,
                          "details": {"key": "main", "group": 2}})
        result, _ = self.app.dispatch("read-rest-schedule", {"key": "main", "time": 220, "group": 2})
        self.assertEqual(result["sessions"][0]["rest"], "extended")
        self.assertEqual(result["sessions"][0]["length_minutes"], 25)
