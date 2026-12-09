const byId = id => document.getElementById(id);
const format = (value, digits = 1, minimumDigits = 0) => Number(value).toLocaleString("ru-RU", {
  minimumFractionDigits: minimumDigits,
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
const turnRenderer = L.svg({pane: "markerPane"});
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
    let html;
    let title;
    if (key === "start") {
      html = '<span class="pin map-pin green">А</span>';
      title = "Старт";
    } else {
      html = '<span class="pin map-pin orange">B</span>';
      title = "Финиш";
    }
    const icon = L.divIcon({
      className: "", iconSize: [28, 28], iconAnchor: [14, 14],
      html,
    });
    markers[key] = L.marker(point, {draggable: true, icon, title}).addTo(map);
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
      renderer: turnRenderer, interactive: false,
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
      let percent;
      if (Math.abs(route.gap_pct) < 0.001) {
        percent = "менее 0,001%";
      } else {
        percent = format(route.gap_pct, 3) + "%";
      }
      gap.textContent = "Отклонение от Дейкстры: " + percent;
      title.append(gap);
    }
    if (!route.found) {
      const message = row.insertCell();
      message.colSpan = 6;
      message.textContent = "Маршрут недоступен";
      return;
    }
    let dashArray = null;
    if (index !== 0) {
      dashArray = "9 " + (index * 5);
    }
    const line = L.polyline(route.points, {
      color: colors[route.method], weight: 9 - index * 1.6,
      dashArray,
      bubblingMouseEvents: false,
    }).addTo(lines);
    for (const value of [format(route.length_m / 1000, 3), format(route.time_s, 2, 2), route.signals, route.turns]) {
      row.insertCell().textContent = value;
    }
    const score = row.insertCell();
    score.textContent = format(route.score, 2, 2);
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
    row.insertCell().textContent = format(route.search_ms, 2, 2);
  });
}

async function calculate() {
  if (busy) return;
  let activeInputs = [];
  if (!parameters.hidden) {
    activeInputs = correctionInputs;
  }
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
