from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from service.scenario import load_steps, play

CANDIDATES = [
    {"id": "goat-meet", "title": "Goat barn greeting", "begin": 3600, "end": 20000,
     "facets": {"activity": 1, "rest_group": 2, "seats": 10, "min_age": 0,
                "sheltered": 1, "duration": 30}},
    {"id": "sheep-show", "title": "Sheep shearing demo", "begin": 6000, "end": 20000,
     "facets": {"activity": 3, "rest_group": 3, "seats": 10, "min_age": 0,
                "sheltered": 1, "duration": 30}},
    {"id": "duck-feed", "title": "Duck pond feeding", "begin": 8400, "end": 20000,
     "facets": {"activity": 4, "rest_group": 4, "seats": 8, "min_age": 0,
                "sheltered": 0, "duration": 15}},
]
POLICY = {"vocabulary": {"goat": 1, "petting": 1, "sheep": 3, "shearing": 3, "duck": 4},
          "threshold": 1, "max_wait": 480, "load_age": 7200, "fallback_hold": 5}
LINKS = [
    {"a": "gate", "b": "goat-barn", "minutes": 10},
    {"a": "goat-barn", "b": "sheep-pen", "minutes": 10},
    {"a": "sheep-pen", "b": "gate", "minutes": 5},
    {"a": "sheep-pen", "b": "pond", "minutes": 8},
    {"a": "pond", "b": "gate", "minutes": 8},
    {"a": "sheep-pen", "b": "plaza", "minutes": 4},
    {"a": "plaza", "b": "gate", "minutes": 4},
]
VENUES = {"goat-meet": "goat-barn", "sheep-show": "sheep-pen", "duck-feed": "pond"}


def route_request(**overrides):
    request = {"key": "main", "route": "family-1", "time": 3000, "party": 4, "youngest": 5,
               "shelter": False, "wishes": ["goat petting", "sheep shearing"],
               "start": "gate", "pickup": {"venue": "gate", "time": 9900},
               "venues": VENUES, "links": LINKS, "prefer": "animals"}
    request.update(overrides)
    return request


