import argparse
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "data" / "tver.osm.json.gz"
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
    import osmium

    with osmium.io.Reader(str(source)) as reader:
        date = snapshot_date or reader.header().get("osmosis_replication_timestamp")

    south, west, north, east = BOUNDS
    nodes, roads, rules, water = {}, {}, [], []

    class TverExtract(osmium.SimpleHandler):
        def node(self, node):
            lat, lon = node.location.lat, node.location.lon
            if south <= lat <= north and west <= lon <= east:
                nodes[node.id] = [lat, lon, {k: v for k, v in node.tags if k in NODE_TAGS}]

        def way(self, way):
            kind = way.tags.get("highway", "")
            river = way.tags.get("waterway") == "river"
            water_area = way.tags.get("natural") == "water"
            if kind.removesuffix("_link") not in ROAD_TYPES and not river and not water_area:
                return
            refs = [n.ref for n in way.nodes]
            if not any(ref in nodes for ref in refs):
                return
            if kind.removesuffix("_link") in ROAD_TYPES:
                tags = {k: v for k, v in way.tags if k in WAY_TAGS}
                roads[way.id] = [refs, tags]
            elif water_area and refs[0] == refs[-1] and all(ref in nodes for ref in refs):
                water.append(["area", [nodes[ref][:2] for ref in refs]])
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
            members = [[m.type, m.ref, m.role] for m in relation.members]
            if any(kind == "w" and ref in roads for kind, ref, _ in members):
                rules.append([relation.id, members, tags])

    TverExtract().apply_file(str(source))
    used = {ref for refs, _ in roads.values() for ref in refs}
    data = {
        "city": "Тверь", "bounds": BOUNDS, "source": SOURCE,
        "date": date or "не указана в заголовке PBF",
        "nodes": {ref: row for ref, row in nodes.items() if ref in used},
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
