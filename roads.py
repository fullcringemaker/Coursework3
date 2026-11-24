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
    return next((tags[key] for key in ACCESS_KEYS if key in tags), None)

def oneway(tags):
    direction = next((tags[key] for key in ("oneway:motorcar", "oneway:motor_vehicle", "oneway")
                      if key in tags), None)
    if direction is None and (tags.get("junction") in {"roundabout", "circular"}
                              or tags["highway"] == "motorway"):
        return "yes"
    return direction

def project(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    square = dx * dx + dy * dy
    fraction = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / square if square else 0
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
        self.nodes = {int(ref): row for ref, row in self.data["nodes"].items()}
        self.roads = {int(ref): row for ref, row in self.data["roads"].items()}
        self.edges = []
        self.outgoing = defaultdict(list)
        self.segments = defaultdict(list)
        self.coordinates = {ref: self.xy(row) for ref, row in self.nodes.items()}
        self.signals = {
            ref: {"forward": 1, "backward": -1}.get(tags.get("traffic_signals:direction", tags.get("direction")), 0)
            for ref, (_, _, tags) in self.nodes.items() if tags.get("highway") == "traffic_signals"
        }
        self.restrictions = defaultdict(list)
        self.unused_rules = 0
        self._build()
        self._load_restrictions()

    def xy(self, point):
        lat, lon = point[:2]
        south, west, north, _ = self.data["bounds"]
        metres = 6371008.8 * pi / 180
        return (lon - west) * metres * cos((south + north) * pi / 360), (lat - south) * metres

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
                length = hypot(*(a - b for a, b in zip(self.coordinates[first], self.coordinates[second])))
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
        ways = {edge.way for edge in self.edges}
        for _, members, tags in self.data["restrictions"]:
            exceptions = set(tags.get("except", "").split(";"))
            if exceptions & {"motorcar", "motor_vehicle", "vehicle"}:
                continue
            kind = next((tags[key] for key in ("restriction:motorcar", "restriction:motor_vehicle",
                                              "restriction:vehicle", "restriction") if key in tags), "")
            via = [ref for typ, ref, role in members if role == "via" and typ == "n"]
            from_ways = {ref for typ, ref, role in members if role == "from" and typ == "w"} & ways
            to_ways = {ref for typ, ref, role in members if role == "to" and typ == "w"} & ways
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
                repeated = next((node for part, node in positions[segment] if abs(fraction - part) < 1e-7), None)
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
                points = order if edge.start == first else order[::-1]
                for (a, origin), (b, target) in zip(points, points[1:]):
                    part = Edge(origin, target, edge.way, edge.direction, edge.length * abs(b - a))
                    self.extra_outgoing[origin].append(len(network.edges) + len(self.extra_edges))
                    self.extra_edges.append(part)

    def edge(self, index):
        size = len(self.network.edges)
        return self.network.edges[index] if index < size else self.extra_edges[index - size]

    def passes_signal(self, edge):
        return edge.end != self.goal and self.network.signals.get(edge.end) in (0, edge.direction)

    def position(self, node):
        return self.coordinates[node] if node < 0 else self.network.coordinates[node]

    def point(self, node):
        return self.points[node] if node < 0 else self.network.nodes[node][:2]

    def node(self, state):
        return self.start if state < 0 else self.edge(state).end

    def next_edges(self, state):
        node = self.node(state)
        incoming = None if state < 0 else self.edge(state)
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
                if any(not self._allowed(kind, targets, incoming, outgoing) for kind, targets in rules):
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
