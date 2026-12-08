from collections import defaultdict
from dataclasses import dataclass
import gzip
import json
from math import cos, hypot, pi
from pathlib import Path

SNAPSHOT = Path(__file__).resolve().parent / "data" / "tver.osm.json.gz"
ACCESS_KEYS = ("motorcar", "motor_vehicle", "vehicle", "access")
ALLOWED = {"yes", "permissive", "designated", "official"}
OPEN_BARRIERS = {"entrance", "cattle_grid", "toll_booth", "border_control"}

def access(tags):
    for key in ACCESS_KEYS:
        if key in tags:
            return tags[key]
    return None

def oneway(tags):
    direction = None
    for key in ("oneway:motorcar", "oneway:motor_vehicle", "oneway"):
        if key in tags:
            direction = tags[key]
            break
    if direction is None and (tags.get("junction") in {"roundabout", "circular"} or tags["highway"] == "motorway"):
        return "yes"
    return direction

def project(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    square = dx * dx + dy * dy
    fraction = 0
    if square:
        offset_x = point[0] - start[0]
        offset_y = point[1] - start[1]
        fraction = (offset_x * dx + offset_y * dy) / square
    return fraction, dx, dy

@dataclass
class Edge:
    start: int
    end: int
    way: int
    direction: int
    length: float

class RoadGraph:
    def __init__(self, snapshot=SNAPSHOT):
        with gzip.open(snapshot, "rt", encoding="utf-8") as file:
            self.data = json.load(file)
        self.nodes = {}
        for ref, row in self.data["nodes"].items():
            self.nodes[int(ref)] = row
        self.roads = {}
        for ref, row in self.data["roads"].items():
            self.roads[int(ref)] = row
        self.edges = []
        self.outgoing = defaultdict(list)
        self.segments = defaultdict(list)
        self.coordinates = {}
        self.signals = {}
        for ref, row in self.nodes.items():
            self.coordinates[ref] = self.xy(row)
            tags = row[2]
            if tags.get("highway") == "traffic_signals":
                direction = tags.get("traffic_signals:direction", tags.get("direction"))
                if direction == "forward":
                    self.signals[ref] = 1
                elif direction == "backward":
                    self.signals[ref] = -1
                else:
                    self.signals[ref] = 0
        self.restrictions = defaultdict(list)
        self.unused_rules = 0
        self._build()
        self._load_restrictions()

    def xy(self, point):
        lat, lon = point[:2]
        south, west, north, _ = self.data["bounds"]
        metres = 6371008.8 * pi / 180
        x = (lon - west) * metres * cos((south + north) * pi / 360)
        y = (lat - south) * metres
        return x, y

    def _build(self):
        for way, (refs, tags) in self.roads.items():
            if access(tags) not in ALLOWED | {None} or tags["highway"] == "track" and access(tags) is None:
                continue
            direction = oneway(tags)
            if direction in {"reversible", "alternating"}:
                continue
            for first, second in zip(refs, refs[1:]):
                if first not in self.nodes or second not in self.nodes:
                    continue
                first_x, first_y = self.coordinates[first]
                second_x, second_y = self.coordinates[second]
                length = hypot(first_x - second_x, first_y - second_y)
                if length < 0.001:
                    continue
                key = (way, min(first, second), max(first, second))
                if direction != "-1":
                    self._add_edge(key, Edge(first, second, way, 1, length))
                if direction not in {"yes", "true", "1"}:
                    self._add_edge(key, Edge(second, first, way, -1, length))

    def _add_edge(self, key, edge):
        number = len(self.edges)
        self.segments[key].append(number)
        self.outgoing[edge.start].append(number)
        self.edges.append(edge)

    def _load_restrictions(self):
        ways = set()
        for edge in self.edges:
            ways.add(edge.way)
        for _, members, tags in self.data["restrictions"]:
            exceptions = set(tags.get("except", "").split(";"))
            if exceptions & {"motorcar", "motor_vehicle", "vehicle"}:
                continue
            kind = ""
            for key in ("restriction:motorcar", "restriction:motor_vehicle", "restriction:vehicle", "restriction"):
                if key in tags:
                    kind = tags[key]
                    break
            via = []
            from_ways = set()
            to_ways = set()
            for typ, ref, role in members:
                if role == "via" and typ == "n":
                    via.append(ref)
                if role == "from" and typ == "w":
                    from_ways.add(ref)
                if role == "to" and typ == "w":
                    to_ways.add(ref)
            from_ways = from_ways & ways
            to_ways = to_ways & ways
            if len(via) != 1 or not kind.startswith(("no_", "only_")):
                self.unused_rules += 1
                continue
            for way in from_ways:
                self.restrictions[via[0], way].append((kind, to_ways))

    def nearest_segment(self, latlon):
        point = self.xy(latlon)
        best = (150.0 ** 2, None, None)
        for way, first, second in self.segments:
            start, end = self.coordinates[first], self.coordinates[second]
            fraction, dx, dy = project(point, start, end)
            fraction = min(1, max(0, fraction))
            dx = point[0] - start[0] - dx * fraction
            dy = point[1] - start[1] - dy * fraction
            distance = dx * dx + dy * dy
            if distance < best[0]:
                best = (distance, (way, first, second), fraction)
        if best[1] is None:
            raise ValueError("Выбери точку в пределах 150 м от автомобильной дороги.")
        return best[1], best[2]

class TripGraph:
    def __init__(self, network, start, goal):
        self.network = network
        self.points = {}
        self.coordinates = {}
        self.extra_edges = []
        self.extra_outgoing = defaultdict(list)
        self.replaced = set()
        positions = defaultdict(list)
        ends = []
        for number, point in enumerate((start, goal), 1):
            segment, fraction = network.nearest_segment(point)
            _, first, second = segment
            if fraction < 1e-7:
                ends.append(first)
            elif fraction > 1 - 1e-7:
                ends.append(second)
            else:
                repeated = None
                for part, node in positions[segment]:
                    if abs(fraction - part) < 1e-7:
                        repeated = node
                        break
                if repeated is not None:
                    ends.append(repeated)
                    continue
                node = -number
                lat1, lon1, _ = network.nodes[first]
                lat2, lon2, _ = network.nodes[second]
                self.points[node] = [lat1 + (lat2 - lat1) * fraction, lon1 + (lon2 - lon1) * fraction]
                self.coordinates[node] = network.xy(self.points[node])
                positions[segment].append((fraction, node))
                ends.append(node)
        self.start, self.goal = ends
        for segment, splits in positions.items():
            _, first, second = segment
            order = [(0, first), *sorted(splits), (1, second)]
            for index in network.segments[segment]:
                edge = network.edges[index]
                self.replaced.add(index)
                if edge.start == first:
                    points = order
                else:
                    points = order[::-1]
                for (a, origin), (b, target) in zip(points, points[1:]):
                    part = Edge(origin, target, edge.way, edge.direction, edge.length * abs(b - a))
                    self.extra_outgoing[origin].append(len(network.edges) + len(self.extra_edges))
                    self.extra_edges.append(part)

    def edge(self, index):
        size = len(self.network.edges)
        if index < size:
            return self.network.edges[index]
        extra_index = index - size
        return self.extra_edges[extra_index]

    def passes_signal(self, edge):
        if edge.end == self.goal:
            return False
        signal_direction = self.network.signals.get(edge.end)
        if signal_direction == 0 or signal_direction == edge.direction:
            return True
        return False

    def position(self, node):
        if node < 0:
            return self.coordinates[node]
        return self.network.coordinates[node]

    def point(self, node):
        if node < 0:
            return self.points[node]
        point = self.network.nodes[node][:2]
        return point

    def node(self, state):
        if state < 0:
            return self.start
        edge = self.edge(state)
        return edge.end

    def next_edges(self, state):
        node = self.node(state)
        incoming = None
        if state >= 0:
            incoming = self.edge(state)
        if node >= 0:
            tags = self.network.nodes[node][2]
            barrier = tags.get("barrier")
            if access(tags) not in ALLOWED | {None}:
                return
            if barrier and barrier not in OPEN_BARRIERS and access(tags) not in ALLOWED:
                return
        for index in (*self.network.outgoing.get(node, ()), *self.extra_outgoing.get(node, ())):
            if index in self.replaced:
                continue
            if incoming is not None:
                outgoing = self.edge(index)
                if node < 0 and outgoing.direction != incoming.direction:
                    continue
                rules = self.network.restrictions.get((node, incoming.way), ())
                allowed = True
                for kind, targets in rules:
                    if not self._allowed(kind, targets, incoming, outgoing):
                        allowed = False
                        break
                if not allowed:
                    continue
            yield index

    @staticmethod
    def _allowed(kind, targets, incoming, outgoing):
        match = outgoing.way in targets
        if kind == "no_u_turn" and outgoing.way == incoming.way:
            match = match and outgoing.direction != incoming.direction
        if kind.startswith("only_"):
            if outgoing.way == incoming.way and kind == "only_straight_on":
                match = match and outgoing.direction == incoming.direction
            return match
        return not match
