"""Interpret family visit requests and match safe animal-rest schedules."""
from collections import Counter

from ..errors import ServiceError
from . import catalog, revisions, signals

ACTION = "recommend-farm-sessions"
OBSERVATIONS = {"rest-extension", "attendance"}
DISPOSITIONS = {"bookmarked", "declined"}


def candidate(data):
    return catalog.require_features(data, {"activity": (1, 9), "rest_group": (1, 99),
                                           "seats": (1, 60), "min_age": (0, 18),
                                           "sheltered": (0, 1), "duration": (5, 180)})


def validate(data):
    if not isinstance(data, dict) or set(data) != {"vocabulary", "threshold", "max_wait", "load_age", "fallback_hold"}:
        raise ValueError("Provide an intent vocabulary and four scheduling settings")
    settings = {name: revisions.number(data[name], low, high)
                for name, (low, high) in {"threshold": (1, 10), "max_wait": (1, 480),
                                          "load_age": (1, 7200), "fallback_hold": (0, 40)}.items()}
    raw = data["vocabulary"]
    if not isinstance(raw, dict) or not 1 <= len(raw) <= 40:
        raise ValueError("Provide one to forty intent terms")
    terms = {}
    for term, category in raw.items():
        key = catalog.tokens(term)
        if len(key) != 1 or key[0] in terms:
            raise ValueError("Vocabulary terms must be unique single words")
        terms[key[0]] = revisions.number(category, 1, 9)
    return settings | {"vocabulary": terms}


def intent(words, rules):
    counts = Counter(rules["vocabulary"][term] for term in set(words)
                     if term in rules["vocabulary"])
    if not counts:
        return None, "unrecognized"
    sorted_hits = counts.most_common()
    category, score = sorted_hits[0]
    if score < rules["threshold"]:
        return None, "weak"
    if len(sorted_hits) > 1 and sorted_hits[1][1] == score:
        return None, "ambiguous"
    return category, "resolved"


def check_signal(db, data):
    entry = signals.Observation.parse(data)
    listing = revisions.load(db, "catalog", entry.details["key"])
    item = listing.content["candidates"].get(entry.subject)
    if item is None:
        raise ServiceError(404, "session_missing", "No active farm visit session matches this signal")
    if entry.details.get("group") != item["facets"]["rest_group"]:
        raise ServiceError(409, "herd_moved", "Session uses a different rest group")
    if entry.kind == "attendance":
        revisions.number(entry.value, 0, item["facets"]["seats"])
    elif entry.kind == "rest-extension":
        revisions.number(entry.value, 1, 7200)
    else:
        raise ValueError("Unsupported farm visit observation")


def booking_state(db, item, listing, query_time, start, rules):
    current = signals.window(db, item["id"], "attendance", max(0, query_time-rules["load_age"]), query_time)
    current = [r for r in current if r["details"].get("key") == listing.key
               and r["details"].get("group") == item["facets"]["rest_group"]]
    held = current[0]["value"] if current else rules["fallback_hold"]
    cutoff = max(0, start-7200)
    rest = []
    if cutoff <= query_time:
        rest = signals.window(db, item["id"], "rest-extension", cutoff, query_time)
    blocked = any(r["time"] + r["value"] > start and r["details"].get("key") == listing.key
                  and r["details"].get("group") == item["facets"]["rest_group"] for r in rest)
    return max(0, item["facets"]["seats"] - held), not bool(current), blocked


def compute(db, listing, current, when, data):
    rules = current.content
    people = revisions.number(data["party"], 1, 40)
    age = revisions.number(data["youngest"], 0, 90)
    cover = data.get("shelter", False)
    if type(cover) is not bool:
        raise ValueError("shelter must be boolean")
    expanded = catalog.expand(data["query"], listing.content["aliases"])
    selected, reason = intent(expanded, rules)
    if selected is None:
        return {"candidates": [], "reason": reason, "intent": None, "count": 0}
    rows = []
    for item in listing.content["candidates"].values():
        features = item["facets"]
        start = item["begin"]
        if (features["activity"] != selected or features["min_age"] > age
                or not when <= start <= when + rules["max_wait"]*60
                or (cover and not features["sheltered"])):
            continue
        capacity, fallback, rest = booking_state(db, item, listing, when, start, rules)
        if capacity < people or rest:
            continue
        rows.append({"id": item["id"], "start": start, "remaining": capacity, "fallback": fallback})
    rows.sort(key=lambda row: (row["start"], row["fallback"], -row["remaining"], row["id"]))
    return {"candidates": rows[:8], "reason": reason if rows else "no_safe_availability",
            "intent": selected, "count": min(8, len(rows))}


def explain(db, data):
    listing = revisions.load(db, "catalog", data["key"])
    current = revisions.load(db, "policy", data["key"])
    when = revisions.number(data["time"])
    words = catalog.expand(data["query"], listing.content["aliases"])
    selected, reason = intent(words, current.content)
    eligible = [item["id"] for item in listing.content["candidates"].values()
                if item["facets"]["activity"] == selected and item["begin"] >= when]
    return {"tokens": list(words), "intent": selected, "reason": reason,
            "future": sorted(eligible), "dictionary_generation": listing.generation,
            "policy_generation": current.generation}


EXTRA_ACTIONS = {"explain-visit-intent": explain}


def schedule_diagnostics(db, data):
    listing = revisions.load(db, "catalog", data["key"])
    policy = revisions.load(db, "policy", data["key"])
    now = revisions.number(data["time"])
    group = revisions.number(data["group"], 1, 99)
    horizon = now + policy.content["max_wait"] * 60
    rows = []
    for item in listing.content["candidates"].values():
        if item["facets"]["rest_group"] != group or not now <= item["begin"] <= horizon:
            continue
        capacity, fallback, rest = booking_state(db, item, listing, now, item["begin"], policy.content)
        rows.append({"id": item["id"], "start": item["begin"], "remaining": capacity,
                     "mode": "estimated" if fallback else "observed",
                     "rest": "extended" if rest else "scheduled",
                     "length_minutes": item["facets"]["duration"]})
    rows.sort(key=lambda row: (row["start"], row["id"]))
    return {"rest_group": group, "sessions": rows, "catalog_generation": listing.generation,
            "policy_generation": policy.generation}


EXTRA_ACTIONS["read-rest-schedule"] = schedule_diagnostics
