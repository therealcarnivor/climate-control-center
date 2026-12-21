const CLIMATE_CENTER_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const CLIMATE_CENTER_HISTORY_MS = 12 * 60 * 60 * 1000;
const CLIMATE_CENTER_REFRESH_MS = 5 * 60 * 1000;
const CLIMATE_CENTER_MEDIA_CACHE_MS = 23 * 60 * 60 * 1000;
let ccChartSequence = 0;

function ccTemperatureColor(temperature, target) {
  if (!Number.isFinite(temperature) || !Number.isFinite(target)) return "#9d9690";
  const closeness = 1 - Math.min(Math.abs(temperature - target) / 3, 1);
  const far = [209, 157, 107], near = [184, 70, 49];
  return `rgb(${far.map((value, index) => Math.round(value + (near[index] - value) * closeness)).join(",")})`;
}

function ccHistoryValue(points, time, interpolate = false) {
  let low = 0, high = points.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (points[middle].time <= time) low = middle + 1;
    else high = middle;
  }
  const current = points[low - 1], next = points[low];
  if (!current || current.value === null) return null;
  if (!interpolate || !next || next.value === null || next.time === current.time) return current.value;
  const fraction = (time - current.time) / (next.time - current.time);
  return current.value + (next.value - current.value) * fraction * fraction * (3 - 2 * fraction);
}

const CLIMATE_CENTER_DEFAULTS = {
  occupancy: "input_boolean.occupancy",
  heating_schedule: "schedule.climate_scheduling_time_control",
  ac_schedule: "schedule.climate_scheduling_ac_time_control",
  boiler: "climate.utility_boiler_boiler_control",
  outdoor: "sensor.wittboy_outdoor_temperature",
  weather: "weather.home",
  systems: ["input_select.ac_system_a_mode", "input_select.ac_system_b_mode"],
  rooms: [
    { name: "Bedroom 1", radiator: "climate.b1_radiator", heat_target: "input_number.home_climate_target_temp_b1", heat_boost: "timer.boost_b1", running: "sensor.b1_radiator_running_state", ac: "climate.aircon_bedroom_1", ac_target: "input_number.home_climate_ac_target_temp_b1", ac_boost: "timer.boost_ac_b1", sensor: "sensor.b1_sensor_temperature", override: "input_boolean.ac_manual_override_b1", window: "binary_sensor.b1_window_left_sensor_contact" },
    { name: "Bedroom 2", radiator: "climate.b2_radiator", heat_target: "input_number.home_climate_target_temp_b2", heat_boost: "timer.boost_b2", running: "sensor.b2_radiator_running_state", ac: "climate.aircon_bedroom_2", ac_target: "input_number.home_climate_ac_target_temp_b2", ac_boost: "timer.boost_ac_b2", sensor: "sensor.b2_sensor_temperature", override: "input_boolean.ac_manual_override_b2" },
    { name: "Bedroom 3", radiator: "climate.b3_radiator", heat_target: "input_number.home_climate_target_temp_b3", heat_boost: "timer.boost_b3", running: "sensor.b3_radiator_running_state", ac: "climate.aircon_bedroom_3", ac_target: "input_number.home_climate_ac_target_temp_b3", ac_boost: "timer.boost_ac_b3", sensor: "sensor.b3_sensor_temperature", override: "input_boolean.ac_manual_override_b3" },
    { name: "Bedroom 4", radiator: "climate.b4_radiator", heat_target: "input_number.home_climate_target_temp_b4", heat_boost: "timer.boost_b4", running: "sensor.b4_radiator_running_state", ac: "climate.aircon_bedroom_4", ac_target: "input_number.home_climate_ac_target_temp_b4", ac_boost: "timer.boost_ac_b4", sensor: "sensor.b4_sensor_temperature", override: "input_boolean.ac_manual_override_b4" },
    { name: "Music room", radiator: "climate.music_room_radiator", heat_target: "input_number.home_climate_target_temp_music_room", heat_boost: "timer.boost_music_room", running: "sensor.music_room_radiator_running_state" },
    { name: "Living room", radiator: "climate.living_room_radiator", heat_target: "input_number.home_climate_target_temp_living_room", heat_boost: "timer.boost_living_room", running: "sensor.living_room_radiator_running_state" },
    { name: "Dining room", radiator: "climate.dining_room_radiator", heat_target: "input_number.home_climate_target_temp_dining_room", heat_boost: "timer.boost_dining_room", running: "sensor.dining_room_radiator_running_state" },
    { name: "Kitchen", radiator: "climate.kitchen_radiator", heat_target: "input_number.home_climate_target_temp_kitchen", heat_boost: "timer.boost_kitchen", running: "sensor.kitchen_radiator_running_state" },
    { name: "Mum's office", radiator: "climate.mums_office_radiator", heat_target: "input_number.home_climate_target_temp_mums_office", heat_boost: "timer.boost_mums_office", running: "sensor.mums_office_radiator_running_state" },
    { name: "Cinema", radiator: "climate.cinema_radiator", heat_target: "input_number.home_climate_target_temp_cinema", heat_boost: "timer.boost_cinema", running: "sensor.cinema_radiator_running_state" },
    { name: "Bathroom", radiator: "climate.bathroom_radiator", heat_target: "input_number.home_climate_target_temp_bathroom_radiator", heat_boost: "timer.boost_bathroom", running: "sensor.bathroom_radiator_running_state" },
    { name: "Loft", ac: "climate.aircon_loft", ac_target: "input_number.home_climate_target_temp_loft_room", ac_boost: "timer.boost_loft_room", sensor: "sensor.loft_room_sensor_temperature", override: "input_boolean.ac_manual_override_loft" },
  ],
};

const ccEscape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[c]);

function ccUpdateNode(current, next) {
  if (current.nodeType !== next.nodeType || current.nodeName !== next.nodeName) {
    current.replaceWith(next.cloneNode(true));
    return;
  }
  if (current.nodeType === 3) {
    if (current.nodeValue !== next.nodeValue) current.nodeValue = next.nodeValue;
    return;
  }
  if (current.nodeType !== 1) return;
  for (const attr of [...current.attributes]) {
    if (current.nodeName === "DETAILS" && attr.name === "open") continue;
    if (!next.hasAttribute(attr.name)) current.removeAttribute(attr.name);
  }
  for (const attr of next.attributes) {
    if (current.getAttribute(attr.name) !== attr.value) current.setAttribute(attr.name, attr.value);
  }
  for (let index = 0; index < next.childNodes.length; index++) {
    if (current.childNodes[index]) ccUpdateNode(current.childNodes[index], next.childNodes[index]);
    else current.appendChild(next.childNodes[index].cloneNode(true));
  }
  while (current.childNodes.length > next.childNodes.length) current.lastChild.remove();
  if ((current.nodeName === "INPUT" || current.nodeName === "SELECT") && current.value !== next.value) {
    current.value = next.value;
  }
}

