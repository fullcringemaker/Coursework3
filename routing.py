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
    "motorway": 85,
    "trunk": 65,
    "primary": 50,
    "secondary": 45,
    "tertiary": 40,
    "unclassified": 35,
    "residential": 30,
    "living_street": 15,
    "service": 15,
    "road": 25,
    "track": 15,
}
MAX_SPEED = max(SPEEDS.values())
SPEED_LIMITS = {
    "RU:urban": 60,
    "RU:rural": 90,
    "RU:motorway": 110,
    "RU:living_street": 20,
}
SURFACE_FACTOR = {
    "paving_stones": 0.85,
    "sett": 0.8,
    "compacted": 0.8,
    "fine_gravel": 0.75,
    "gravel": 0.65,
    "unpaved": 0.65,
    "ground": 0.55,
    "dirt": 0.55,
    "earth": 0.55,
    "sand": 0.45,
    "grass": 0.45,
    "mud": 0.4,
}
EPSILON = 1e-8
DEFAULT_SIGNAL_DELAY = 31
DEFAULT_TURN_DELAY = 9
DEFAULT_LANE_DELAY = 12

def speed(tags, direction):
    if direction == 1:
        key = "maxspeed:forward"
    else:
        key = "maxspeed:backward"
    limit = tags.get(key, tags.get("maxspeed", ""))
    default = SPEEDS[tags["highway"].removesuffix("_link")]
    if tags["highway"].endswith("_link"):
        default = min(default, 40)
    try:
        if limit in SPEED_LIMITS:
            maximum = SPEED_LIMITS[limit]
        else:
            maximum = float(limit.removesuffix(" mph"))
            if limit.endswith(" mph"):
                maximum *= 1.609344
        if isfinite(maximum) and maximum > 0:
            velocity = min(default, maximum)
            source = f"Оценка по классу дороги, не выше {maximum:g} км/ч"
            return velocity, source
    except ValueError:
        pass
    source = "Оценка по классу дороги"
    if limit:
        source += f" (maxspeed={limit})"
    return default, source

def lane_count(tags, direction):
    if direction == 1:
        key = "lanes:forward"
    else:
        key = "lanes:backward"
    value = tags.get(key, "")
    if value.isascii() and value.isdecimal() and int(value) > 0:
        lanes = int(value)
        return lanes
    total = tags.get("lanes", "")
    if not (total.isascii() and total.isdecimal() and int(total) > 0):
        return None
    if oneway(tags) in {"yes", "true", "1", "-1"}:
        lanes = int(total)
        return lanes
    if total == "2" and tags.get("lanes:both_ways", "0") == "0":
        if direction == 1:
            other = "lanes:backward"
        else:
            other = "lanes:forward"
        if tags.get(other, "1") == "1":
            return 1
    return None

def turn_angle(trip, previous, index):
    if previous < 0:
        return 0
    before, after = trip.edge(previous), trip.edge(index)
    a = trip.position(before.start)
    b = trip.position(before.end)
    c = trip.position(after.end)
    angle = degrees(atan2(c[1] - b[1], c[0] - b[0]) - atan2(b[1] - a[1], b[0] - a[0]))
    angle = abs((angle + 180) % 360 - 180)
    if angle + EPSILON >= 25:
        return angle
    return 0

class Cost:
    def __init__(self, trip, model, delay=DEFAULT_SIGNAL_DELAY, surface_weight=1,
                 turn_delay=DEFAULT_TURN_DELAY, lane_delay=DEFAULT_LANE_DELAY):
        self.trip = trip
        self.model = model
        self.delay = 0
        self.surface_weight = 0
        self.turn_delay = 0
        self.lane_delay = 0
        if model in {"signals", "combined"}:
            self.delay = delay
        if model in {"surface", "combined"}:
            self.surface_weight = surface_weight
        if model in {"turns", "combined"}:
            self.turn_delay = turn_delay
        if model in {"lanes", "combined"}:
            self.lane_delay = lane_delay
        self.attributes = lru_cache(maxsize=None)(self.road_attributes)
        self.travel_time = lru_cache(maxsize=None)(self.calculate_travel_time)
        self.angle = lru_cache(maxsize=None)(lambda previous, index: turn_angle(trip, previous, index))

    def road_attributes(self, way, direction):
        tags = self.trip.network.roads[way][1]
        nominal, source = speed(tags, direction)
        surface = tags.get("surface", "")
        factor = SURFACE_FACTOR.get(surface, 1)
        estimated = nominal * (1 - self.surface_weight * (1 - factor))
        lanes = lane_count(tags, direction)
        return tags, estimated, source, lanes

    def calculate_travel_time(self, index):
        edge = self.trip.edge(index)
        _, velocity, _, lanes = self.attributes(edge.way, edge.direction)
        signal = 0
        if self.delay and self.trip.passes_signal(edge):
            signal = self.delay
        lane = 0
        if lanes == 1:
            lane = edge.length / 1000 * self.lane_delay
        drive = edge.length * 3.6 / velocity
        return drive, signal, lane

    def turn_seconds(self, previous, index):
        if not self.turn_delay:
            return 0
        angle = self.angle(previous, index)
        seconds = self.turn_delay * angle / 90
        return seconds

    def seconds(self, previous, index):
        travel_seconds = sum(self.travel_time(index))
        turn_seconds = self.turn_seconds(previous, index)
        total_seconds = travel_seconds + turn_seconds
        return total_seconds

    def edge_cost(self, previous, index):
        if self.model == "distance":
            edge = self.trip.edge(index)
            return edge.length
        seconds = self.seconds(previous, index)
        return seconds

    def lower_bound(self, first, second):
        start, end = self.trip.position(first), self.trip.position(second)
        distance = hypot(end[0] - start[0], end[1] - start[1])
        if self.model == "distance":
            return distance
        seconds = distance * 3.6 / MAX_SPEED
        return seconds

