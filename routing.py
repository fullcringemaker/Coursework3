from functools import lru_cache
from heapq import heappop, heappush
from math import atan2, degrees, hypot, isfinite
from time import perf_counter

from roads import TripGraph, oneway, project

MODELS = {
    "distance": "Расстояние",
    "time": "Расчётное время",
    "signals": "Время со светофорами",
    "surface": "Время с учётом покрытия",
    "turns": "Время с учётом поворотов",
    "lanes": "Время с учётом полосности",
    "combined": "Время с поправками",
}
METHODS = {
    "theta": "Theta*",
    "theta_cost": "Theta* с неоднородной стоимостью",
    "theta_two": "Theta* с двумя предками",
    "dijkstra": "Дейкстра",
}
SPEEDS = {
    "motorway": 85, "trunk": 65, "primary": 50, "secondary": 45, "tertiary": 40,
    "unclassified": 35, "residential": 30, "living_street": 15, "service": 15,
    "road": 25, "track": 15,
}
MAX_SPEED = max(SPEEDS.values())
SURFACE_FACTOR = {
    "paving_stones": 0.85, "sett": 0.8, "compacted": 0.8, "fine_gravel": 0.75,
    "gravel": 0.65, "unpaved": 0.65, "ground": 0.55, "dirt": 0.55, "earth": 0.55,
    "sand": 0.45, "grass": 0.45, "mud": 0.4,
}
EPSILON = 1e-8
DEFAULT_SIGNAL_DELAY = 31
DEFAULT_TURN_DELAY = 8
DEFAULT_LANE_DELAY = 20


def speed(tags, direction):
    key = "maxspeed:forward" if direction == 1 else "maxspeed:backward"
    limit = tags.get(key, tags.get("maxspeed", ""))
    default = SPEEDS[tags["highway"].removesuffix("_link")]
    if tags["highway"].endswith("_link"):
        default = min(default, 40)
    try:
        maximum = float(limit.removesuffix(" mph")) * (1.609344 if limit.endswith(" mph") else 1)
        if isfinite(maximum) and maximum > 0:
            return min(default, maximum), "Класс дороги с ограничением " + limit
    except ValueError:
        pass
    return default, "Оценка по классу дороги" + (f" (maxspeed={limit})" if limit else "")


def lane_count(tags, direction):
    key = "lanes:forward" if direction == 1 else "lanes:backward"
    value = tags.get(key, "")
    if value.isascii() and value.isdecimal() and int(value) > 0:
        return int(value)
    total = tags.get("lanes", "")
    if not (total.isascii() and total.isdecimal() and int(total) > 0):
        return None
    if oneway(tags) in {"yes", "true", "1", "-1"}:
        return int(total)
    if total == "2" and tags.get("lanes:both_ways", "0") == "0":
        other = "lanes:backward" if direction == 1 else "lanes:forward"
        if tags.get(other, "1") == "1":
            return 1
    return None


def turn_angle(trip, previous, index):
    if previous < 0:
        return 0
    before, after = trip.edge(previous), trip.edge(index)
    if before.way == after.way and before.start != after.end:
        return 0
    a, b, c = (trip.position(n) for n in (before.start, before.end, after.end))
    angle = degrees(atan2(c[1] - b[1], c[0] - b[0]) - atan2(b[1] - a[1], b[0] - a[0]))
    angle = abs((angle + 180) % 360 - 180)
    return angle if angle >= 25 else 0