class ClimateControlCenter extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = "home";
    this._room = 0;
    this._history = {};
    this._historyWindow = null;
    this._historyLoading = false;
    this._historyError = "";
    this._historyRequest = 0;
    this._schedules = {};
    this._scheduleErrors = {};
    this._scheduleLoading = false;
    this._scheduleRequest = 0;
    this._nextScheduleCache = null;
    this._schedule = null;
    this._scheduleSnapshot = null;
    this._scheduleKind = "heating";
    this._error = "";
    this._loading = false;
    this._busy = false;
    this._areaPictures = new Map();
    this._failedAreaImages = new Set();
    this._areaRegistryKey = "";
    this.shadowRoot.addEventListener("click", (event) => this._click(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
    this.shadowRoot.addEventListener("error", (event) => {
      if (!event.target.classList?.contains("area-picture")) return;
      this._failedAreaImages.add(event.target.getAttribute("src"));
      this._render();
    }, true);
  }

  connectedCallback() {
    this._startData();
  }

  disconnectedCallback() {
    clearInterval(this._refreshTimer);
    this._refreshTimer = undefined;
    clearInterval(this._clockTimer);
    this._clockTimer = undefined;
    this._historyRequest++;
    this._scheduleRequest++;
    this._historyLoading = false;
    this._scheduleLoading = false;
  }

  _startData() {
    if (!this.isConnected || !this._config || !this._hass) return;
    this._resolveAreaPictures();
    if (this._refreshTimer) return;
    void this._refreshSchedules();
    void this._refreshHistory();
    this._refreshTimer = setInterval(() => {
      if (!this._schedule && !this._busy) void this._refreshSchedules();
      void this._refreshHistory();
      this._resolveAreaPictures();
    }, CLIMATE_CENTER_REFRESH_MS);
    if (!this._clockTimer) this._clockTimer = setInterval(() => {
      if (this._tab === "schedules") this._updateScheduleNow();
    }, 30000);
  }

  setConfig(config) {
    this._config = { ...CLIMATE_CENTER_DEFAULTS, ...config };
    if (!Array.isArray(this._config.rooms)) throw new Error("rooms must be a list");
    this._room = Math.min(this._room, Math.max(0, this._config.rooms.length - 1));
    if (this._refreshTimer) {
      clearInterval(this._refreshTimer);
      this._refreshTimer = undefined;
      this._historyRequest++;
      this._scheduleRequest++;
      this._historyLoading = false;
      this._scheduleLoading = false;
    }
    this._history = {};
    this._historyWindow = null;
    this._schedules = {};
    this._scheduleErrors = {};
    this._nextScheduleCache = null;
    this._render();
    this._startData();
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    const areaKey = JSON.stringify(Object.values(hass.areas || {}).map((area) => [area.area_id, area.name, area.picture]));
    const areasChanged = this._areaRegistryKey !== areaKey;
    this._areaRegistryKey = areaKey;
    if (!this._schedule && !this._busy && (!previous || areasChanged || this._watchedEntities().some((id) => previous.states?.[id] !== hass.states?.[id]))) {
      this._render();
    }
    if (this._tab === "schedules") this._updateScheduleNow();
    this._startData();
  }

  _watchedEntities() {
    if (!this._config) return [];
    const { occupancy, heating_schedule, ac_schedule, boiler, outdoor, weather, systems, rooms } = this._config;
    return [occupancy, heating_schedule, ac_schedule, boiler, outdoor, weather, ...systems,
      ...rooms.flatMap((room) => [room.radiator, room.heat_target, room.heat_boost, room.running,
        room.ac, room.ac_target, room.ac_boost, room.sensor, room.override, room.window])].filter(Boolean);
  }

  getCardSize() { return 12; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: 10, min_rows: 6 }; }
  static getStubConfig() { return {}; }

  _state(id) { return id && this._hass?.states?.[id]; }
  _value(id) { return this._state(id)?.state ?? "unavailable"; }
  _available(id) { return !!this._state(id) && !["unknown", "unavailable"].includes(this._value(id)); }
  _name(id) { return this._state(id)?.attributes?.friendly_name || id; }
  _areaForRoom(room) {
    const areas = this._hass?.areas || {};
    if (room.area_id) return areas[room.area_id];
    const name = String(room.name || "").trim().toLocaleLowerCase();
    const matches = Object.values(areas).filter((area) => String(area.name || "").trim().toLocaleLowerCase() === name);
    return matches.length === 1 ? matches[0] : undefined;
  }

  _areaPicture(room) {
    const picture = this._areaForRoom(room)?.picture;
    if (!picture || typeof picture !== "string") return {};
    const cached = picture.startsWith("media-source://") ? this._areaPictures.get(picture) : null;
    if (cached?.error) return { error: cached.error };
    const url = cached?.url || (picture.startsWith("media-source://") ? null : picture);
    if (!url) return {};
    const resolved = typeof this._hass?.hassUrl === "function" ? this._hass.hassUrl(url) : url;
    return this._failedAreaImages.has(resolved) ? { error: "The area image could not be loaded." } : { url: resolved };
  }

  _resolveAreaPictures() {
    const pictures = new Set(this._config.rooms.map((room) => this._areaForRoom(room)?.picture)
      .filter((picture) => typeof picture === "string" && picture.startsWith("media-source://")));
    for (const picture of pictures) {
      const cached = this._areaPictures.get(picture);
      if (cached?.loading || (cached && Date.now() - cached.time < (cached.error ? CLIMATE_CENTER_REFRESH_MS : CLIMATE_CENTER_MEDIA_CACHE_MS))) continue;
      this._areaPictures.set(picture, { loading: true, url: cached?.url });
      void this._loadAreaPicture(picture);
    }
  }

  async _loadAreaPicture(picture) {
    try {
      const result = await this._hass.callWS({ type: "media_source/resolve_media", media_content_id: picture });
      if (typeof result?.url !== "string" || !result.url) throw new Error("Home Assistant returned no image URL.");
      this._areaPictures.set(picture, { url: result.url, time: Date.now() });
    } catch (error) {
      this._areaPictures.set(picture, { error: error?.message || String(error), time: Date.now() });
    }
    if (this.isConnected && this._tab === "home" && !this._schedule && !this._busy) this._render();
  }

  _temperature(value) {
    const number = Number(value);
    return value !== undefined && value !== null && value !== "" && Number.isFinite(number) ? `${number.toFixed(1)}°` : "—";
  }

  _roomTemperature(room) {
    return this._temperature(this._roomTemperatureValue(room));
  }

  _roomTemperatureValue(room) {
    const id = room.sensor || room.radiator;
    if (!this._available(id)) return null;
    const value = room.sensor ? this._value(id) : this._state(id)?.attributes?.current_temperature;
    if (value === undefined || value === null || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  async _refreshSchedules() {
    if (this._scheduleLoading || this._schedule || this._busy) return;
    const request = ++this._scheduleRequest;
    const entries = [["heating", this._config.heating_schedule], ["ac", this._config.ac_schedule]];
    this._scheduleLoading = true;
    this._render();
    const results = await Promise.allSettled(entries.map(async ([, entityId]) => {
      const result = await this._hass.callWS({
        type: "call_service", domain: "schedule", service: "get_schedule",
        target: { entity_id: entityId }, return_response: true,
      });
      const schedule = result?.response?.[entityId];
      if (!schedule || typeof schedule !== "object") throw new Error(`No schedule returned for ${entityId}.`);
      return schedule;
    }));
    if (request !== this._scheduleRequest) return;
    for (let i = 0; i < entries.length; i++) {
      const [kind] = entries[i];
      if (results[i].status === "fulfilled") {
        this._schedules[kind] = results[i].value;
        delete this._scheduleErrors[kind];
      } else {
        delete this._schedules[kind];
        this._scheduleErrors[kind] = results[i].reason?.message || String(results[i].reason);
      }
    }
    this._nextScheduleCache = null;
    this._scheduleLoading = false;
    if (!this._schedule && !this._busy) this._render();
  }

  async _refreshHistory() {
    if (this._historyLoading) return;
    const ids = [...new Set([this._config.boiler, ...this._config.rooms.flatMap((room) =>
      [room.radiator, room.ac, room.sensor, room.heat_target, room.ac_target])].filter(Boolean))];
    if (!ids.length) return;
    const request = ++this._historyRequest;
    const end = Date.now();
    const start = end - CLIMATE_CENTER_HISTORY_MS;
    this._historyLoading = true;
    if (!this._schedule && !this._busy) this._render();
    try {
      const path = `history/period/${encodeURIComponent(new Date(start).toISOString())}?filter_entity_id=${encodeURIComponent(ids.join(","))}&end_time=${encodeURIComponent(new Date(end).toISOString())}&significant_changes_only=0`;
      const result = await this._hass.callApi("GET", path);
      if (!Array.isArray(result)) throw new Error("Home Assistant returned an invalid history response.");
      const history = {};
      for (const series of result) {
        if (Array.isArray(series) && series[0]?.entity_id) history[series[0].entity_id] = series;
      }
      if (request !== this._historyRequest) return;
      this._history = history;
      this._historyWindow = { start, end };
      this._historyError = "";
    } catch (error) {
      if (request !== this._historyRequest) return;
      this._historyError = error?.message || String(error);
    } finally {
      if (request === this._historyRequest) {
        this._historyLoading = false;
        if (!this._schedule && !this._busy) this._render();
      }
    }
  }

  _historySeries(id) {
    return this._history[id] || [];
  }

  _modeHistory(id) {
    if (!id) return [];
    return this._historySeries(id).map((item) => {
      const state = item.state;
      const value = state === "off" ? false : ["heat", "cool", "heat_cool", "auto", "dry", "fan_only"].includes(state) ? true : null;
      return { time: Date.parse(item.last_updated || item.last_changed), value };
    }).filter((point) => Number.isFinite(point.time))
      .sort((a, b) => a.time - b.time)
      .filter((point, index, points) => !index || point.value !== points[index - 1].value);
  }

  _chart(room, { comfort = false } = {}) {
    const currentTargets = comfort ? [
      { label: "Heat", id: room.heat_target, css: "current-heat-target" },
      { label: "AC", id: room.ac_target, css: "current-ac-target" },
    ].filter((target) => this._available(target.id) && this._value(target.id) !== "" && Number.isFinite(Number(this._value(target.id))))
      .map((target) => ({ ...target, value: Number(this._value(target.id)) })) : [];
    const targetMetrics = currentTargets.map((target) => `<span class="comfort-metric ${target.css}">${target.label} now ${ccEscape(this._temperature(target.value))}</span>`).join("");
    const targetNote = targetMetrics ? `<div class="comfort-metrics">${targetMetrics}</div><div class="current-target-note">Dotted guides show current targets, not past settings.</div>` : "";
    if (!this._historyWindow) return `<div class="chart-empty">${this._historyLoading ? "Loading recent history…" : "History unavailable"}</div>${targetNote}`;
    const { start, end } = this._historyWindow;
    const series = [
      { label: "Area", id: room.sensor || room.radiator, attr: room.sensor ? null : "current_temperature", css: "room-line" },
      { label: "Heat target", id: room.heat_target, attr: null, css: "heat-line" },
      { label: "AC target", id: room.ac_target, attr: null, css: "ac-line" },
    ].filter((line) => line.id).map((line) => ({
      ...line,
      points: this._historySeries(line.id).map((item) => {
        const raw = line.attr ? item.attributes?.[line.attr] : item.state;
        const value = raw === undefined || raw === null || raw === "" || ["unavailable", "unknown"].includes(item.state) ? null : Number(raw);
        const time = Date.parse(item.last_updated || item.last_changed);
        return { time, value: Number.isFinite(value) ? value : null };
      }).filter((point) => Number.isFinite(point.time) && point.time <= end).sort((a, b) => a.time - b.time),
    }));
    const values = series.flatMap((line) => line.points.map((point) => point.value).filter((value) => value !== null));
    if (!values.length) return `<div class="chart-empty">No recorded temperature data for this period.</div>${targetNote}`;
    const scaleValues = [...values, ...currentTargets.map((target) => target.value)];
    const min = Math.floor(scaleValues.reduce((smallest, value) => Math.min(smallest, value), Infinity) - 1);
    const max = Math.ceil(scaleValues.reduce((largest, value) => Math.max(largest, value), -Infinity) + 1);
    const x = (time) => 4 + Math.max(0, Math.min(1, (time - start) / (end - start))) * 592;
    const y = (value) => 92 - ((value - min) / (max - min)) * 80;
    const area = series.find((line) => line.css === "room-line");
    const heatTargets = series.find((line) => line.css === "heat-line")?.points || [];
    const acTargets = series.find((line) => line.css === "ac-line")?.points || [];
    const heatModes = this._modeHistory(room.radiator);
    const acModes = this._modeHistory(room.ac);
    const areaPoints = area?.points || [];
    const observed = comfort ? areaPoints.filter((point) => point.time >= start && point.value !== null).map((point) => point.value) : [];
    const initial = comfort ? ccHistoryValue(areaPoints, start) : null;
    if (initial !== null) observed.push(initial);
    const low = observed.length ? observed.reduce((smallest, value) => Math.min(smallest, value), Infinity) : null;
    const high = observed.length ? observed.reduce((largest, value) => Math.max(largest, value), -Infinity) : null;
    const range = low !== null && high !== null
      ? `<rect class="comfort-range" x="4" y="${y(high).toFixed(2)}" width="592" height="${(y(low) - y(high)).toFixed(2)}"></rect><path class="comfort-bound" d="M4 ${y(high).toFixed(2)}H596 M4 ${y(low).toFixed(2)}H596"></path>`
      : "";
    const rangeMetrics = low !== null && high !== null
      ? `<span class="comfort-metric low">12h low ${ccEscape(this._temperature(low))}</span><span class="comfort-metric high">12h high ${ccEscape(this._temperature(high))}</span>`
      : "";
    const guides = currentTargets.map((target) => `<path class="current-target-guide ${target.css}" d="M4 ${y(target.value).toFixed(2)}H596"></path>`).join("");
    const gradientId = `cc-temperature-${++ccChartSequence}`;
    const sampleTimes = new Set([start, end]);
    for (let time = start; time < end; time += 15 * 60000) sampleTimes.add(time);
    for (const point of areaPoints) if (point.time > start && point.time < end) sampleTimes.add(point.time);
    const changes = new Set([...heatTargets, ...acTargets, ...heatModes, ...acModes].map((point) => point.time));
    for (let index = 0; index < areaPoints.length; index++) {
      if (areaPoints[index].value === null || areaPoints[index - 1]?.value === null) changes.add(areaPoints[index].time);
    }
    for (const time of changes) if (time > start && time < end) sampleTimes.add(time);
    const colorAt = (time) => {
      const heatOn = room.radiator ? ccHistoryValue(heatModes, time) : false;
      const acOn = room.ac ? ccHistoryValue(acModes, time) : false;
      if (heatOn === null || acOn === null || (!heatOn && !acOn)) return ccTemperatureColor(null, null);
      const targets = [];
      if (heatOn) targets.push(ccHistoryValue(heatTargets, time));
      if (acOn) targets.push(ccHistoryValue(acTargets, time));
      if (targets.some((target) => target === null)) return ccTemperatureColor(null, null);
      return ccTemperatureColor(ccHistoryValue(areaPoints, time, true), Math.max(...targets));
    };
    const stops = [...sampleTimes].sort((a, b) => a - b).map((time) => {
      const offset = (time - start) / (end - start) * 100;
      const stop = (color) => `<stop offset="${offset}%" stop-color="${color}"></stop>`;
      return (changes.has(time) && time > start ? stop(colorAt(time - 1)) : "") + stop(colorAt(time));
    }).join("");
    const lines = [...series].sort((a, b) => ["ac-line", "heat-line", "room-line"].indexOf(a.css) - ["ac-line", "heat-line", "room-line"].indexOf(b.css)).map((line) => {
      let path = "";
      for (let i = 0; i < line.points.length; i++) {
        const point = line.points[i];
        if (point.value === null) continue;
        const from = Math.max(start, point.time);
        const next = line.points[i + 1];
        const to = Math.min(end, next?.time ?? end);
        if (to < start || to < from) continue;
        if (line.css === "room-line" && next?.value !== null && next?.time <= end) {
          const fraction = next.time === point.time ? 1 : (from - point.time) / (next.time - point.time);
          const eased = fraction * fraction * (3 - 2 * fraction);
          const fromValue = point.value + (next.value - point.value) * eased;
          const controlValue = fromValue + (next.value - point.value) * 2 * fraction * (1 - fraction) ** 2;
          const width = x(to) - x(from);
          path += `M${x(from).toFixed(1)} ${y(fromValue).toFixed(1)}C${(x(from) + width / 3).toFixed(1)} ${y(controlValue).toFixed(1)} ${(x(from) + 2 * width / 3).toFixed(1)} ${y(next.value).toFixed(1)} ${x(to).toFixed(1)} ${y(next.value).toFixed(1)} `;
        } else {
          path += `M${x(from).toFixed(1)} ${y(point.value).toFixed(1)}H${x(to).toFixed(1)} `;
          if (line.css !== "room-line" && next?.value !== null && next?.time <= end) path += `V${y(next.value).toFixed(1)} `;
        }
      }
      return path ? `<path class="${line.css}" d="${path}"${line.css === "room-line" ? ` style="stroke:url(#${gradientId})"` : ""}></path>` : "";
    }).join("");
    const legend = series.filter((line) => line.points.some((point) => point.value !== null))
      .map((line) => `<span><i class="${line.css}"></i>${line.label}</span>`).join("");
    const comparison = "Colour: enabled target (highest if both) · pale: far · deep: close · grey: off or unavailable";
    const timeZone = this._hass?.config?.time_zone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    const formatter = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    const ticks = Array.from({ length: 5 }, (_, index) => `<span>${ccEscape(formatter.format(new Date(start + (end - start) * index / 4)))}</span>`).join("");
    const scale = Array.from({ length: 5 }, (_, index) => `<span style="top:${12 + index * 20}%">${Number((max - (max - min) * index / 4).toFixed(2))}°</span>`).join("");
    return `${rangeMetrics || targetMetrics ? `<div class="comfort-metrics">${rangeMetrics}${targetMetrics}</div>` : ""}<div class="graph"><div class="graph-scale">${scale}</div><svg viewBox="0 0 600 100" preserveAspectRatio="none" role="img" aria-label="Area and target temperature history over 12 hours"><defs><linearGradient id="${gradientId}" gradientUnits="userSpaceOnUse" x1="4" y1="0" x2="596" y2="0">${stops}</linearGradient></defs>${range}<path class="graph-grid" d="M4 12H596 M4 32H596 M4 52H596 M4 72H596 M4 92H596 M4 12V92 M152 12V92 M300 12V92 M448 12V92 M596 12V92"></path>${guides}${lines}</svg></div><div class="graph-times" aria-label="Times in ${ccEscape(timeZone)}">${ticks}</div><div class="graph-footer"><div class="graph-key">${legend}</div></div><div class="chart-comparison">${comparison}</div>${currentTargets.length ? `<div class="current-target-note">Dotted guides show current targets, not past settings.</div>` : ""}`;
  }

  _activity(id, label) {
    if (!id) return "";
    if (!this._historyWindow) return `<div class="activity-row"><span>${ccEscape(label)}</span><div class="activity-track"></div></div>`;
    const { start, end } = this._historyWindow;
    const points = this._historySeries(id).slice().sort((a, b) => Date.parse(a.last_updated || a.last_changed) - Date.parse(b.last_updated || b.last_changed));
    const segments = points.map((point, index) => {
      const from = Math.max(start, Date.parse(point.last_updated || point.last_changed));
      const to = Math.min(end, index + 1 < points.length ? Date.parse(points[index + 1].last_updated || points[index + 1].last_changed) : end);
      if (!Number.isFinite(from) || !Number.isFinite(to) || to <= from) return "";
      const state = ["unknown", "unavailable"].includes(point.state) ? "unknown" : point.attributes?.hvac_action || (point.state === "off" ? "off" : "unknown");
      const color = state === "heating" ? "hot" : state === "cooling" ? "cold" : ["idle", "off"].includes(state) ? "idle" : "unknown";
      return `<span class="segment ${color}" style="left:${(from - start) / (end - start) * 100}%;width:${(to - from) / (end - start) * 100}%" title="${ccEscape(state)}"></span>`;
    }).join("");
    return `<div class="activity-row"><span>${ccEscape(label)}</span><div class="activity-track" aria-label="${ccEscape(label)} activity over 12 hours">${segments}</div></div>`;
  }

  _scheduleOutlook(kind) {
    const schedule = this._schedules[kind];
    if (!schedule) return `<div class="outlook-message">${this._scheduleLoading ? "Loading schedule…" : this._scheduleErrors[kind] ? "Schedule unavailable" : "No schedule data"}</div>`;
    const timeZone = this._hass?.config?.time_zone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    const start = Math.floor(Date.now() / 60000) * 60000;
    const cacheKey = `${start}|${timeZone}|${kind}|${JSON.stringify(schedule)}`;
    if (this._nextScheduleCache?.[kind]?.key === cacheKey) return this._nextScheduleCache[kind].markup;
    const formatter = new Intl.DateTimeFormat("en-US", { timeZone, weekday: "long", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    const blocks = [];
    for (let minute = 0; minute < 720; minute++) {
      const parts = Object.fromEntries(formatter.formatToParts(new Date(start + minute * 60000)).map((part) => [part.type, part.value]));
      const time = `${parts.hour}:${parts.minute}`;
      const active = (schedule[parts.weekday.toLowerCase()] || []).some((block) => time >= block.from.slice(0, 5) && time < block.to.slice(0, 5));
      if (active && (minute === 0 || !blocks.length || blocks[blocks.length - 1].end !== minute)) blocks.push({ start: minute, end: minute + 1 });
      else if (active) blocks[blocks.length - 1].end++;
    }
    const timeLabel = (minute) => new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(start + minute * 60000));
    const ranges = blocks.length ? blocks.map((block) => `${block.start === 0 ? "Now" : timeLabel(block.start)}–${timeLabel(block.end)}${block.end === 720 ? "+" : ""}`).join(" · ") : "No scheduled window";
    const markup = `<div><div class="outlook-track">${blocks.map((block) => `<span class="${kind === "heating" ? "hot" : "cold"}" style="left:${block.start / 720 * 100}%;width:${(block.end - block.start) / 720 * 100}%"></span>`).join("")}</div><div class="outlook-times">${ccEscape(ranges)}</div></div>`;
    this._nextScheduleCache ||= {};
    this._nextScheduleCache[kind] = { key: cacheKey, markup };
    return markup;
  }

  _entityButton(id, label) {
    if (!id) return "";
    return `<button class="entity" data-action="more" data-id="${ccEscape(id)}"><span>${ccEscape(label || this._name(id))}</span><b>${ccEscape(this._value(id))}</b></button>`;
  }

  _control(room, kind) {
    const isHeat = kind === "heat";
    const device = room[isHeat ? "radiator" : "ac"];
    const target = room[isHeat ? "heat_target" : "ac_target"];
    const boost = room[isHeat ? "heat_boost" : "ac_boost"];
    if (!device) return "";
    const state = this._state(device);
    const action = state?.attributes?.hvac_action || state?.state || "unavailable";
    const helper = this._state(target);
    const validTarget = this._available(target) && Number.isFinite(Number(helper?.state));
    const active = this._value(boost) === "active";
    return `<section class="device ${isHeat ? "heat" : "cool"}">
      <div class="device-top"><div><span class="eyebrow">${isHeat ? "RADIATOR" : "AIR CONDITIONING"}</span><div class="status"><i></i>${ccEscape(action)}</div></div><button class="icon-btn" data-action="more" data-id="${ccEscape(device)}" aria-label="Device details">↗</button></div>
      <div class="target"><div><span class="muted">Target</span><strong>${validTarget ? ccEscape(this._temperature(helper.state)) : "—"}</strong></div><div class="stepper"><button data-action="adjust" data-id="${ccEscape(target)}" data-delta="-1" aria-label="Decrease target" ${validTarget ? "" : "disabled"}>−</button><button data-action="adjust" data-id="${ccEscape(target)}" data-delta="1" aria-label="Increase target" ${validTarget ? "" : "disabled"}>+</button></div></div>
      <button class="boost ${active ? "active" : ""}" data-action="boost" data-id="${ccEscape(boost)}" ${this._available(boost) ? "" : "disabled"}>${active ? "■  End boost" : "↗  Start boost"}<span>${active ? "Running" : "Timer default"}</span></button>
      ${isHeat ? this._entityButton(room.running, "Running state") : `${this._entityButton(room.override, "Manual override")}${this._entityButton(room.window, "Window")}`}
    </section>`;
  }

  _header() {
    const heat = this._value(this._config.heating_schedule);
    const ac = this._value(this._config.ac_schedule);
    const boiler = this._state(this._config.boiler);
    return `<header><div><div class="eyebrow brand">HOME / CLIMATE</div><h1>Climate control<span>.</span></h1><p>Your home, in its comfort zone.</p></div><div class="header-pills"><button class="pill" data-action="more" data-id="${ccEscape(this._config.occupancy)}"><i class="${this._value(this._config.occupancy) === "on" ? "on" : ""}"></i> ${this._value(this._config.occupancy) === "on" ? "Home" : ccEscape(this._value(this._config.occupancy))}</button><button class="pill" data-action="more" data-id="${ccEscape(this._config.boiler)}">Boiler · ${ccEscape(boiler?.attributes?.hvac_action || boiler?.state || "unavailable")}</button></div></header>
      <div class="summary"><div><span>HEATING SCHEDULE</span><b><i class="${heat === "on" ? "on" : ""}"></i>${ccEscape(heat)}</b></div><div><span>AC SCHEDULE</span><b><i class="${ac === "on" ? "on" : ""}"></i>${ccEscape(ac)}</b></div><div><span>OUTSIDE</span><b>${ccEscape(this._temperature(this._available(this._config.outdoor) ? this._value(this._config.outdoor) : this._state(this._config.weather)?.attributes?.temperature))}</b></div><div><span>MULTISPLITS</span><b>${this._config.systems.map((id) => ccEscape(this._value(id))).join(" · ")}</b></div></div>`;
  }

  _equipmentSummary(ids, activeActions) {
    const unique = [...new Set(ids.filter(Boolean))];
    let active = 0, unknown = 0;
    for (const id of unique) {
      const state = this._state(id);
      const action = this._available(id) ? state?.attributes?.hvac_action || (state?.state === "off" ? "off" : "") : "";
      if (activeActions.includes(action)) active++;
      else if (!["idle", "off", "heating", "cooling", "drying", "fan"].includes(action)) unknown++;
    }
    return { total: unique.length, active, unknown };
  }

  _averageComparison(rooms, kind) {
    const device = kind === "heat" ? "radiator" : "ac";
    const targetKey = kind === "heat" ? "heat_target" : "ac_target";
    const pairs = rooms.flatMap((room) => {
      if (!room[device] || !this._available(room[targetKey])) return [];
      const current = this._roomTemperatureValue(room);
      const raw = this._value(room[targetKey]);
      const target = raw === "" ? NaN : Number(raw);
      return current !== null && Number.isFinite(target) ? [{ current, target }] : [];
    });
    if (!pairs.length) return null;
    return {
      current: pairs.reduce((sum, pair) => sum + pair.current, 0) / pairs.length,
      target: pairs.reduce((sum, pair) => sum + pair.target, 0) / pairs.length,
      count: pairs.length,
    };
  }

  _homeView() {
    const rooms = this._config.rooms;
    const heat = this._equipmentSummary(rooms.map((room) => room.radiator), ["heating"]);
    const ac = this._equipmentSummary(rooms.map((room) => room.ac), ["heating", "cooling", "drying", "fan"]);
    const acHeating = this._equipmentSummary(rooms.map((room) => room.ac), ["heating"]);
    const temperatures = rooms.map((room) => this._roomTemperatureValue(room)).filter(Number.isFinite);
    const average = temperatures.length ? this._temperature(temperatures.reduce((sum, value) => sum + value, 0) / temperatures.length) : "—";
    const boiler = this._available(this._config.boiler) ? this._state(this._config.boiler)?.attributes?.hvac_action || this._value(this._config.boiler) : "unavailable";
    const boilerActivity = this._equipmentSummary([this._config.boiler], ["heating"]);
    const heatComparison = this._averageComparison(rooms, "heat");
    const acComparison = this._averageComparison(rooms, "ac");
    const comparisonText = (comparison) => comparison ? `Avg ${this._temperature(comparison.current)} / target ${this._temperature(comparison.target)} · ${comparison.count} ${comparison.count === 1 ? "area" : "areas"}` : "Temperature / target data unavailable";
    const flow = (summary, comparison, path) => {
      const state = summary.active ? "active" : summary.unknown || !summary.total ? "unknown" : "idle";
      const color = state === "active" && comparison ? ccTemperatureColor(comparison.current, comparison.target) : "#9d9690";
      return `<path class="flow-underlay" d="${path}"></path><path class="flow-line ${state}" style="--flow-color:${color}" d="${path}"></path>`;
    };
    const status = (summary, label) => summary.total ? `${summary.active} ${label} · ${summary.total} configured${summary.unknown ? ` · ${summary.unknown} unknown` : ""}` : "None configured";
    const flowLabel = (summary, heating, label, x, textX, anchor) => summary.active
      ? `<g class="flow-count"><rect x="${x}" y="161" width="130" height="51" rx="10"></rect><text x="${x + 10}" y="179" class="flow-count-name">${label}</text><text x="${x + 10}" y="200" class="flow-count-value">${heating.active} heating now</text></g>`
      : `<text x="${textX}" y="${anchor ? 202 : 207}" ${anchor ? 'text-anchor="end" ' : ""}class="flow-label">${label}</text>`;
    return `<div class="home-page">
      <div class="home-intro"><div><h2>Your climate, in focus.</h2><p>A live snapshot of your connected heating and cooling.</p></div><button class="home-link" data-action="tab" data-tab="history">Explore history <span>↗</span></button></div>
      <div class="home-scene">
        <div class="home-stats">
          <div class="home-stat"><span class="stat-icon heat-icon">♨</span><div><span class="eyebrow">RADIATORS</span><strong>${heat.active} heating</strong><small>${ccEscape(status(heat, "heating"))}</small><small>${ccEscape(comparisonText(heatComparison))}</small></div></div>
          <div class="home-stat"><span class="stat-icon cool-icon">❄</span><div><span class="eyebrow">AIR CONDITIONING</span><strong>${ac.active} active</strong><small>${ccEscape(status(ac, "active"))}${ac.active ? ` · ${acHeating.active} heating now` : ""}</small><small>${ccEscape(comparisonText(acComparison))}</small></div></div>
        </div>
        <div class="house-stage" aria-hidden="true"><svg viewBox="0 0 680 460" role="presentation">
          <ellipse cx="343" cy="398" rx="286" ry="34" fill="#8e7e6c" opacity=".14"/>
          <path d="M76 361 322 222 602 357 356 450Z" fill="#cfdcc9"/><path d="M98 360 323 234 579 356 356 431Z" fill="#e5e8d8"/>
          <path d="M175 160 267.5 150 360 250 360 385 175 295Z" fill="#f3e7d7"/>
          <path d="M360 250 520 160 520 295 360 385Z" fill="#d9bda5"/>
          <path d="M175 160 335 70 427.5 60 267.5 150Z" fill="#d8a489"/>
          <path d="M267.5 150 427.5 60 520 160 360 250Z" fill="#b47a62"/>
          <path d="M175 160 267.5 150 360 250" fill="none" stroke="#a66d58" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M267.5 150 427.5 60 M360 250 520 160" fill="none" stroke="#995f4c" stroke-width="5" stroke-linecap="round"/>
          <path d="M286 170 446 80 M309 195 469 105 M332 220 492 130" fill="none" stroke="#e4b59b" stroke-width="2" opacity=".45"/>
          <path d="M198 190 249 215 249 264 198 239Z M278 229 329 254 329 289 278 264Z" fill="#98b9bd" stroke="#fff9f1" stroke-width="6" stroke-linejoin="round"/>
          <path d="M223 203V251 M198 215 249 240 M303 242V277 M278 247 329 272" fill="none" stroke="#fff9f1" stroke-width="3"/>
          <path d="M382 263 427 238 427 290 382 315Z M449 225 495 199 495 251 449 277Z" fill="#8daeb2" stroke="#fff9f1" stroke-width="6" stroke-linejoin="round"/>
          <path d="M404 251V303 M472 212V264 M382 289 427 264 M449 251 495 225" fill="none" stroke="#fff9f1" stroke-width="3"/>
          <path d="M266 286 309 307 309 360 266 339Z" fill="#aa806a" stroke="#f8ecdf" stroke-width="4"/><circle cx="301" cy="334" r="2.5" fill="#f7d893"/>
          <path d="M119 357v-48" stroke="#9c8973" stroke-width="7" stroke-linecap="round"/><circle cx="119" cy="300" r="29" fill="#91aa8d"/><circle cx="100" cy="311" r="19" fill="#aabca1"/><circle cx="139" cy="313" r="20" fill="#829e81"/>
          <path d="M561 350v-31" stroke="#9c8973" stroke-width="5" stroke-linecap="round"/><circle cx="561" cy="311" r="22" fill="#9eb496"/>
          ${flow(heat, heatComparison, "M18 224 H112 L205 271")}${flow(ac, acComparison, "M662 219 H582 L477 274")}${flow(boilerActivity, heatComparison, "M662 328 H570 L473 349")}
          <circle cx="205" cy="271" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/><circle cx="477" cy="274" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/><circle cx="473" cy="349" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/>
          ${flowLabel(heat, heat, "RADIATORS", 8, 20, false)}${flowLabel(ac, acHeating, "AIR CONDITIONING", 542, 660, true)}<text x="660" y="311" text-anchor="end" class="flow-label">BOILER</text>
        </svg><div class="house-badge"><span>AVERAGE AREA TEMPERATURE</span><strong>${ccEscape(average)}</strong><small>${temperatures.length ? `${temperatures.length} of ${rooms.length} areas reporting` : "No readings available"}</small></div></div>
        <div class="home-stats">
          <button class="home-stat home-stat-button" data-action="more" data-id="${ccEscape(this._config.boiler)}" ${this._config.boiler ? "" : "disabled"}><span class="stat-icon heat-icon">◉</span><span><span class="eyebrow">BOILER</span><strong>${ccEscape(boiler)}</strong><small>${ccEscape(boilerActivity.unknown || !boilerActivity.total ? "Activity unknown" : "Tap for details ↗")}</small></span></button>
          <button class="home-stat home-stat-button" data-action="tab" data-tab="schedules"><span class="stat-icon schedule-icon">◷</span><span><span class="eyebrow">SHARED SCHEDULES</span><strong>Your weekly rhythm</strong><small>Heating ${ccEscape(this._value(this._config.heating_schedule))} · AC ${ccEscape(this._value(this._config.ac_schedule))} ↗</small></span></button>
        </div>
      </div><p class="flow-guide">Active flows move when motion is enabled · deeper colour means closer to the paired average target · grey means idle or missing data</p>
      <div class="home-areas"><div class="section-title">Your areas <span>Tap an area to explore</span></div><div class="home-area-grid">${rooms.map((room, index) => {
        const picture = this._areaPicture(room);
        return `<button class="home-area ${picture.url ? "has-picture" : ""}" data-action="open-room" data-index="${index}"><span><b>${ccEscape(room.name)}</b><small>${room.radiator && room.ac ? "Radiator · AC" : room.radiator ? "Radiator" : room.ac ? "Air conditioning" : "No equipment"}</small>${picture.error ? `<small class="area-image-error" title="${ccEscape(picture.error)}">Image unavailable</small>` : ""}</span><strong>${ccEscape(this._roomTemperature(room))}</strong><span class="home-arrow">↗</span>${picture.url ? `<img class="area-picture" src="${ccEscape(picture.url)}" alt="" aria-hidden="true">` : ""}</button>`;
      }).join("") || `<p>No areas configured.</p>`}</div></div>
    </div>`;
  }

  _roomsView() {
    const rooms = this._config.rooms;
    const room = rooms[this._room];
    if (!room) return `<div class="empty">No areas configured.</div>`;
    return `<div class="workspace"><aside><div class="section-title">Your areas <span>${rooms.length} areas</span></div><div class="room-list">${rooms.map((item, index) => {
      const heat = item.radiator ? `♨ ${this._state(item.radiator)?.attributes?.hvac_action || this._value(item.radiator)} ${this._temperature(this._value(item.heat_target))}` : "";
      const ac = item.ac ? `❄ ${this._state(item.ac)?.attributes?.hvac_action || this._value(item.ac)} ${this._temperature(this._value(item.ac_target))}` : "";
      const boosted = [item.heat_boost, item.ac_boost].some((id) => id && this._value(id) === "active");
      return `<button class="room ${index === this._room ? "selected" : ""}" data-action="room" data-index="${index}" aria-pressed="${index === this._room}"><span class="room-icon">${item.ac && item.radiator ? "◈" : item.ac ? "❄" : "♨"}</span><span class="room-label"><b>${ccEscape(item.name)}</b><small>${ccEscape([heat, ac].filter(Boolean).join("  ·  "))}${boosted ? "  ·  Boost" : ""}</small></span><span class="room-reading"><strong>${ccEscape(this._roomTemperature(item))}</strong><small>now</small></span></button>`;
    }).join("")}</div></aside>
      <main><div class="section-top space-heading"><div><h2>${ccEscape(room.name)}</h2><p>Comfort, at a glance</p></div><div class="room-temp">${ccEscape(this._roomTemperature(room))}<small>AREA TEMPERATURE</small></div></div>
      <div class="device-grid">${this._control(room, "heat")}${this._control(room, "ac")}</div>
      <div class="space-insights"><section class="insight comfort-insight"><div class="insight-head"><div><span class="eyebrow">RECENT COMFORT</span><h3>Temperature & activity</h3></div><span class="caption">LAST 12 HOURS</span></div>${this._historyError ? `<p class="inline-error">History refresh failed: ${ccEscape(this._historyError)}</p>` : ""}${this._chart(room, { comfort: true })}<div class="activity-stack">${this._activity(room.radiator, "Radiator")}${this._activity(room.ac, "AC")}</div></section>
      <section class="insight outlook-insight"><div class="insight-head"><div><span class="eyebrow">COMING UP</span><h3>Schedule outlook</h3></div><span class="caption">NEXT 12 HOURS</span></div><p class="insight-note">Shared schedule windows · occupancy and boosts also affect operation</p>${room.radiator ? `<div class="outlook-row"><span>Heating</span>${this._scheduleOutlook("heating")}</div>` : ""}${room.ac ? `<div class="outlook-row"><span>AC</span>${this._scheduleOutlook("ac")}</div>` : ""}<div class="time-labels"><span>Now</span><span>+6h</span><span>+12h</span></div></section></div>
      <section class="details"><div class="section-title">Connected entities <span>Tap for details</span></div>${this._entityButton(room.sensor, "Room sensor")}${this._entityButton(this._config.boiler, "Boiler")}${this._config.systems.map((id) => this._entityButton(id)).join("")}${this._entityButton(this._config.outdoor, "Outdoor sensor")}${this._entityButton(this._config.weather, "Weather fallback")}</section></main></div>`;
  }

  _scheduleNow() {
    const timeZone = this._hass?.config?.time_zone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    const formatter = new Intl.DateTimeFormat("en-US", { timeZone, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    const parts = Object.fromEntries(formatter.formatToParts(new Date(Date.now())).map((part) => [part.type, part.value]));
    return { position: (Number(parts.hour) * 60 + Number(parts.minute)) / 1440 * 100, label: `Now · ${parts.weekday} ${parts.hour}:${parts.minute}` };
  }

  _updateScheduleNow() {
    const marker = this.shadowRoot.querySelector(".week-now-marker");
    const label = this.shadowRoot.querySelector(".week-now-time");
    if (!marker || !label) return;
    const now = this._scheduleNow();
    marker.style.left = `${now.position}%`;
    label.textContent = now.label;
  }

  _weekOverview(now = this._scheduleNow()) {
    return `<div class="week-head"><span>12 AM</span><span>6 AM</span><span>12 PM</span><span>6 PM</span><span>12 AM</span></div>
      <div class="week-grid"><div class="week-now-area" aria-hidden="true"><span class="week-now-marker" style="left:${now.position}%"></span></div>${CLIMATE_CENTER_DAYS.map((day) => `<div class="week-day"><div class="week-day-name">${day.slice(0, 3)}</div><div class="week-lines">${[["heating", "Heat"], ["ac", "AC"]].map(([kind, label]) => {
        const schedule = this._schedules[kind];
        if (!schedule) return `<div class="week-line"><span>${label}</span><div class="week-track week-unavailable">${this._scheduleLoading ? "Loading…" : "Unavailable"}</div></div>`;
        const blocks = schedule[day] || [];
        return `<div class="week-line"><span>${label}</span><div class="week-track">${blocks.map((block) => {
          const minutes = (value) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
          const from = minutes(block.from), to = minutes(block.to);
          if (!Number.isFinite(from) || !Number.isFinite(to) || to <= from) return "";
          return `<span class="week-block ${kind === "heating" ? "hot" : "cold"}" style="left:${from / 1440 * 100}%;width:${(to - from) / 1440 * 100}%" title="${ccEscape(`${label} ${block.from.slice(0, 5)}–${block.to.slice(0, 5)}`)}"></span>`;
        }).join("")}</div><span class="week-times">${ccEscape(blocks.length ? blocks.map((block) => `${block.from.slice(0, 5)}–${block.to.slice(0, 5)}`).join(" · ") : "Off all day")}</span></div>`;
      }).join("")}</div></div>`).join("")}</div>`;
  }

  _scheduleView() {
    const id = this._scheduleKind === "heating" ? this._config.heating_schedule : this._config.ac_schedule;
    const schedule = this._schedule;
    const now = this._scheduleNow();
    return `<div class="panel"><div class="section-top"><div><div class="eyebrow">WEEKLY ROUTINE</div><h2>Schedules</h2><p>Separate windows for heating and air conditioning.</p></div></div>
      <section class="week-card"><div class="insight-head"><div><span class="eyebrow">THE WEEK AHEAD</span><h3>Your weekly rhythm</h3></div><div class="graph-key"><span><i class="heat-line"></i>Heating</span><span><i class="ac-line"></i>Air conditioning</span><span><i class="week-now-key"></i><span class="week-now-time">${ccEscape(now.label)}</span></span></div></div><p class="insight-note">Shared schedule windows in Home Assistant’s time zone. Tap Edit to adjust.</p>${this._weekOverview(now)}${Object.entries(this._scheduleErrors).map(([kind, error]) => `<p class="inline-error">${kind === "heating" ? "Heating" : "AC"}: ${ccEscape(error)}</p>`).join("")}<button class="subtle-button" data-action="refresh-data">↻ Refresh schedules</button></section>
      <div class="edit-heading"><div><div class="eyebrow">MAKE A CHANGE</div><h3>Edit a schedule</h3></div><div class="segmented"><button data-action="schedule-kind" data-kind="heating" class="${this._scheduleKind === "heating" ? "selected" : ""}">♨ Heating</button><button data-action="schedule-kind" data-kind="ac" class="${this._scheduleKind === "ac" ? "selected" : ""}">❄ Air conditioning</button></div></div>
      <div class="schedule-head"><div><b>${ccEscape(this._name(id))}</b><p>${ccEscape(this._value(id))} now · Times use Home Assistant's time zone</p></div>${schedule ? `<button class="primary" data-action="save-schedule" ${this._busy ? "disabled" : ""}>Save changes</button>` : `<button class="primary" data-action="load-schedule" ${this._loading ? "disabled" : ""}>${this._loading ? "Loading…" : "Edit schedule"}</button>`}</div>
      ${schedule ? `<div class="days">${CLIMATE_CENTER_DAYS.map((day) => `<div class="day"><div><b>${ccEscape(day.slice(0, 3))}</b><button data-action="add-block" data-day="${day}" aria-label="Add ${day} time block">+</button></div><div class="blocks">${(schedule[day] || []).map((block, index) => `<div class="block"><input aria-label="${day} start" type="text" inputmode="numeric" placeholder="HH:MM" data-day="${day}" data-index="${index}" data-field="from" value="${ccEscape(block.from.slice(0, 5))}"><span>to</span><input aria-label="${day} end" type="text" inputmode="numeric" placeholder="HH:MM" data-day="${day}" data-index="${index}" data-field="to" value="${ccEscape(block.to.slice(0, 5))}"><button data-action="delete-block" data-day="${day}" data-index="${index}" aria-label="Remove time block">×</button></div>`).join("") || `<small>No active periods</small>`}</div></div>`).join("")}</div><p class="note">Use 24-hour times, e.g. 06:30 to 24:00. Changes apply only after saving. Existing block data is preserved.</p>` : `<p class="note">UI-managed schedules can be edited here; YAML schedules must be edited in YAML.</p>`}
      </div>`;
  }

  _historyView() {
    return `<div class="history-page"><div class="section-top"><div><div class="eyebrow">THE BIGGER PICTURE</div><h2>Home history</h2><p>Temperatures, targets and equipment activity · last 12 hours</p></div><button class="primary" data-action="refresh-history" ${this._historyLoading ? "disabled" : ""}>${this._historyLoading ? "Loading…" : "↻ Refresh"}</button></div>
      ${this._historyError ? `<div class="inline-error">History could not be loaded: ${ccEscape(this._historyError)}</div>` : ""}
      <div class="history-legend"><span><i class="hot"></i>Heating</span><span><i class="cold"></i>Cooling</span><span><i class="idle"></i>Idle / off</span><span><i class="unknown"></i>Unknown</span><span>Striped = no recorded data</span></div>
      <div class="history-scroll"><div class="history-grid"><section class="history-tile boiler-tile"><div class="insight-head"><div><span class="eyebrow">HEATING SYSTEM</span><h3>Boiler</h3></div><span class="caption">${ccEscape(this._state(this._config.boiler)?.attributes?.hvac_action || this._value(this._config.boiler))}</span></div>${this._activity(this._config.boiler, "Boiler")}<div class="time-labels"><span>12h ago</span><span>6h ago</span><span>Now</span></div></section>
      ${this._config.rooms.map((room) => `<section class="history-tile"><div class="insight-head"><h3>${ccEscape(room.name)}</h3><span class="history-current">${ccEscape(this._roomTemperature(room))}</span></div>${this._chart(room)}<div class="activity-stack">${this._activity(room.radiator, "Radiator")}${this._activity(room.ac, "AC")}</div></section>`).join("")}</div></div>
      <p class="note">Based on Recorder data and reported HVAC action, not energy use. Missing or unavailable readings are not estimated.${this._historyWindow ? ` Last updated ${ccEscape(new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", timeZone: this._hass?.config?.time_zone }).format(this._historyWindow.end))}.` : ""}</p></div>`;
  }

  _render() {
    if (!this._config || !this._hass) return;
    const markup = `<style>${ClimateControlCenter.styles}</style><ha-card><div class="shell">${this._header()}<nav>${[["home", "Home"], ["rooms", "Areas"], ["schedules", "Schedules"], ["history", "History"]].map(([key, label]) => `<button data-action="tab" data-tab="${key}" class="${this._tab === key ? "active" : ""}" ${this._tab === key ? 'aria-current="page"' : ""}>${label}</button>`).join("")}</nav>${this._error ? `<div class="error" role="alert">${ccEscape(this._error)} <button data-action="dismiss" aria-label="Dismiss error">×</button></div>` : ""}<div class="content">${this._tab === "home" ? this._homeView() : this._tab === "rooms" ? this._roomsView() : this._tab === "schedules" ? this._scheduleView() : this._historyView()}</div></div></ha-card>`;
    if (this.shadowRoot.childNodes?.length === 2) {
      const template = document.createElement("template");
      template.innerHTML = markup;
      ccUpdateNode(this.shadowRoot.childNodes[0], template.content.childNodes[0]);
      ccUpdateNode(this.shadowRoot.childNodes[1], template.content.childNodes[1]);
      return;
    }
    const scrollPositions = [...this.shadowRoot.querySelectorAll(".content, .room-list, main, .panel")].map((element) => [element.scrollTop, element.scrollLeft]);
    this.shadowRoot.innerHTML = markup;
    this.shadowRoot.querySelectorAll(".content, .room-list, main, .panel").forEach((element, index) => {
      if (scrollPositions[index]) [element.scrollTop, element.scrollLeft] = scrollPositions[index];
    });
  }

  async _click(event) {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled || this._busy) return;
    const { action, id, index, kind, day, tab, delta } = button.dataset;
    try {
      if (action === "more") {
        this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: id }, bubbles: true, composed: true }));
      } else if (action === "tab") {
        if (this._loading) return;
        if (this._schedule && tab !== "schedules" && !confirm("Discard unsaved schedule changes?")) return;
        this._schedule = null;
        this._tab = tab;
        this._render();
      } else if (action === "room" || action === "open-room") {
        this._room = Number(index);
        if (action === "open-room") this._tab = "rooms";
        this._render();
        if (action === "open-room") {
          const workspace = this.shadowRoot.querySelector?.(".workspace");
          const list = this.shadowRoot.querySelector?.(".room-list");
          const selected = this.shadowRoot.querySelector?.(".room.selected");
          if (workspace) workspace.scrollTop = 0;
          if (list && selected) list.scrollTop += selected.getBoundingClientRect().top - list.getBoundingClientRect().top;
        }
      } else if (action === "adjust") {
        const entity = this._state(id);
        const step = Number(entity?.attributes?.step) || 0.5;
        const next = Number((Number(entity.state) + Number(delta) * step).toFixed(3));
        if (next < entity.attributes.min || next > entity.attributes.max) throw new Error("Target is outside the helper's permitted range.");
        await this._hass.callService("input_number", "set_value", { entity_id: id, value: next });
      } else if (action === "boost") {
        await this._hass.callService("timer", this._value(id) === "active" ? "cancel" : "start", { entity_id: id });
      } else if (action === "schedule-kind") {
        if (this._loading) return;
        if (this._schedule && !confirm("Discard unsaved schedule changes?")) return;
        this._schedule = null;
        this._scheduleKind = kind;
        this._render();
      } else if (action === "load-schedule") {
        await this._loadSchedule();
      } else if (action === "save-schedule") {
        await this._saveSchedule();
      } else if (action === "add-block") {
        (this._schedule[day] ||= []).push({ from: "09:00:00", to: "10:00:00" });
        this._render();
      } else if (action === "delete-block") {
        this._schedule[day].splice(Number(index), 1);
        this._render();
      } else if (action === "refresh-history") {
        await this._refreshHistory();
      } else if (action === "refresh-data") {
        await this._refreshSchedules();
      } else if (action === "dismiss") {
        this._error = "";
        this._render();
      }
    } catch (error) {
      this._error = error?.message || String(error);
      this._render();
    }
  }

  _change(event) {
    const input = event.target;
    if (input.dataset.day && this._schedule) {
      if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(input.value) && !(input.dataset.field === "to" && input.value === "24:00")) {
        this._error = "Use a 24-hour time such as 06:30; an end time may also be 24:00.";
        this._render();
        return;
      }
      this._schedule[input.dataset.day][Number(input.dataset.index)][input.dataset.field] = `${input.value}:00`;
    }
  }

  async _loadSchedule() {
    const entityId = this._scheduleKind === "heating" ? this._config.heating_schedule : this._config.ac_schedule;
    this._loading = true;
    this._error = "";
    this._render();
    try {
      const [registry, schedules] = await Promise.all([
        this._hass.callWS({ type: "config/entity_registry/get", entity_id: entityId }),
        this._hass.callWS({ type: "schedule/list" }),
      ]);
      const match = schedules.find((schedule) => schedule.id === registry?.unique_id);
      if (!match) throw new Error("This schedule is not UI-managed, or its storage ID could not be matched. Edit it in Home Assistant instead.");
      this._scheduleSnapshot = JSON.stringify(match);
      this._schedule = JSON.parse(JSON.stringify(match));
    } finally {
      this._loading = false;
      this._render();
    }
  }

  async _saveSchedule() {
    const schedule = this._schedule;
    for (const day of CLIMATE_CENTER_DAYS) {
      const blocks = [...(schedule[day] || [])].sort((a, b) => a.from.localeCompare(b.from));
      for (let i = 0; i < blocks.length; i++) {
        if (blocks[i].from >= blocks[i].to || (i && blocks[i - 1].to > blocks[i].from)) throw new Error(`${day}: time blocks must end after they start and cannot overlap.`);
      }
    }
    this._busy = true;
    this._error = "";
    this._render();
    try {
      const { id, ...values } = schedule;
      const current = (await this._hass.callWS({ type: "schedule/list" })).find((item) => item.id === id);
      if (!current || JSON.stringify(current) !== this._scheduleSnapshot) throw new Error("This schedule changed elsewhere. Reload it before saving to avoid overwriting those changes.");
      await this._hass.callWS({ type: "schedule/update", schedule_id: id, ...values });
      this._schedule = null;
    } finally {
      this._busy = false;
      this._render();
    }
    await this._refreshSchedules();
  }
}