class TourRoute(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "tour.sqlite3", workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def error(self, action, data):
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch(action, data)
        return caught.exception

    def bootstrap(self, duck_attendance=False):
        self.call("stage-catalog", {"key": "main", "candidates": CANDIDATES, "aliases": {}})
        self.call("stage-policy", {"key": "main", "policy": POLICY})
        self.call("publish-catalog", {"key": "main", "revision": 1, "generation": 0,
                                      "reason": "operator release"})
        self.call("publish-policy", {"key": "main", "revision": 1, "generation": 0,
                                     "reason": "operator release"})
        for event, subject, group in (("load-goat", "goat-meet", 2),
                                      ("load-sheep", "sheep-show", 3)):
            self.call("record-signal", {"event": event, "subject": subject,
                                        "kind": "attendance", "time": 2900, "value": 2,
                                        "details": {"key": "main", "group": group}})
        if duck_attendance:
            self.call("record-signal", {"event": "load-duck", "subject": "duck-feed",
                                        "kind": "attendance", "time": 2900, "value": 1,
                                        "details": {"key": "main", "group": 4}})

    def plan(self, **overrides):
        return self.call("plan-tour-route", route_request(**overrides))

    def check_in(self, session, version, when):
        return self.call("check-tour-stop", {"route": "family-1", "session": session,
                                             "version": version, "time": when})

    def close_bridge(self, when=7000):
        return self.call("close-tour-link", {"route": "family-1", "a": "sheep-pen",
                                             "b": "gate", "time": when})

    def test_scenario_replays_documented_story(self):
        steps = load_steps(Path(__file__).resolve().parent.parent / "fixtures/tour.json")
        self.assertEqual(play(self.app, steps)["passed"], len(steps))

    def test_plan_chains_watch_and_walk_times_to_catch_shuttle(self):
        self.bootstrap()
        result = self.plan()
        self.assertTrue(result["created"])
        stops = result["stops"]
        self.assertEqual([(stop["session"], stop["begin"], stop["end"], stop["walk"])
                          for stop in stops],
                         [("goat-meet", 3600, 5400, 10), ("sheep-show", 6000, 7800, 10)])
        self.assertEqual(result["pickup"],
                         {"venue": "gate", "time": 9900, "arrival": 8100, "catches": True})
        self.assertEqual(result["next"]["session"], "goat-meet")

    def test_plan_reuses_session_filters(self):
        self.bootstrap()
        self.call("record-signal", {"event": "rest-sheep", "subject": "sheep-show",
                                    "kind": "rest-extension", "time": 2900, "value": 3600,
                                    "details": {"key": "main", "group": 3}})
        failure = self.error("plan-tour-route", route_request())
        self.assertEqual((failure.status, failure.code), (409, "route_infeasible"))

    def test_plan_rejects_overbooked_party(self):
        self.bootstrap()
        failure = self.error("plan-tour-route", route_request(party=9))
        self.assertEqual((failure.status, failure.code), (409, "route_infeasible"))

    def test_plan_rejects_tight_shuttle_and_unresolved_wish(self):
        self.bootstrap()
        tight = self.error("plan-tour-route",
                           route_request(pickup={"venue": "gate", "time": 8000}))
        self.assertEqual(tight.code, "route_infeasible")
        vague = self.error("plan-tour-route", route_request(wishes=["something else"]))
        self.assertEqual(vague.status, 422)

    def test_plan_replay_binds_one_request(self):
        self.bootstrap()
        self.assertFalse(self.plan()["created"] is False)
        self.assertFalse(self.plan()["created"])
        conflict = self.error("plan-tour-route", route_request(time=3001))
        self.assertEqual((conflict.status, conflict.code), (409, "route_changed"))

    def test_check_in_is_sequential_and_retry_safe(self):
        self.bootstrap()
        self.plan()
        out_of_order = self.error("check-tour-stop", {"route": "family-1",
                                                      "session": "sheep-show",
                                                      "version": 1, "time": 3600})
        self.assertEqual((out_of_order.status, out_of_order.code), (409, "stop_not_next"))
        missing = self.error("check-tour-stop", {"route": "family-1", "session": "duck-feed",
                                                 "version": 1, "time": 3600})
        self.assertEqual((missing.status, missing.code), (404, "stop_missing"))
        first = self.check_in("goat-meet", 1, 3600)
        self.assertTrue(first["advanced"])
        self.assertEqual(first["next"]["session"], "sheep-show")
        retry = self.check_in("goat-meet", 1, 3600)
        self.assertFalse(retry["advanced"])
        self.assertEqual(retry["next"]["session"], "sheep-show")
        self.assertEqual(retry["checked_at"], 3600)

    def test_parallel_check_in_applies_once(self):
        self.bootstrap()
        self.plan()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.check_in("goat-meet", 1, 3600), range(8)))
        self.assertEqual(sum(result["advanced"] for result in results), 1)
        row = self.call("read-tour", {"route": "family-1"})
        self.assertEqual(row["stops"][0]["status"], "done")

    def test_reroute_keeps_checked_stops_and_anchors_at_dispersal(self):
        self.bootstrap()
        self.plan()
        self.check_in("goat-meet", 1, 3600)
        self.check_in("sheep-show", 1, 6000)
        self.close_bridge()
        self.call("record-signal", {"event": "load-duck", "subject": "duck-feed",
                                    "kind": "attendance", "time": 7850, "value": 1,
                                    "details": {"key": "main", "group": 4}})
        moved = self.call("reroute-tour", {"route": "family-1", "expected": 1, "time": 7900})
        self.assertEqual((moved["version"], moved["rerouted"]), (2, True))
        done = [stop for stop in moved["stops"] if stop["status"] == "done"]
        self.assertEqual([stop["session"] for stop in done], ["goat-meet", "sheep-show"])
        self.assertEqual([stop["checked_at"] for stop in done], [3600, 6000])
        self.assertEqual(moved["next"]["session"], "duck-feed")
        self.assertEqual(moved["rationale"]["reason"], "extra_animal_catches_shuttle")
        self.assertEqual(moved["rationale"]["bonus"], ["duck-feed"])
        self.assertLessEqual(moved["rationale"]["arrival"], moved["rationale"]["shuttle"])
        self.assertFalse(moved["stale"])

    def test_reroute_from_start_when_nothing_checked(self):
        self.bootstrap()
        self.plan()
        self.close_bridge(when=3000)
        moved = self.call("reroute-tour", {"route": "family-1", "expected": 1, "time": 3000})
        self.assertEqual(moved["version"], 2)
        self.assertEqual([stop["session"] for stop in moved["stops"]],
                         ["goat-meet", "sheep-show"])
        self.assertEqual(moved["rationale"]["path"], ["sheep-pen", "plaza", "gate"])

    def test_reroute_requires_current_version(self):
        self.bootstrap()
        self.plan()
        stale = self.error("reroute-tour", {"route": "family-1", "expected": 2, "time": 3100})
        self.assertEqual((stale.status, stale.code), (409, "route_changed"))

    def test_reroute_first_accepts_only_new_route_next_stop(self):
        self.bootstrap()
        self.plan()
        self.check_in("goat-meet", 1, 3600)
        self.check_in("sheep-show", 1, 6000)
        self.close_bridge()
        self.call("record-signal", {"event": "load-duck", "subject": "duck-feed",
                                    "kind": "attendance", "time": 7850, "value": 1,
                                    "details": {"key": "main", "group": 4}})
        self.call("reroute-tour", {"route": "family-1", "expected": 1, "time": 7900})
        old = self.error("check-tour-stop", {"route": "family-1", "session": "duck-feed",
                                             "version": 1, "time": 8400})
        self.assertEqual((old.status, old.code), (409, "route_changed"))
        kept = self.check_in("sheep-show", 2, 6000)
        self.assertFalse(kept["advanced"])
        self.assertEqual(kept["next"]["session"], "duck-feed")
        advanced = self.check_in("duck-feed", 2, 8400)
        self.assertTrue(advanced["advanced"])
        self.assertIsNone(advanced["next"])

    def test_prefer_walk_takes_half_the_walking(self):
        self.bootstrap(duck_attendance=True)
        self.plan(route="family-1", prefer="walk")
        self.check_in("goat-meet", 1, 3600)
        self.check_in("sheep-show", 1, 6000)
        self.close_bridge()
        moved = self.call("reroute-tour", {"route": "family-1", "expected": 1, "time": 7900})
        self.assertEqual(moved["rationale"]["reason"], "shortest_walk_catches_shuttle")
        self.assertEqual(moved["rationale"]["path"], ["sheep-pen", "plaza", "gate"])
        self.assertEqual(moved["rationale"]["walk_minutes"], 8)
        options = {tuple(option["path"]): option for option in moved["rationale"]["options"]}
        pond = options[("sheep-pen", "pond", "gate")]
        self.assertEqual((pond["walk_minutes"], pond["bonus"]), (16, ["duck-feed"]))
        self.assertIsNone(moved["next"])

    def test_readback_shows_next_stop_and_route_choice(self):
        self.bootstrap()
        self.plan()
        self.close_bridge(when=3000)
        before = self.call("read-tour", {"route": "family-1"})
        self.assertTrue(before["stale"])
        self.assertEqual(before["next"]["session"], "goat-meet")
        moved = self.call("reroute-tour", {"route": "family-1", "expected": 1, "time": 3000})
        after = self.call("read-tour", {"route": "family-1"})
        self.assertFalse(after["stale"])
        self.assertEqual(after["rationale"], moved["rationale"])
        self.assertEqual(after["closed_links"], ["gate/sheep-pen"])
        self.assertEqual(after["updated"], 3000)

    def test_close_link_is_idempotent_and_validated(self):
        self.bootstrap()
        self.plan()
        first = self.close_bridge()
        self.assertTrue(first["recorded"])
        again = self.close_bridge()
        self.assertFalse(again["recorded"])
        unknown = self.error("close-tour-link", {"route": "family-1", "a": "gate",
                                                 "b": "nowhere", "time": 1})
        self.assertEqual(unknown.status, 422)

    def test_unknown_route_and_request_validation(self):
        self.bootstrap()
        for action, data in (("read-tour", {"route": "nobody"}),
                             ("reroute-tour", {"route": "nobody", "expected": 1, "time": 1}),
                             ("check-tour-stop", {"route": "nobody", "session": "x",
                                                  "version": 1, "time": 1})):
            self.assertEqual(self.error(action, data).status, 404)
        bad_prefer = self.error("plan-tour-route", route_request(prefer="fast"))
        self.assertEqual(bad_prefer.status, 422)
        duplicate = self.error("plan-tour-route", route_request(
            links=LINKS + [{"a": "goat-barn", "b": "gate", "minutes": 3}]))
        self.assertEqual(duplicate.status, 422)

    def test_reroute_and_check_in_race_settles_once(self):
        for _ in range(5):
            directory = TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            app = Application(Path(directory.name) / "race.sqlite3", workflow.configure,
                              workflow.ACTIONS, workflow.REPLAY_ACTIONS)
            self.app = app
            self.bootstrap()
            self.plan()
            self.close_bridge(when=2900)

            def check():
                try:
                    return app.dispatch("check-tour-stop", {"route": "family-1",
                                        "session": "goat-meet", "version": 1, "time": 3600})
                except ServiceError as exc:
                    return exc

            def reroute():
                try:
                    return app.dispatch("reroute-tour", {"route": "family-1",
                                        "expected": 1, "time": 3000})
                except ServiceError as exc:
                    return exc

            with ThreadPoolExecutor(max_workers=2) as pool:
                checked, moved = list(pool.map(lambda fn: fn(), (check, reroute)))
            self.assertNotIsInstance(moved, ServiceError)
            self.assertEqual(moved[0]["version"], 2)
            state = self.call("read-tour", {"route": "family-1"})["stops"][0]
            if isinstance(checked, ServiceError):
                self.assertEqual(checked.code, "route_changed")
                self.assertEqual(state["status"], "next")
            else:
                self.assertTrue(checked[0]["advanced"])
                self.assertEqual((state["status"], state["checked_at"]), ("done", 3600))

    def test_receipt_replays_plan_for_same_request_id(self):
        self.bootstrap()
        first, replayed = self.app.dispatch("plan-tour-route", route_request(), "req-1")
        again, replayed_again = self.app.dispatch("plan-tour-route", route_request(), "req-1")
        self.assertEqual((replayed, replayed_again), (False, True))
        self.assertEqual(first, again)
