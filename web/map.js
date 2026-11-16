const byId = id => document.getElementById(id);
const format = (value, digits = 1) => Number(value).toLocaleString("ru-RU", {
  maximumFractionDigits: digits,
});
const colors = {theta: "#08735d", theta_cost: "#155ac8", theta_two: "#9b36a3", dijkstra: "#a64e2a"};
const map = L.map("map", {preferCanvas: true, minZoom: 11, maxZoom: 19});
map.setView([56.858, 35.916], 13);
map.attributionControl.setPrefix(false);
map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>');
const markers = {};
const lines = L.layerGroup().addTo(map);
const turnMarkers = L.layerGroup().addTo(map);
const points = {};
const parameters = byId("parameters");
const correctionInputs = [...parameters.querySelectorAll("input")];
let selected = "start";
let metadata;
let busy = false;
let selectedScore = null;

function selectPoint(key) {
  selected = key;
  for (const kind of ["start", "goal"]) {
    byId(kind).classList.toggle("active", key === kind);
    byId(kind).setAttribute("aria-pressed", String(key === kind));
  }
}

function setPoint(key, point) {
  points[key] = point;
  if (markers[key]) {
    markers[key].setLatLng(point);
  } else {
    const icon = L.divIcon({
      className: "", iconSize: [28, 28], iconAnchor: [14, 14],
      html: key === "start" ? '<span class="pin map-pin green">А</span>' : '<span class="pin map-pin orange">B</span>',
    });
    markers[key] = L.marker(point, {draggable: true, icon, title: key === "start" ? "Старт" : "Финиш"}).addTo(map);
    markers[key].on("dragend", event => {
      const location = event.target.getLatLng();
      setPoint(key, [location.lat, location.lng]);
      resetResults();
    });
  }
  byId("calculate").disabled = busy || !points.start || !points.goal;
}

function resetResults() {
  lines.clearLayers();
  clearTurns();
  byId("details").hidden = true;
  byId("comparison").hidden = true;
  byId("error").hidden = true;
}

function clearTurns() {
  turnMarkers.clearLayers();
  if (selectedScore) selectedScore.setAttribute("aria-pressed", "false");
  selectedScore = null;
}

function toggleTurns(route, button) {
  const wasSelected = selectedScore === button;
  clearTurns();
  if (wasSelected) return;

  selectedScore = button;
  button.setAttribute("aria-pressed", "true");
  for (const turn of route.maneuvers) {
    L.circleMarker(turn.point, {
      radius: 6, color: "#fff", weight: 2, fillColor: "#a8482a", fillOpacity: 1,
      pane: "markerPane", interactive: false,
    }).bindTooltip(format(turn.angle) + "°", {permanent: true, direction: "top"})
      .addTo(turnMarkers);
  }
}

function showError(message) {
  byId("error").textContent = message;
  byId("error").hidden = false;
}

function showParameters() {
  parameters.hidden = byId("model").value !== "combined";
}

function pair(list, label, value) {
  const term = document.createElement("dt");
  const description = document.createElement("dd");
  term.textContent = label;
  description.textContent = value;
  list.append(term, description);
}

function inspectSegment(route, latlng) {
  const click = map.latLngToLayerPoint(latlng);
  let nearest = Infinity;
  let segment;
  route.segments.forEach((row, index) => {
    const first = map.latLngToLayerPoint(route.points[index]);
    const second = map.latLngToLayerPoint(route.points[index + 1]);
    const distance = L.LineUtil.pointToSegmentDistance(click, first, second);
    if (distance < nearest) {
      nearest = distance;
      segment = row;
    }
  });
  if (!segment) return;
  const list = byId("details-list");
  list.replaceChildren();
  pair(list, "Улица", segment.name);
  pair(list, "Класс дороги", segment.highway);
  pair(list, "Длина", format(segment.length_m) + " м");
  pair(list, "Скорость", format(segment.speed_kmh) + " км/ч");
  pair(list, "Источник", segment.speed_source);
  pair(list, "Покрытие", segment.surface);
  pair(list, "Полос в этом направлении", segment.lanes ?? "нет данных");
  pair(list, "Задержка на светофоре", format(segment.signal_delay_s) + " с");
  if (segment.turn_delay_s) pair(list, "Задержка при повороте", format(segment.turn_delay_s) + " с");
  if (segment.lane_delay_s) pair(list, "Задержка за полосность", format(segment.lane_delay_s, 2) + " с");
  byId("details").hidden = false;
}

