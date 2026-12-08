import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import isfinite
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from roads import RoadGraph
from routing import DEFAULT_LANE_DELAY, DEFAULT_SIGNAL_DELAY, DEFAULT_TURN_DELAY, METHODS, MODELS, routes

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
FILES = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/map.js": ("map.js", "text/javascript"),
    "/vendor/leaflet.js": ("vendor/leaflet.js", "text/javascript"),
    "/vendor/leaflet.css": ("vendor/leaflet.css", "text/css"),
}

def map_data(graph):
    colors = {"motorway": "main", "trunk": "main", "primary": "main",
              "secondary": "medium", "tertiary": "medium"}
    layers = {"small": [], "medium": [], "main": []}
    for way, first, second in graph.segments:
        tags = graph.roads[way][1]
        kind = tags["highway"].removesuffix("_link")
        points = []
        for node in (first, second):
            points.append(graph.nodes[node][1::-1])
        layers[colors.get(kind, "small")].append(points)
    models = {}
    for key in ("distance", "time", "combined"):
        models[key] = MODELS[key]
    data = {
        "bounds": graph.data["bounds"], "water": graph.data["water"], "layers": layers,
        "models": models,
        "methods": METHODS,
    }
    return data

class Handler(BaseHTTPRequestHandler):
    def send_content(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200):
        self.send_content(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in FILES:
            name, mime = FILES[url.path]
            self.send_content((WEB / name).read_bytes(), mime + "; charset=utf-8")
        elif url.path == "/api/map":
            self.send_content(self.server.map_json, "application/json; charset=utf-8")
        elif url.path == "/api/routes":
            try:
                params = parse_qs(url.query)
                start = []
                for key in ("start_lat", "start_lon"):
                    start.append(float(params[key][0]))
                goal = []
                for key in ("goal_lat", "goal_lon"):
                    goal.append(float(params[key][0]))
                model = params.get("model", ["distance"])[0]
                delay = float(params.get("delay", [DEFAULT_SIGNAL_DELAY])[0])
                surface = float(params.get("surface", [1])[0])
                turn_delay = float(params.get("turn_delay", [DEFAULT_TURN_DELAY])[0])
                lane_delay = float(params.get("lane_delay", [DEFAULT_LANE_DELAY])[0])
                if (not all(map(isfinite, start + goal)) or model not in MODELS
                        or not (0 <= delay <= 90 and 0 <= surface <= 1
                                and 0 <= turn_delay <= 60 and 0 <= lane_delay <= 120)):
                    raise ValueError("Проверь координаты и параметры модели.")
                data = routes(self.server.graph, start, goal, model, delay, surface,
                              turn_delay=turn_delay, lane_delay=lane_delay)
                data["model"] = model
                data["delay_s"], data["surface_weight"] = delay, surface
                self.send_json(data)
            except (KeyError, ValueError) as error:
                self.send_json({"error": str(error)}, 400)
        else:
            self.send_error(404)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Локальное приложение. Запуск: python app.py.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    graph = RoadGraph()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.graph = graph
        server.map_json = json.dumps(map_data(graph), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        print(f"Карта Твери: http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