class Cost:
    def __init__(self, trip, model, delay=DEFAULT_SIGNAL_DELAY, surface_weight=1,
                 turn_delay=DEFAULT_TURN_DELAY, lane_delay=DEFAULT_LANE_DELAY):
        self.trip = trip
        self.model = model
        self.delay = delay if model in {"signals", "combined"} else 0
        self.surface_weight = surface_weight if model in {"surface", "combined"} else 0
        self.turn_delay = turn_delay if model in {"turns", "combined"} else 0
        self.lane_delay = lane_delay if model in {"lanes", "combined"} else 0
        self.attributes = lru_cache(maxsize=None)(self._attributes)
        self.travel_time = lru_cache(maxsize=None)(self._travel_time)
        self.angle = lru_cache(maxsize=None)(lambda previous, index: turn_angle(trip, previous, index))

    def _attributes(self, way, direction):
        tags = self.trip.network.roads[way][1]
        nominal, source = speed(tags, direction)
        surface = tags.get("surface", "")
        factor = SURFACE_FACTOR.get(surface, 1)
        estimated = nominal * (1 - self.surface_weight * (1 - factor))
        return tags, estimated, source, lane_count(tags, direction)

    def _travel_time(self, index):
        edge = self.trip.edge(index)
        _, velocity, _, lanes = self.attributes(edge.way, edge.direction)
        signal = self.delay if self.delay and self.trip.passes_signal(edge) else 0
        lane = edge.length / 1000 * self.lane_delay if lanes == 1 else 0
        return edge.length * 3.6 / velocity, signal, lane

    def turn_seconds(self, previous, index):
        return self.turn_delay * self.angle(previous, index) / 90 if self.turn_delay else 0

    def seconds(self, previous, index):
        return sum(self.travel_time(index)) + self.turn_seconds(previous, index)

    def edge_cost(self, previous, index):
        return self.trip.edge(index).length if self.model == "distance" else self.seconds(previous, index)

    def lower_bound(self, first, second):
        start, end = self.trip.position(first), self.trip.position(second)
        distance = hypot(end[0] - start[0], end[1] - start[1])
        return distance if self.model == "distance" else distance * 3.6 / MAX_SPEED


def road_shortcut(trip, cost, start_state, end_state):
    first, last = trip.position(trip.node(start_state)), trip.position(trip.node(end_state))
    length = hypot(last[0] - first[0], last[1] - first[1])
    if not 0.01 < length <= 180:
        return None
    best = {start_state: 0}
    parents = {}
    queue = [(0, start_state)]
    while queue:
        total, state = heappop(queue)
        if total != best[state]:
            continue
        if state == end_state:
            chain = []
            while state != start_state:
                chain.append(state)
                state = parents[state]
            return total, tuple(reversed(chain))
        point = trip.position(trip.node(state))
        fraction, _, _ = project(point, first, last)
        for index in trip.next_edges(state):
            target = trip.position(trip.node(index))
            part, dx, dy = project(target, first, last)
            if part <= fraction + EPSILON or part > 1 + EPSILON:
                continue
            if abs(dx * (target[1] - first[1]) - dy * (target[0] - first[0])) > 5 * length:
                continue
            candidate = total + cost.edge_cost(state, index)
            if candidate + EPSILON < best.get(index, float("inf")):
                best[index] = candidate
                parents[index] = state
                heappush(queue, (candidate, index))
    return None


def search(trip, cost, method):
    started = perf_counter()
    best = {-1: 0}
    parents = {}
    queue = [(0, 0, -1)]
    closed = set()
    checks, accepted = 0, 0
    depth = {"dijkstra": 0, "theta": 1, "theta_cost": 1, "theta_two": 2}[method]
    while queue:
        _, value, state = heappop(queue)
        if state in closed or value != best[state]:
            continue
        closed.add(state)
        if trip.node(state) == trip.goal:
            path = []
            while state != -1:
                state, chain = parents[state]
                path.extend(reversed(chain))
            return list(reversed(path)), {
                "search_ms": (perf_counter() - started) * 1000,
                "expanded": len(closed), "shortcut_checks": checks, "shortcuts": accepted,
            }

        ancestors = []
        ancestor = state
        for _ in range(depth):
            if ancestor not in parents:
                break
            ancestor = parents[ancestor][0]
            ancestors.append(ancestor)
        for index in trip.next_edges(state):
            if index in closed:
                continue
            total = value + cost.edge_cost(state, index)
            parent, chain = state, (index,)
            for ancestor in ancestors:
                floor = best[ancestor] + cost.lower_bound(trip.node(ancestor), trip.node(index))
                if floor > min(total, best.get(index, float("inf"))) + EPSILON:
                    continue
                checks += 1
                shortcut = road_shortcut(trip, cost, ancestor, index)
                if shortcut is not None and best[ancestor] + shortcut[0] <= total + EPSILON:
                    total = best[ancestor] + shortcut[0]
                    parent, chain = ancestor, shortcut[1]
            if total + EPSILON < best.get(index, float("inf")):
                best[index] = total
                parents[index] = parent, chain
                accepted += parent != state
                heuristic = cost.lower_bound(trip.node(index), trip.goal) if depth else 0
                heappush(queue, (total + heuristic, total, index))
    return None, {
        "search_ms": (perf_counter() - started) * 1000,
        "expanded": len(closed), "shortcut_checks": checks, "shortcuts": accepted,
    }