def line_of_sight(trip, start_state, end_state):
    first, last = trip.position(trip.node(start_state)), trip.position(trip.node(end_state))
    length = hypot(last[0] - first[0], last[1] - first[1])
    if length < 0.001:
        return None
    parents = {}
    stack = [start_state]
    while stack:
        state = stack.pop()
        if state == end_state:
            chain = []
            while state != start_state:
                chain.append(state)
                state = parents[state]
            chain = tuple(reversed(chain))
            return chain
        point = trip.position(trip.node(state))
        fraction, _, _ = project(point, first, last)
        for index in trip.next_edges(state):
            if index == start_state or index in parents:
                continue
            target = trip.position(trip.node(index))
            part, dx, dy = project(target, first, last)
            if part <= fraction + EPSILON or part > 1 + EPSILON:
                continue
            if abs(dx * (target[1] - first[1]) - dy * (target[0] - first[0])) > 1e-6 * length:
                continue
            parents[index] = state
            stack.append(index)
    return None

def search(trip, cost, method):
    if method == "theta" and cost.model != "distance":
        raise ValueError("Обычный Theta* применяется только к расстоянию.")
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
            path.reverse()
            stats = {
                "search_ms": (perf_counter() - started) * 1000,
                "expanded": len(closed), "shortcut_checks": checks, "shortcuts": accepted,
            }
            return path, stats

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
                shortcut = line_of_sight(trip, ancestor, index)
                if shortcut is None:
                    continue
                candidate = best[ancestor]
                previous = ancestor
                for step in shortcut:
                    candidate += cost.edge_cost(previous, step)
                    previous = step
                if method == "theta" or candidate <= total + EPSILON:
                    total = candidate
                    parent, chain = ancestor, shortcut
            if total + EPSILON < best.get(index, float("inf")):
                best[index] = total
                parents[index] = parent, chain
                accepted += parent != state
                heuristic = 0
                if depth:
                    heuristic = cost.lower_bound(trip.node(index), trip.goal)
                heappush(queue, (total + heuristic, total, index))
    stats = {
        "search_ms": (perf_counter() - started) * 1000,
        "expanded": len(closed), "shortcut_checks": checks, "shortcuts": accepted,
    }
    return None, stats

def describe(trip, cost, path):
    length = 0
    for index in path:
        length += trip.edge(index).length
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
    equivalent_turns = 0
    angle_sum = 0
    for maneuver in maneuvers:
        equivalent_turns += maneuver["angle"] / 90
        angle_sum += maneuver["angle"]
    complexity = equivalent_turns / max(1, length / 1000)
    score = 100 / (1 + complexity)
    if cost.model == "distance":
        path_cost = length
    else:
        path_cost = seconds
    result = {
        "length_m": length, "time_s": seconds, "turns": len(maneuvers),
        "turn_delay_s": turn_seconds, "lane_delay_s": lane_seconds,
        "angle_sum": angle_sum,
        "score": score, "maneuvers": maneuvers,
        "maneuver_complexity": complexity,
        "signals": signals,
        "cost": path_cost,
        "points": points, "segments": segments,
    }
    return result

def routes(network, start, goal, model, delay=DEFAULT_SIGNAL_DELAY, surface_weight=1, methods=None, *,
           turn_delay=DEFAULT_TURN_DELAY, lane_delay=DEFAULT_LANE_DELAY):
    trip = TripGraph(network, start, goal)
    cost = Cost(trip, model, delay, surface_weight, turn_delay, lane_delay)
    common_cost = Cost(trip, "combined", delay, surface_weight, turn_delay, lane_delay)
    results = []
    for method in methods or METHODS:
        if method == "theta" and model != "distance":
            continue
        path, stats = search(trip, cost, method)
        result = {"method": method, **stats, "found": path is not None}
        if path is not None:
            result.update(describe(trip, cost, path))
            common_time = 0
            previous = -1
            for index in path:
                common_time += common_cost.seconds(previous, index)
                previous = index
            result["common_time_s"] = common_time
        results.append(result)
    reference = None
    for row in results:
        if row["method"] == "dijkstra" and row["found"]:
            reference = row
            break
    if reference:
        for row in results:
            if row["found"]:
                gap = row["cost"] - reference["cost"]
                row["gap_pct"] = 0
                if reference["cost"]:
                    row["gap_pct"] = gap * 100 / reference["cost"]
                row["optimal"] = abs(gap) < 1e-5
    result = {
        "start": trip.point(trip.start),
        "goal": trip.point(trip.goal),
        "routes": results,
    }
    return result