function showResults(data) {
  byId("results").replaceChildren();
  byId("comparison").hidden = false;
  const any = data.routes.some(route => route.found);
  if (any) {
    const bounds = L.latLngBounds(data.start, data.goal);
    for (const route of data.routes) {
      if (route.found) for (const point of route.points) bounds.extend(point);
    }
    map.fitBounds(bounds, {padding: [65, 65], maxZoom: 16});
    markers.start.setLatLng(data.start);
    markers.goal.setLatLng(data.goal);
  }
  data.routes.forEach((route, index) => {
    const row = byId("results").insertRow();
    const title = row.insertCell();
    const label = document.createElement("label");
    const check = document.createElement("input");
    const dot = document.createElement("span");
    check.type = "checkbox";
    check.checked = route.found;
    check.disabled = !route.found;
    dot.className = "dot";
    dot.style.backgroundColor = colors[route.method];
    label.append(check, dot, metadata.methods[route.method]);
    title.append(label);
    if (route.found && route.optimal === false) {
      const gap = document.createElement("small");
      gap.className = "route-gap";
      const percent = Math.abs(route.gap_pct) < 0.001 ? "менее 0,001%" : format(route.gap_pct, 3) + "%";
      gap.textContent = "Отклонение от Дейкстры: " + percent;
      title.append(gap);
    }
    if (!route.found) {
      const message = row.insertCell();
      message.colSpan = 6;
      message.textContent = "Маршрут недоступен";
      return;
    }
    const line = L.polyline(route.points, {
      color: colors[route.method], weight: 9 - index * 1.6,
      dashArray: index === 0 ? null : "9 " + (index * 5),
      bubblingMouseEvents: false,
    }).addTo(lines);
    line.on("click", event => inspectSegment(route, event.latlng));
    for (const value of [format(route.length_m / 1000, 3), format(route.time_s / 60), route.signals, route.turns]) {
      row.insertCell().textContent = value;
    }
    const score = row.insertCell();
    score.textContent = format(route.score);
    let scoreButton;
    if (route.maneuvers.length) {
      scoreButton = document.createElement("button");
      scoreButton.type = "button";
      scoreButton.className = "score";
      scoreButton.textContent = score.textContent;
      scoreButton.title = "Показать повороты на карте";
      scoreButton.setAttribute("aria-label", score.textContent + " балла. Показать повороты на карте");
      scoreButton.setAttribute("aria-pressed", "false");
      scoreButton.addEventListener("click", () => toggleTurns(route, scoreButton));
      score.replaceChildren(scoreButton);
    }
    check.addEventListener("change", () => {
      if (check.checked) {
        lines.addLayer(line);
      } else {
        lines.removeLayer(line);
        if (scoreButton && selectedScore === scoreButton) clearTurns();
      }
      if (scoreButton) scoreButton.disabled = !check.checked;
    });
    row.insertCell().textContent = format(route.search_ms);
  });
}

async function calculate() {
  if (busy) return;
  const activeInputs = parameters.hidden ? [] : correctionInputs;
  if (activeInputs.some(input => !input.reportValidity())) return;
  busy = true;
  byId("calculate").disabled = true;
  byId("calculate").textContent = "Поиск маршрутов…";
  byId("model").disabled = true;
  for (const input of activeInputs) input.disabled = true;
  for (const marker of Object.values(markers)) marker.dragging.disable();
  resetResults();
  const query = new URLSearchParams({
    start_lat: points.start[0], start_lon: points.start[1],
    goal_lat: points.goal[0], goal_lon: points.goal[1],
    model: byId("model").value,
  });
  for (const input of activeInputs) query.set(input.id, input.value);
  try {
    const response = await fetch("/api/routes?" + query);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    showResults(data);
  } catch (error) {
    showError(error.message);
  } finally {
    busy = false;
    byId("calculate").disabled = false;
    byId("calculate").textContent = "Построить и сравнить";
    byId("model").disabled = false;
    for (const input of activeInputs) input.disabled = false;
    for (const marker of Object.values(markers)) marker.dragging.enable();
  }
}

async function initialize() {
  metadata = await fetch("/api/map").then(response => response.json());
  const [south, west, north, east] = metadata.bounds;
  map.setMaxBounds([[south - .02, west - .04], [north + .02, east + .04]]);
  for (const [kind, points] of metadata.water) {
    if (kind === "river") L.polyline(points, {color: "#9ec6d6", weight: 5, interactive: false}).addTo(map);
    else L.polygon(points, {color: "#a9cad7", fillOpacity: .63, weight: 1, interactive: false}).addTo(map);
  }
  const styles = {small: ["#aeb8b0", 1.05], medium: ["#809289", 1.7], main: ["#ad976e", 2.4]};
  for (const [kind, segments] of Object.entries(metadata.layers)) {
    const [color, weight] = styles[kind];
    L.geoJSON({type: "MultiLineString", coordinates: segments}, {style: {color, weight, interactive: false}}).addTo(map);
  }
  for (const [key, name] of Object.entries(metadata.models)) byId("model").add(new Option(name, key));
  map.on("click", event => {
    if (busy) return;
    setPoint(selected, [event.latlng.lat, event.latlng.lng]);
    resetResults();
  });
  byId("model").addEventListener("change", () => { showParameters(); resetResults(); });
  for (const input of correctionInputs) input.addEventListener("input", resetResults);
  for (const key of ["start", "goal"]) byId(key).addEventListener("click", () => selectPoint(key));
  byId("calculate").addEventListener("click", calculate);
}

initialize().catch(() => showError("Не удалось загрузить дорожную сеть."));
