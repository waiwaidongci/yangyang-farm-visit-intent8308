"""Chain family wishes into a timed park route that still catches the shuttle."""
import heapq

from ..codec import decode, encode, payload_hash
from ..errors import ServiceError
from . import catalog, policy, revisions

PREFERS = {"animals", "walk"}
MAX_PATH_EDGES = 6
MAX_PATHS = 8
MAX_WALK_VISITS = 2000


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS tour_route (
            route TEXT PRIMARY KEY,
            key TEXT NOT NULL,
            version INTEGER NOT NULL,
            request_hash TEXT NOT NULL,
            request TEXT NOT NULL,
            plan TEXT NOT NULL,
            created INTEGER NOT NULL,
            updated INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS tour_checkin (
            route TEXT NOT NULL,
            session TEXT NOT NULL,
            at INTEGER NOT NULL,
            version INTEGER NOT NULL,
            PRIMARY KEY (route, session),
            FOREIGN KEY (route) REFERENCES tour_route(route)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS tour_closure (
            route TEXT NOT NULL,
            a TEXT NOT NULL,
            b TEXT NOT NULL,
            at INTEGER NOT NULL,
            PRIMARY KEY (route, a, b),
            FOREIGN KEY (route) REFERENCES tour_route(route)
        )
    """)


def link_pair(a, b):
    a, b = revisions.identifier(a), revisions.identifier(b)
    if a == b:
        raise ValueError("A walking link needs two different venues")
    return (a, b) if a < b else (b, a)


def parse_links(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 60:
        raise ValueError("Provide one to sixty walking links")
    links = {}
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"a", "b", "minutes"}:
            raise ValueError("A walking link needs venues a and b and minutes")
        pair = link_pair(row["a"], row["b"])
        if pair in links:
            raise ValueError("Walking links must be unique per venue pair")
        links[pair] = revisions.number(row["minutes"], 1, 240)
    return links


def parse_request(data):
    shelter = data.get("shelter", False)
    if type(shelter) is not bool:
        raise ValueError("shelter must be boolean")
    wishes = data.get("wishes")
    if not isinstance(wishes, list) or not 1 <= len(wishes) <= 8:
        raise ValueError("Provide one to eight wishes")
    prefer = data.get("prefer", "animals")
    if prefer not in PREFERS:
        raise ValueError("prefer must be animals or walk")
    pickup = data.get("pickup")
    if not isinstance(pickup, dict) or set(pickup) != {"venue", "time"}:
        raise ValueError("pickup needs a venue and a time")
    venues = data.get("venues")
    if not isinstance(venues, dict) or not 1 <= len(venues) <= 40:
        raise ValueError("Map each usable session to a venue")
    return {
        "key": revisions.identifier(data["key"]),
        "route": revisions.identifier(data["route"]),
        "time": revisions.number(data["time"]),
        "party": revisions.number(data["party"], 1, 40),
        "youngest": revisions.number(data["youngest"], 0, 90),
        "shelter": shelter,
        "wishes": [catalog.label(wish) for wish in wishes],
        "start": revisions.identifier(data["start"]),
        "pickup": {"venue": revisions.identifier(pickup["venue"]),
                   "time": revisions.number(pickup["time"])},
        "venues": {revisions.identifier(session): revisions.identifier(venue)
                   for session, venue in venues.items()},
        "links": parse_links(data["links"]),
        "prefer": prefer,
    }


def request_body(req):
    return {"key": req["key"], "route": req["route"], "time": req["time"],
            "party": req["party"], "youngest": req["youngest"], "shelter": req["shelter"],
            "wishes": req["wishes"], "start": req["start"], "pickup": req["pickup"],
            "venues": req["venues"], "prefer": req["prefer"],
            "links": [{"a": a, "b": b, "minutes": minutes}
                      for (a, b), minutes in sorted(req["links"].items())]}


def request_from_body(body):
    req = dict(body)
    req["links"] = {link_pair(row["a"], row["b"]): revisions.number(row["minutes"], 1, 240)
                    for row in body["links"]}
    return req


def graph_for(links):
    graph = {}
    for (a, b), minutes in links.items():
        graph.setdefault(a, []).append((b, minutes))
        graph.setdefault(b, []).append((a, minutes))
    for edges in graph.values():
        edges.sort()
    return graph


def shortest_path(graph, start, goal):
    if start == goal:
        return 0, [start]
    queue = [(0, start, (start,))]
    settled = {}
    while queue:
        minutes, venue, path = heapq.heappop(queue)
        if venue in settled:
            continue
        settled[venue] = minutes
        if venue == goal:
            return minutes, list(path)
        for nxt, step in graph.get(venue, []):
            if nxt not in settled:
                heapq.heappush(queue, (minutes + step, nxt, path + (nxt,)))
    return None


def simple_paths(graph, start, goal):
    if start == goal:
        return [(0, [start])]
    found = []
    visits = [0]

    def walk(venue, path, minutes):
        if len(path) - 1 > MAX_PATH_EDGES or visits[0] >= MAX_WALK_VISITS:
            return
        visits[0] += 1
        if venue == goal:
            found.append((minutes, path))
            return
        for nxt, step in graph.get(venue, []):
            if nxt not in path:
                walk(nxt, path + [nxt], minutes + step)

    walk(start, [start], 0)
    found.sort()
    return found[:MAX_PATHS]


def eligible(db, item, listing, rules, when, req):
    facets = item["facets"]
    if facets["min_age"] > req["youngest"] or (req["shelter"] and not facets["sheltered"]):
        return False
    capacity, _, rest = policy.booking_state(db, item, listing, when, item["begin"], rules)
    return capacity >= req["party"] and not rest


def resolve_wishes(listing, rules, wishes):
    categories = []
    for wish in wishes:
        words = catalog.expand(wish, listing.content["aliases"])
        category, reason = policy.intent(words, rules)
        if category is None:
            raise ValueError(f"Wish {wish!r} stays {reason}")
        categories.append(category)
    return categories


def chain_stops(db, listing, rules, req, categories, wish_indexes, anchor, moment, graph, when):
    sessions = listing.content["candidates"]
    stops = []
    remaining = list(wish_indexes)
    venue = anchor
    while remaining:
        best = None
        for wish_index in remaining:
            for item in sessions.values():
                if item["facets"]["activity"] != categories[wish_index]:
                    continue
                target = req["venues"].get(item["id"])
                if target is None or not eligible(db, item, listing, rules, when, req):
                    continue
                found = shortest_path(graph, venue, target)
                if found is None:
                    continue
                minutes, path = found
                if moment + minutes * 60 > item["begin"]:
                    continue
                offer = (item["begin"], minutes, item["id"])
                if best is None or offer < best[0]:
                    best = (offer, wish_index, target, path)
        if best is None:
            raise ServiceError(409, "route_infeasible",
                               "No reachable session covers the remaining wishes")
        (begin, minutes, session), wish_index, target, path = best
        item = sessions[session]
        stops.append({"session": session, "venue": target, "begin": begin,
                      "end": begin + item["facets"]["duration"] * 60, "walk": minutes,
                      "path": path, "wish": wish_index, "bonus": False})
        remaining.remove(wish_index)
        venue, moment = target, stops[-1]["end"]
    return stops, venue, moment


def pick_bonus(db, listing, rules, req, covered, venue, arrive, remaining_walk, when):
    best = None
    for session, place in req["venues"].items():
        if place != venue:
            continue
        item = listing.content["candidates"].get(session)
        if item is None or item["facets"]["activity"] in covered:
            continue
        end = item["begin"] + item["facets"]["duration"] * 60
        if item["begin"] < arrive or end + remaining_walk * 60 > req["pickup"]["time"]:
            continue
        if not eligible(db, item, listing, rules, when, req):
            continue
        offer = (item["begin"], session)
        if best is None or offer < best[0]:
            best = (offer, end, item["facets"]["activity"])
    if best is None:
        return None
    (begin, session), end, category = best
    return {"session": session, "venue": venue, "begin": begin, "end": end}, category


def leg_options(db, listing, rules, req, covered, venue, moment, links, graph, when):
    options = []
    for total, path in simple_paths(graph, venue, req["pickup"]["venue"]):
        prefixes = [0]
        for index in range(1, len(path)):
            prefixes.append(prefixes[-1] + links[link_pair(path[index - 1], path[index])])
        seen = set(covered)
        bonuses = []
        moment_at = moment
        last = 0
        for index in range(1, len(path) - 1):
            arrive = moment_at + (prefixes[index] - prefixes[last]) * 60
            bonus = pick_bonus(db, listing, rules, req, seen, path[index],
                               arrive, total - prefixes[index], when)
            if bonus is not None:
                stop, category = bonus
                stop["walk"] = prefixes[index] - prefixes[last]
                stop["path"] = path[last:index + 1]
                stop["wish"] = None
                stop["bonus"] = True
                bonuses.append(stop)
                seen.add(category)
                moment_at = stop["end"]
                last = index
        options.append({"path": path, "walk": total, "bonuses": bonuses,
                        "arrival": moment_at + (total - prefixes[last]) * 60})
    return options


def choose_leg(options, prefer, shuttle):
    feasible = [option for option in options if option["arrival"] <= shuttle]
    if not feasible:
        raise ServiceError(409, "route_infeasible",
                           "No walking option reaches the shuttle in time")
    if prefer == "animals":
        order = lambda option: (-len(option["bonuses"]), option["walk"], option["arrival"])
    else:
        order = lambda option: (option["walk"], -len(option["bonuses"]), option["arrival"])
    chosen = min(feasible, key=order)
    if len(feasible) == 1:
        reason = "only_option_catches_shuttle"
    elif prefer == "animals" and chosen["bonuses"]:
        reason = "extra_animal_catches_shuttle"
    else:
        reason = "shortest_walk_catches_shuttle"
    summary = [{"path": option["path"], "walk_minutes": option["walk"],
                "bonus": [stop["session"] for stop in option["bonuses"]],
                "arrival": option["arrival"]} for option in feasible]
    rationale = {"reason": reason, "path": chosen["path"], "walk_minutes": chosen["walk"],
                 "bonus": [stop["session"] for stop in chosen["bonuses"]],
                 "arrival": chosen["arrival"], "shuttle": shuttle,
                 "feasible_options": len(feasible), "options": summary}
    return chosen, rationale


def build_plan(db, req, done_stops, wish_indexes, anchor, moment, when, closed):
    listing = revisions.load(db, "catalog", req["key"])
    current = revisions.load(db, "policy", req["key"])
    rules = current.content
    categories = resolve_wishes(listing, rules, req["wishes"])
    links = {pair: minutes for pair, minutes in req["links"].items() if pair not in closed}
    graph = graph_for(links)
    stops, venue, moment = chain_stops(db, listing, rules, req, categories,
                                       wish_indexes, anchor, moment, graph, when)
    covered = {categories[stop["wish"]] for stop in done_stops + stops
               if stop["wish"] is not None}
    for stop in done_stops:
        if stop["wish"] is None:
            item = listing.content["candidates"].get(stop["session"])
            if item is not None:
                covered.add(item["facets"]["activity"])
    options = leg_options(db, listing, rules, req, covered, venue, moment, links, graph, when)
    chosen, rationale = choose_leg(options, req["prefer"], req["pickup"]["time"])
    return {"wishes": req["wishes"], "categories": categories,
            "stops": done_stops + stops + chosen["bonuses"],
            "rationale": rationale, "arrival": chosen["arrival"],
            "sources": [listing.reference(), current.reference()]}


def load_route(db, route):
    row = db.execute("SELECT * FROM tour_route WHERE route=?",
                     (revisions.identifier(route),)).fetchone()
    if row is None:
        raise ServiceError(404, "route_missing", "No tour route with this identifier")
    return row


def closures(db, route):
    return {(row["a"], row["b"]) for row in
            db.execute("SELECT a, b FROM tour_closure WHERE route=?", (route,))}


def checkins(db, route):
    return {row["session"]: row["at"] for row in
            db.execute("SELECT session, at FROM tour_checkin WHERE route=?", (route,))}


def readback(db, row):
    req = request_from_body(decode(row["request"].encode()))
    body = decode(row["plan"].encode())
    checked = checkins(db, row["route"])
    closed = closures(db, row["route"])
    legs = set()
    for stop in body["stops"]:
        legs |= {link_pair(a, b) for a, b in zip(stop["path"], stop["path"][1:])}
    path = body["rationale"]["path"]
    legs |= {link_pair(a, b) for a, b in zip(path, path[1:])}
    stops = []
    following = None
    for stop in body["stops"]:
        if stop["session"] in checked:
            status = "done"
        elif following is None:
            status = "next"
        else:
            status = "pending"
        entry = dict(stop, status=status, checked_at=checked.get(stop["session"]))
        if status == "next":
            following = {field: entry[field]
                         for field in ("session", "venue", "begin", "end", "walk", "bonus")}
        stops.append(entry)
    return {"route": row["route"], "key": row["key"], "version": row["version"],
            "prefer": req["prefer"], "wishes": body["wishes"], "stops": stops,
            "next": following,
            "state": "complete" if all(stop["status"] == "done" for stop in stops) else "active",
            "rationale": body["rationale"],
            "pickup": req["pickup"] | {"arrival": body["arrival"],
                                       "catches": body["arrival"] <= req["pickup"]["time"]},
            "closed_links": sorted(f"{a}/{b}" for a, b in closed),
            "stale": bool(legs & closed), "updated": row["updated"]}


def plan(db, data):
    req = parse_request(data)
    digest = payload_hash(request_body(req))
    row = db.execute("SELECT * FROM tour_route WHERE route=?", (req["route"],)).fetchone()
    if row:
        if row["request_hash"] != digest:
            raise ServiceError(409, "route_changed",
                               "Route identifier already binds a different request")
        return readback(db, row) | {"created": False}
    body = build_plan(db, req, [], range(len(req["wishes"])), req["start"], req["time"],
                      req["time"], set())
    db.execute("INSERT INTO tour_route VALUES (?,?,?,?,?,?,?,?)",
               (req["route"], req["key"], 1, digest, encode(request_body(req)),
                encode(body), req["time"], req["time"]))
    return readback(db, load_route(db, req["route"])) | {"created": True}


def check_in(db, data):
    route = revisions.identifier(data["route"])
    session = revisions.identifier(data["session"])
    version = revisions.number(data["version"], 1)
    when = revisions.number(data["time"])
    row = load_route(db, route)
    if row["version"] != version:
        raise ServiceError(409, "route_changed", "Reload the route before checking in")
    body = decode(row["plan"].encode())
    checked = checkins(db, route)
    if session in checked:
        return {"route": route, "session": session, "version": version, "advanced": False,
                "checked_at": checked[session], "next": readback(db, row)["next"]}
    stops = body["stops"]
    if session not in {stop["session"] for stop in stops}:
        raise ServiceError(404, "stop_missing", "Session is not part of the current route")
    following = next((stop for stop in stops if stop["session"] not in checked), None)
    if following is None or following["session"] != session:
        raise ServiceError(409, "stop_not_next", "Only the next planned stop can be checked in")
    db.execute("INSERT INTO tour_checkin VALUES (?,?,?,?)", (route, session, when, version))
    return {"route": route, "session": session, "version": version, "advanced": True,
            "checked_at": when, "next": readback(db, load_route(db, route))["next"]}


def close_link(db, data):
    route = revisions.identifier(data["route"])
    when = revisions.number(data["time"])
    row = load_route(db, route)
    req = request_from_body(decode(row["request"].encode()))
    pair = link_pair(data["a"], data["b"])
    if pair not in req["links"]:
        raise ValueError("Link is not part of the route map")
    known = db.execute("SELECT 1 FROM tour_closure WHERE route=? AND a=? AND b=?",
                       (route, *pair)).fetchone()
    if not known:
        db.execute("INSERT INTO tour_closure VALUES (?,?,?,?)", (route, pair[0], pair[1], when))
    return {"route": route, "link": f"{pair[0]}/{pair[1]}", "recorded": not known,
            "closed_links": sorted(f"{a}/{b}" for a, b in closures(db, route))}


def reroute(db, data):
    route = revisions.identifier(data["route"])
    expected = revisions.number(data["expected"], 1)
    when = revisions.number(data["time"])
    row = load_route(db, route)
    if row["version"] != expected:
        raise ServiceError(409, "route_changed", "Reload the route before rerouting")
    req = request_from_body(decode(row["request"].encode()))
    body = decode(row["plan"].encode())
    checked = checkins(db, route)
    done = [stop for stop in body["stops"] if stop["session"] in checked]
    covered = {stop["wish"] for stop in done if stop["wish"] is not None}
    remaining = [index for index in range(len(req["wishes"])) if index not in covered]
    if done:
        anchor, moment = done[-1]["venue"], max(when, done[-1]["end"])
    else:
        anchor, moment = req["start"], when
    plan_body = build_plan(db, req, done, remaining, anchor, moment, when, closures(db, route))
    version = row["version"] + 1
    db.execute("UPDATE tour_route SET version=?, plan=?, updated=? WHERE route=?",
               (version, encode(plan_body), when, route))
    return readback(db, load_route(db, route)) | {"rerouted": True}


def read(db, data):
    return readback(db, load_route(db, data["route"]))
