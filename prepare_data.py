import argparse
import gzip
import json
from pathlib import Path
import osmium
from roads import SNAPSHOT

SOURCE = (
    "https://download.openstreetmap.fr/extracts/russia/"
    "central_federal_district/tver_oblast-latest.osm.pbf"
)
BOUNDS = (56.78, 35.73, 56.94, 36.11)
ROAD_TYPES = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
    "residential", "living_street", "service", "road", "track",
}
WAY_TAGS = {
    "highway", "name", "oneway", "oneway:motorcar", "oneway:motor_vehicle",
    "junction", "access", "vehicle", "motor_vehicle", "motorcar", "maxspeed",
    "maxspeed:forward", "maxspeed:backward", "surface", "bridge", "tunnel",
    "layer", "lanes", "lanes:forward", "lanes:backward", "lanes:both_ways",
}
NODE_TAGS = {
    "highway", "barrier", "access", "vehicle", "motor_vehicle", "motorcar",
    "traffic_signals:direction", "direction",
}

def extract(source, output, snapshot_date):
    with osmium.io.Reader(str(source)) as reader:
        date = snapshot_date or reader.header().get("osmosis_replication_timestamp")

    south, west, north, east = BOUNDS
    nodes, roads, rules, water = {}, {}, [], []

    class TverExtract(osmium.SimpleHandler):
        def node(self, node):
            lat, lon = node.location.lat, node.location.lon
            if south <= lat <= north and west <= lon <= east:
                tags = {}
                for key, value in node.tags:
                    if key in NODE_TAGS:
                        tags[key] = value
                nodes[node.id] = [lat, lon, tags]

        def way(self, way):
            kind = way.tags.get("highway", "")
            river = way.tags.get("waterway") == "river"
            water_area = way.tags.get("natural") == "water"
            if kind.removesuffix("_link") not in ROAD_TYPES and not river and not water_area:
                return
            refs = []
            has_nodes = False
            for node in way.nodes:
                refs.append(node.ref)
                if node.ref in nodes:
                    has_nodes = True
            if not has_nodes:
                return
            if kind.removesuffix("_link") in ROAD_TYPES:
                tags = {}
                for key, value in way.tags:
                    if key in WAY_TAGS:
                        tags[key] = value
                roads[way.id] = [refs, tags]
            else:
                closed_water = False
                if water_area and refs[0] == refs[-1]:
                    closed_water = True
                    for ref in refs:
                        if ref not in nodes:
                            closed_water = False
                            break
                if closed_water:
                    points = []
                    for ref in refs:
                        points.append(nodes[ref][:2])
                    water.append(["area", points])
                elif river:
                    section = []
                    for ref in refs + [None]:
                        if ref in nodes:
                            section.append(nodes[ref][:2])
                        else:
                            if len(section) >= 2:
                                water.append(["river", section])
                            section = []

        def relation(self, relation):
            tags = dict(relation.tags)
            if tags.get("type") != "restriction":
                return
            members = []
            has_roads = False
            for member in relation.members:
                members.append([member.type, member.ref, member.role])
                if member.type == "w" and member.ref in roads:
                    has_roads = True
            if has_roads:
                rules.append([relation.id, members, tags])

    TverExtract().apply_file(str(source))
    used = set()
    for refs, _ in roads.values():
        for ref in refs:
            used.add(ref)
    road_nodes = {}
    for ref, row in nodes.items():
        if ref in used:
            road_nodes[ref] = row
    data = {
        "city": "Тверь", "bounds": BOUNDS, "source": SOURCE,
        "date": date or "не указана в заголовке PBF",
        "nodes": road_nodes,
        "roads": roads, "restrictions": rules, "water": water,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(output, "wt", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, separators=(",", ":"))
    print(f"{output}: {len(data['nodes'])} узлов, {len(roads)} линий дорог, {len(rules)} отношений.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Извлечение дорог Твери из регионального файла OSM PBF.")
    parser.add_argument("pbf", type=Path, help="Путь к региональному файлу .osm.pbf")
    parser.add_argument("--output", type=Path, default=SNAPSHOT)
    parser.add_argument("--date", help="Дата снимка, если в PBF отсутствует метка времени")
    args = parser.parse_args()
    extract(args.pbf, args.output, args.date)