ClimateControlCenter.styles = `
  :host{container-type:inline-size}
  :host{display:block;height:100%;min-height:0;color:var(--h-text,var(--primary-text-color,#2f2a25));font-family:var(--h-font,system-ui,sans-serif)}*{box-sizing:border-box}ha-card{height:100%;min-height:650px;background:var(--h-surface,var(--ha-card-background,#fffcf7));color:inherit;overflow:hidden}.shell{height:100%;min-height:650px;display:flex;flex-direction:column;padding:clamp(18px,2.4vw,36px);gap:18px}button,input,select{font:inherit}button{cursor:pointer;color:inherit}button:disabled{opacity:.45;cursor:not-allowed}button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--h-accent,#d4774f);outline-offset:2px}h1,h2,h3,p{margin:0}h1{font-size:clamp(28px,3vw,44px);letter-spacing:-.05em;line-height:1.1}h1 span{color:var(--h-accent,#d4774f)}h2{font-size:28px;letter-spacing:-.04em}p{color:var(--h-muted,#8c8278);font-size:14px;line-height:1.5}header{display:flex;justify-content:space-between;align-items:center;gap:16px}header p{margin-top:5px}.eyebrow{font-size:10px;font-weight:800;letter-spacing:.14em;color:var(--h-muted,#8c8278)}.brand{color:var(--h-accent,#d4774f);margin-bottom:8px}.header-pills{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}.pill{border:1px solid var(--h-border,#e9e1d8);border-radius:99px;background:transparent;padding:9px 13px;font-size:12px;font-weight:700}.pill i,.summary i,.status i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#c9c1b8;margin-right:6px}.pill i.on,.summary i.on{background:var(--h-sage,#6f9273)}.summary{display:grid;grid-template-columns:repeat(4,1fr);background:var(--h-surface-2,#f4eee8);border-radius:16px;padding:15px 20px;gap:12px}.summary div{border-right:1px solid var(--h-border,#ded8d0);display:grid;gap:5px}.summary div:last-child{border:0}.summary span{font-size:10px;letter-spacing:.1em;color:var(--h-muted,#8c8278);font-weight:800}.summary b{font-size:15px;text-transform:capitalize}nav{display:flex;border-bottom:1px solid var(--h-border,#e9e1d8);gap:28px}nav button{background:none;border:0;border-bottom:2px solid transparent;padding:8px 0 12px;color:var(--h-muted,#8c8278);font-weight:700}nav button.active{border-color:var(--h-accent,#d4774f);color:var(--h-text,#2f2a25)}.content{flex:1;min-height:0;overflow:auto}.workspace{height:100%;min-height:0;display:grid;grid-template-columns:minmax(210px, .7fr) minmax(0,2fr);gap:28px}.workspace aside{min-height:0;display:flex;flex-direction:column}.section-title{font-size:14px;font-weight:800;display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.section-title span{font-size:11px;color:var(--h-muted,#8c8278);font-weight:600}.room-list{overflow:auto;min-height:0}.room{width:100%;display:flex;align-items:center;text-align:left;gap:11px;padding:10px;border:0;background:transparent;border-radius:13px}.room.selected{background:var(--h-accent-soft,#f9e9df)}.room-icon{display:grid;place-items:center;width:34px;height:34px;border-radius:10px;background:var(--h-surface-2,#f4eee8);color:var(--h-accent,#d4774f);flex:none}.room-label{flex:1;display:grid;gap:3px;min-width:0}.room-label b{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.room-label small{font-size:11px;color:var(--h-muted,#8c8278)}.room strong{font-size:14px}main{overflow:auto;min-width:0}.section-top{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:20px}.section-top h2{margin:6px 0}.room-temp{font-size:34px;font-weight:800;letter-spacing:-.06em;text-align:right}.room-temp small{display:block;font-size:9px;letter-spacing:.08em;color:var(--h-muted,#8c8278)}.device-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.device{border:1px solid var(--h-border,#e9e1d8);border-radius:20px;padding:20px;background:var(--h-surface-2,#f8f4ef)}.device-top,.target{display:flex;justify-content:space-between;align-items:center}.status{font-size:13px;font-weight:700;margin-top:8px;text-transform:capitalize}.heat .status i{background:var(--h-accent,#d4774f)}.cool .status i{background:var(--h-sky,#5f8fb4)}.icon-btn{background:transparent;border:0;font-size:23px;color:var(--h-muted,#8c8278)}.target{margin:24px 0}.target>div:first-child{display:grid;gap:4px}.muted{color:var(--h-muted,#8c8278);font-size:12px}.target strong{font-size:35px;letter-spacing:-.06em}.stepper{display:flex;gap:6px}.stepper button,.day button{width:38px;height:38px;border:1px solid var(--h-border,#e9e1d8);background:var(--h-surface,#fff);border-radius:12px;font-size:20px}.boost{width:100%;border:0;border-radius:12px;text-align:left;padding:12px;background:var(--h-accent-soft,#f9e9df);font-weight:800;color:var(--h-accent,#d4774f)}.boost.active{background:var(--h-accent,#d4774f);color:white}.boost span{float:right;font-weight:500;font-size:11px}.details{margin-top:24px}.entity{display:flex;justify-content:space-between;width:100%;gap:8px;border:0;border-bottom:1px solid var(--h-border,#e9e1d8);background:transparent;padding:10px 0;text-align:left;font-size:12px}.entity span{color:var(--h-muted,#8c8278)}.entity b{font-weight:700}.panel{height:100%;overflow:auto}.segmented{display:inline-flex;background:var(--h-surface-2,#f4eee8);padding:4px;border-radius:12px;gap:4px}.segmented button{padding:10px 15px;border:0;border-radius:9px;background:transparent;font-weight:700}.segmented .selected{background:var(--h-surface,#fff);box-shadow:0 2px 6px #0001}.schedule-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:20px 0}.schedule-head b{font-size:16px}.primary{background:var(--h-accent,#d4774f);color:var(--h-on-accent,#fff);border:0;border-radius:12px;padding:11px 16px;font-weight:800;white-space:nowrap}.days{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:10px}.day{background:var(--h-surface-2,#f4eee8);border-radius:14px;padding:12px}.day>div:first-child{display:flex;justify-content:space-between;align-items:center;text-transform:capitalize;margin-bottom:8px}.day button{width:30px;height:30px}.blocks small,.note{color:var(--h-muted,#8c8278);font-size:11px}.block{display:flex;align-items:center;gap:4px;margin:4px 0}.block input{width:calc((100% - 48px)/2);min-width:0;border:1px solid var(--h-border,#e9e1d8);border-radius:8px;padding:5px;background:var(--h-surface,#fff);color:inherit;font-size:12px}.block span{font-size:10px}.block button{border:0;background:transparent;width:22px;font-size:18px}.note{margin-top:16px}.empty{min-height:180px;display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;color:var(--h-muted,#8c8278);gap:7px}.history-select{display:flex;gap:12px;flex-wrap:wrap}.history-select label{display:grid;gap:5px;font-size:11px;color:var(--h-muted,#8c8278);font-weight:700}.history-select select{background:var(--h-surface-2,#f4eee8);color:inherit;border:1px solid var(--h-border,#e9e1d8);border-radius:10px;padding:10px;min-width:180px}.history-card{margin-top:18px;background:var(--h-surface-2,#f4eee8);padding:25px;border-radius:18px}.history-card h3{margin:8px 0 25px}.timeline{height:44px;background:repeating-linear-gradient(45deg,transparent,transparent 4px,#8882 4px,#8882 8px);position:relative;border-radius:9px;overflow:hidden}.segment{position:absolute;height:100%}.hot{background:var(--h-accent,#d4774f)}.cold{background:var(--h-sky,#5f8fb4)}.idle{background:var(--h-sage,#6f9273)}.unknown{background:#aaa}.time-labels,.legend{display:flex;justify-content:space-between;gap:8px;color:var(--h-muted,#8c8278);font-size:11px;margin-top:8px}.legend{justify-content:flex-start;flex-wrap:wrap;gap:16px;margin-top:22px}.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.error{display:flex;justify-content:space-between;background:#a8323220;color:var(--error-color,#a83232);padding:10px 14px;border-radius:10px;font-size:13px}.error button{border:0;background:none;color:inherit;font-size:18px}
  .room-list{display:flex;flex-direction:column;flex:1}.room{flex:1;min-height:54px}.workspace main{display:flex;flex-direction:column}.device-grid{flex:1}.device{display:flex;flex-direction:column}.device .target{margin:auto 0}.device .boost{margin-top:12px}.details{flex:1;display:flex;flex-direction:column}.details .entity{flex:1}
  @container (max-width: 700px){.workspace{grid-template-columns:1fr;overflow:auto}.workspace aside{max-height:210px}.room-list{flex-direction:row;gap:6px;overflow:auto}.room{min-width:150px}.workspace main{overflow:visible}.summary{grid-template-columns:repeat(2,1fr)}.summary div:nth-child(2){border:0}.shell{gap:12px}.header-pills{max-width:40%}}
  .workspace{grid-template-columns:minmax(230px,.67fr) minmax(0,2fr);gap:clamp(16px,2vw,28px)}
  .room-list{gap:4px;padding-right:4px}.room{flex:0 0 auto;min-height:58px}.room-label small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.room-reading{display:grid;text-align:right;gap:2px}.room-reading small{font-size:10px;color:var(--h-muted,#8c8278)}
  .workspace main{display:block}.space-heading{margin-bottom:14px}.device-grid{flex:none}.device{min-height:190px;padding:16px 18px}.device .target{margin:12px 0}.target strong{font-size:30px}.device .boost{margin-top:auto}.stepper button{width:44px;height:44px}.boost{min-height:44px}.device .entity{padding:9px 0}.icon-btn{min-width:44px;min-height:44px}
  .space-insights{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:12px;margin-top:12px}.insight,.week-card,.history-tile{min-width:0;background:var(--h-surface-2,#f4eee8);border:1px solid var(--h-border,#e9e1d8);border-radius:18px;padding:16px}.insight-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}.insight-head h3,.edit-heading h3{margin-top:5px;font-size:16px;letter-spacing:-.02em}.caption{font-size:10px;font-weight:800;letter-spacing:.08em;color:var(--h-muted,#8c8278);white-space:nowrap}.insight-note{font-size:11px;margin:9px 0 12px}.graph{display:flex;gap:6px;height:100px;margin-top:12px}.graph-scale{display:flex;flex-direction:column;justify-content:space-between;color:var(--h-muted,#8c8278);font-size:10px;padding:4px 0}.graph svg{width:100%;height:100%;overflow:visible}.graph svg path{fill:none;stroke-width:2.5;vector-effect:non-scaling-stroke;stroke-linejoin:round}.graph svg .graph-grid{stroke:var(--h-border,#ddd);stroke-width:1}.graph svg .room-line{stroke:var(--h-sage,#6f9273)}.graph svg .heat-line{stroke:var(--h-accent,#d4774f);stroke-dasharray:5 3}.graph svg .ac-line{stroke:var(--h-sky,#5f8fb4);stroke-dasharray:5 3}.graph-footer{display:flex;justify-content:space-between;align-items:center;gap:6px;color:var(--h-muted,#8c8278);font-size:10px;margin:5px 0 10px}.graph-footer b{padding:0 3px}.graph-key{display:flex;flex-wrap:wrap;gap:10px;color:var(--h-muted,#8c8278);font-size:10px;font-weight:700}.graph-key span,.history-legend span{white-space:nowrap}.graph-key i,.history-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.graph-key .room-line{background:var(--h-sage,#6f9273)}.graph-key .heat-line{background:var(--h-accent,#d4774f)}.graph-key .ac-line{background:var(--h-sky,#5f8fb4)}.chart-empty{min-height:80px;display:grid;place-items:center;text-align:center;color:var(--h-muted,#8c8278);font-size:12px}
  .activity-stack{display:grid;gap:6px;margin-top:8px}.activity-row,.outlook-row{display:grid;grid-template-columns:56px 1fr;align-items:center;gap:8px;color:var(--h-muted,#8c8278);font-size:11px;font-weight:700}.activity-track,.outlook-track{height:12px;position:relative;overflow:hidden;border-radius:99px;background:repeating-linear-gradient(45deg,transparent,transparent 4px,#8883 4px,#8883 8px)}.activity-track .segment{height:100%}.outlook-row{margin-top:13px}.outlook-track{height:14px;background:var(--h-border,#e2dbd3)}.outlook-track span{position:absolute;height:100%;border-radius:99px}.outlook-message{font-size:11px;color:var(--h-muted,#8c8278)}.details{display:block;flex:none;margin-top:12px}
  .week-card{margin-bottom:20px}.week-head{display:flex;justify-content:space-between;margin:20px 0 6px 73px;font-size:10px;color:var(--h-muted,#8c8278)}.week-grid{display:grid;gap:5px}.week-day{display:grid;grid-template-columns:40px 1fr;gap:7px;align-items:center}.week-day-name{text-transform:capitalize;font-size:12px;font-weight:800}.week-lines{display:grid;gap:3px}.week-line{display:grid;grid-template-columns:26px 1fr;gap:0;align-items:center;font-size:10px;color:var(--h-muted,#8c8278)}.week-track{height:15px;position:relative;overflow:hidden;border-radius:5px;background:linear-gradient(to right,transparent 24.9%,var(--h-border,#ddd) 25%,transparent 25.2%,transparent 49.9%,var(--h-border,#ddd) 50%,transparent 50.2%,transparent 74.9%,var(--h-border,#ddd) 75%,transparent 75.2%),var(--h-surface,#fff)}.week-unavailable{font-size:9px;padding-left:4px}.week-block{position:absolute;top:2px;bottom:2px;border-radius:4px;min-width:2px}.subtle-button{margin-top:10px;min-height:44px;border:0;background:transparent;color:var(--h-accent,#d4774f);font-weight:700}.edit-heading{display:flex;justify-content:space-between;align-items:center;gap:12px}.segmented button{min-height:44px}.day button{width:44px;height:44px}.block input{min-height:44px}.block button{min-height:44px;min-width:32px}.block input{width:calc((100% - 58px)/2)}
  .history-page{height:100%;min-height:0;display:flex;flex-direction:column}.history-page .section-top{flex:none}.history-legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--h-muted,#8c8278);font-size:11px;margin-bottom:12px}.history-scroll{flex:1;min-height:0;overflow:auto;padding-right:4px}.history-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:12px;align-content:start}.history-tile .graph{height:100px}.history-current{font-size:22px;font-weight:800;letter-spacing:-.04em}.boiler-tile .activity-row{margin-top:25px}.history-page>.note{flex:none;margin:8px 0 0}.inline-error{font-size:12px;color:var(--error-color,#a83232);margin:8px 0}
  .room-label small{white-space:normal;line-height:1.35}.room-label b{font-size:14px}.room-reading strong{font-size:16px}.activity-row,.outlook-row{font-size:12px}.outlook-times{margin-top:5px;font-size:11px;color:var(--h-muted,#8c8278);line-height:1.4}.week-head{margin-right:230px}.week-line{grid-template-columns:36px minmax(100px,1fr) 220px;gap:6px;min-height:24px}.week-track{height:18px}.week-times{font-size:11px;padding-left:4px}.week-day-name{font-size:13px}.week-day{grid-template-columns:40px 1fr}
  @container (max-width: 900px){.space-insights{grid-template-columns:1fr}.workspace{grid-template-columns:minmax(200px,.8fr) minmax(0,2fr)}}
  .graph svg{flex:1 1 0;min-width:0;width:0}.entity span,.entity b{min-width:0;overflow-wrap:anywhere}
  @container (max-width: 700px){.workspace{grid-template-columns:minmax(0,1fr);grid-template-rows:210px auto}.workspace aside{min-width:0}.room-list{flex-direction:column}.room{min-width:0}.edit-heading{align-items:flex-start;flex-direction:column}.week-head{margin-left:60px;margin-right:0}.week-day{grid-template-columns:30px 1fr}.week-line{grid-template-columns:26px 1fr}.week-times{grid-column:2;padding:0 0 4px}}
  @media (orientation:portrait){@container (min-width:701px){
    .room{flex:1 0 58px}.workspace main{display:flex;flex-direction:column}.device-grid{flex:1 0 200px;max-height:400px}.space-insights{flex:2 0 380px;grid-template-columns:1fr;grid-template-rows:1fr 1fr}.insight{display:flex;flex-direction:column;justify-content:center}.insight .graph{height:auto;min-height:100px;flex:1}.details{flex:none}
  }}
  nav{gap:clamp(16px,2vw,28px)}nav button{min-height:44px}
  .home-page{height:100%;overflow:auto;padding-right:4px}.home-intro{display:flex;justify-content:space-between;align-items:center;gap:12px}.home-intro h2{margin:6px 0}.home-link{min-height:44px;background:transparent;border:0;color:var(--h-accent,#d4774f);font-weight:800;white-space:nowrap}.home-link span{margin-left:5px}
  .home-scene{display:grid;grid-template-columns:minmax(155px,1fr) minmax(0,2.4fr) minmax(155px,1fr);align-items:center;gap:16px;margin:12px 0 20px}.home-stats{display:grid;gap:12px}.home-stat{min-width:0;min-height:112px;display:flex;align-items:flex-start;gap:12px;padding:17px;border:1px solid var(--h-border,#e9e1d8);border-radius:18px;background:var(--h-surface-2,#f4eee8);text-align:left}.home-stat>div,.home-stat>span:last-child{min-width:0;display:grid;gap:6px}.home-stat strong{font-size:clamp(17px,1.4vw,23px);line-height:1.15;letter-spacing:-.03em;text-transform:capitalize;overflow-wrap:anywhere}.home-stat small{font-size:11px;line-height:1.4;color:var(--h-muted,#8c8278)}.home-stat-button{width:100%;font:inherit;color:inherit}.home-stat-button:hover,.home-area:hover{border-color:var(--h-accent,#d4774f)}.stat-icon{display:grid;place-items:center;flex:none;width:38px;height:38px;border-radius:12px;font-size:19px}.heat-icon{background:var(--h-accent-soft,#f9e9df);color:var(--h-accent,#d4774f)}.cool-icon{background:#dcebf1;color:var(--h-sky,#5f8fb4)}.schedule-icon{background:#e2eadc;color:var(--h-sage,#6f9273)}
  .house-stage{position:relative;min-width:0;display:flex;justify-content:center;align-items:center;min-height:270px;border-radius:28px;background:radial-gradient(ellipse at 50% 55%,#f6eadb 0%,transparent 72%)}.house-stage svg{display:block;width:100%;max-height:390px}.house-badge{position:absolute;left:50%;bottom:4%;transform:translateX(-50%);display:grid;justify-items:center;gap:2px;white-space:nowrap;padding:10px 20px;background:var(--h-surface,#fffcf7);border:1px solid var(--h-border,#e9e1d8);border-radius:16px;box-shadow:0 6px 24px #5944341c}.house-badge span{font-size:9px;letter-spacing:.1em;color:var(--h-muted,#8c8278);font-weight:800}.house-badge strong{font-size:27px;line-height:1;letter-spacing:-.04em}.house-badge small{font-size:10px;color:var(--h-muted,#8c8278)}
  .home-area-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));gap:8px}.home-area{min-height:62px;min-width:0;display:flex;align-items:center;gap:8px;padding:10px 12px;border:1px solid var(--h-border,#e9e1d8);border-radius:14px;background:var(--h-surface-2,#f4eee8);text-align:left}.home-area>span:first-child{min-width:0;flex:1;display:grid;gap:3px}.home-area b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.home-area small{font-size:10px;color:var(--h-muted,#8c8278)}.home-area strong{font-size:16px}.home-arrow{color:var(--h-accent,#d4774f)}
  .workspace main{display:flex;flex-direction:column}.device-grid{flex:0 0 auto}.space-insights{display:flex;flex-direction:column;flex:1 0 auto}.comfort-insight{display:flex;flex:1 0 260px;flex-direction:column;justify-content:flex-start}.comfort-insight .graph{height:auto;min-height:140px;flex:1}.outlook-insight{display:block;flex:none}.graph-scale{flex:0 0 26px}.graph-times{display:flex;justify-content:space-between;gap:2px;margin:5px 0 0 32px;color:var(--h-muted,#8c8278);font-size:10px;font-variant-numeric:tabular-nums}.graph-footer{margin:9px 0 10px}.graph svg .graph-grid{opacity:.7}.graph svg .room-line{stroke-width:3;stroke-linecap:round}.history-tile .graph{height:125px}
  @media (orientation:portrait){@container (min-width:761px){.home-page{display:flex;flex-direction:column}.home-scene{grid-template-columns:repeat(2,minmax(0,1fr));flex:1 0 auto}.house-stage{grid-column:1 / -1;grid-row:1}.house-stage svg{max-height:650px}.home-stats{grid-row:2;grid-template-columns:repeat(2,minmax(0,1fr))}.home-areas{display:flex;flex:1 0 auto;flex-direction:column}.home-area-grid{flex:1;grid-auto-rows:minmax(62px,1fr)}}}
  @container (max-width:760px){.home-intro{align-items:flex-start;flex-direction:column}.home-scene{grid-template-columns:1fr;gap:10px}.house-stage{order:-1;min-height:200px}.house-stage svg{max-height:270px}.home-stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.home-stat{min-height:105px;padding:12px}.home-stat strong{font-size:16px}.home-area-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,155px),1fr))}}
  .flow-underlay,.flow-line{fill:none;stroke-linecap:round;stroke-linejoin:round}.flow-underlay{stroke:#fffaf0;stroke-width:9;opacity:.8}.flow-line{stroke:var(--flow-color);stroke-width:4;stroke-dasharray:10 8}.flow-line.active{animation:cc-flow 1.8s linear infinite,cc-pulse 2.4s ease-in-out infinite}.flow-label{font-size:10px;letter-spacing:1px;font-weight:800;fill:#8c8278}.house-stage .flow-label{font-family:inherit}
  .flow-count rect{fill:var(--h-surface,#fffcf7);stroke:var(--h-border,#e9e1d8);stroke-width:1.5}.flow-count text{font-family:inherit}.flow-count-name{font-size:9px;letter-spacing:.7px;font-weight:800;fill:var(--h-muted,#8c8278)}.flow-count-value{font-size:15px;font-weight:800;fill:var(--h-accent,#b65d36)}
  .flow-guide{text-align:center;font-size:11px;margin:-12px 0 16px}
  @keyframes cc-flow{to{stroke-dashoffset:-36}}@keyframes cc-pulse{50%{opacity:.55}}@media (prefers-reduced-motion:reduce){.flow-line.active{animation:none}}
  .graph-scale{position:relative;display:block;flex:0 0 40px;padding:0;text-align:right;font-variant-numeric:tabular-nums}.graph-scale span{position:absolute;right:0;transform:translateY(-50%)}.graph-times{margin-left:46px}.graph-key .room-line{background:linear-gradient(90deg,#d19d6b,#b84631)}.chart-comparison{font-size:10px;line-height:1.35;color:var(--h-muted,#8c8278);margin-bottom:3px}
  .graph svg .heat-line{stroke:#b65d36;stroke-width:2.5;stroke-dasharray:6 4}.graph svg .ac-line{stroke:#4e87ab;stroke-width:2;stroke-dasharray:2 4;stroke-dashoffset:3}
  .history-grid{min-height:100%;grid-auto-rows:minmax(340px,1fr);align-content:stretch}.history-tile{display:flex;flex-direction:column}.history-tile .graph{height:auto;flex:1;min-height:125px}.history-tile .activity-stack{flex:none;min-height:38px;align-content:start}
  .home-area.has-picture{position:relative;overflow:hidden}.home-area .area-picture{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:.24;pointer-events:none}.home-area.has-picture>*:not(.area-picture){position:relative;z-index:1}.area-image-error{color:var(--error-color,#a83232)!important}
  .comfort-metrics{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}.comfort-metric{padding:5px 8px;border-radius:8px;font-size:11px;font-weight:750;line-height:1.2}.comfort-metric.low{background:#5f8fb426;color:var(--h-sky,#5f8fb4)}.comfort-metric.high,.comfort-metric.current-heat-target{background:#d4774f26;color:var(--h-accent,#b65d36)}.comfort-metric.current-ac-target{background:#5f8fb426;color:var(--h-sky,#5f8fb4)}.graph svg .comfort-range{fill:var(--h-sage,#6f9273);opacity:.09}.graph svg .comfort-bound{stroke:var(--h-sage,#6f9273);stroke-width:1;stroke-dasharray:2 5;opacity:.4}.graph svg .current-target-guide{stroke-width:1.5;stroke-dasharray:1 5;stroke-linecap:round}.graph svg .current-heat-target{stroke:#b65d36}.graph svg .current-ac-target{stroke:#4e87ab}.current-target-note{font-size:10px;line-height:1.35;color:var(--h-muted,#8c8278);margin-top:3px}
  .week-head{margin-left:89px;margin-right:226px}.week-grid{position:relative}.week-now-area{position:absolute;inset:0 226px 0 89px;pointer-events:none;z-index:1}.week-now-marker{position:absolute;top:0;bottom:0;border-left:2px dashed var(--h-text,#2f2a25);opacity:.8;filter:drop-shadow(0 0 1px var(--h-surface,#fff))}.graph-key .week-now-key{width:12px;height:0;border-top:2px dashed var(--h-text,#2f2a25);border-radius:0;vertical-align:middle}
  @container (max-width:700px){.week-head{margin-left:69px;margin-right:0}.week-now-area{left:69px;right:0}}
  nav{gap:clamp(4px,1vw,14px)}nav button{min-height:48px;padding:10px clamp(5px,1vw,16px);border-radius:12px 12px 0 0;font-size:clamp(14px,1vw,17px);font-weight:750;color:var(--h-text,#2f2a25)}nav button.active{background:var(--h-accent-soft,#f9e9df);color:var(--h-accent,#b65d36)}
  .home-scene{grid-template-rows:repeat(2,minmax(152px,1fr));align-items:stretch}.home-stats{display:contents}.home-stat{height:152px;align-self:center;align-items:center}.house-stage{grid-column:2;grid-row:1 / 3}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:1}.home-stats:first-child .home-stat:last-child{grid-column:1;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:3;grid-row:1}.home-stats:last-child .home-stat:last-child{grid-column:3;grid-row:2}
  @media (orientation:portrait){@container (min-width:761px){.home-scene{grid-template-columns:repeat(4,minmax(0,1fr));grid-template-rows:minmax(0,1fr) 152px}.house-stage{grid-column:1 / -1;grid-row:1}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:2}.home-stats:first-child .home-stat:last-child{grid-column:2;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:3;grid-row:2}.home-stats:last-child .home-stat:last-child{grid-column:4;grid-row:2}}}
  @container (max-width:760px){.home-scene{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:auto repeat(2,152px)}.house-stage{grid-column:1 / -1;grid-row:1}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:2}.home-stats:first-child .home-stat:last-child{grid-column:2;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:1;grid-row:3}.home-stats:last-child .home-stat:last-child{grid-column:2;grid-row:3}}
  @container (min-width:761px) and (max-width:1000px){.home-stat{padding:12px;gap:8px}.home-stat .stat-icon{width:32px;height:32px}}
  @media (orientation:landscape){@container (min-width:761px) and (max-width:1000px){.home-scene{grid-template-rows:repeat(2,minmax(188px,1fr))}.home-stat{height:188px}}}
  @container (max-width:500px){.home-scene{grid-template-rows:auto repeat(2,176px)}.home-stat{height:176px}}
`;

if (!customElements.get("climate-control-center")) customElements.define("climate-control-center", ClimateControlCenter);
window.customCards = window.customCards || [];
window.customCards.push({ type: "climate-control-center", name: "Climate control center", description: "A climate dashboard for heating, air conditioning and boiler history." });