def describe(trip, cost, path):
    length = sum(trip.edge(index).length for index in path)
    seconds = lane_seconds = turn_seconds = signals = 0
    points = [trip.point(trip.start)]
    maneuvers, segments = [], []
    previous = -1
    for index in path:
        if index not in trip.next_edges(previous):
            raise RuntimeError("В восстановленном маршруте найден недопустимый переход.")
        edge = trip.edge(index)
        tags, velocity, source, lanes = cost.attributes(edge.way, edge.direction)
        drive, signal, lane = cost.travel_time(index)
        turn = cost.turn_seconds(previous, index)
        seconds += drive + signal + lane + turn
        lane_seconds += lane
        turn_seconds += turn
        signals += trip.passes_signal(edge)
        points.append(trip.point(edge.end))
        segments.append({
            "name": tags.get("name", "Без названия"), "way": edge.way,
            "highway": tags["highway"], "surface": tags.get("surface", "нет данных"),
            "length_m": edge.length, "speed_kmh": velocity, "speed_source": source,
            "lanes": lanes, "signal_delay_s": signal, "lane_delay_s": lane, "turn_delay_s": turn,
        })
        angle = cost.angle(previous, index)
        if angle:
            maneuvers.append({"point": trip.point(edge.start), "angle": angle})
        previous = index
    if trip.node(previous) != trip.goal:
        raise RuntimeError("Восстановленный маршрут не заканчивается в цели.")
    complexity = sum(m["angle"] / 90 for m in maneuvers) / max(1, length / 1000)
    return {
        "length_m": length, "time_s": seconds, "turns": len(maneuvers),
        "turn_delay_s": turn_seconds, "lane_delay_s": lane_seconds,
        "angle_sum": sum(m["angle"] for m in maneuvers),
        "score": 100 / (1 + complexity), "maneuvers": maneuvers,
        "maneuver_complexity": complexity,
        "signals": signals,
        "cost": length if cost.model == "distance" else seconds,
        "points": points, "segments": segments,
    }


def routes(network, start, goal, model, delay=DEFAULT_SIGNAL_DELAY, surface_weight=1, methods=None, *,
           turn_delay=DEFAULT_TURN_DELAY, lane_delay=DEFAULT_LANE_DELAY):
    trip = TripGraph(network, start, goal)
    cost = Cost(trip, model, delay, surface_weight, turn_delay, lane_delay)
    common_cost = Cost(trip, "combined", turn_delay=0, lane_delay=0)
    results = []
    for method in methods or METHODS:
        if method == "theta" and model != "distance":
            continue
        path, stats = search(trip, cost, method)
        result = {"method": method, **stats, "found": path is not None}
        if path is not None:
            result.update(describe(trip, cost, path))
            result["common_time_s"] = sum(common_cost.seconds(previous, index)
                                          for previous, index in zip([-1, *path], path))
        results.append(result)
    reference = next((r for r in results if r["method"] == "dijkstra" and r["found"]), None)
    if reference:
        for row in results:
            if row["found"]:
                gap = row["cost"] - reference["cost"]
                row["gap_pct"] = gap * 100 / reference["cost"] if reference["cost"] else 0
                row["optimal"] = abs(gap) < 1e-5
    return {"start": trip.point(trip.start), "goal": trip.point(trip.goal), "routes": results}
