const CLIMATE_CENTER_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const CLIMATE_CENTER_HISTORY_MS = 12 * 60 * 60 * 1000;
const CLIMATE_CENTER_REFRESH_MS = 5 * 60 * 1000;
const CLIMATE_CENTER_MEDIA_CACHE_MS = 23 * 60 * 60 * 1000;
const CLIMATE_CENTER_PICKER_LIMIT = 80;
const CLIMATE_CENTER_PREVIEW_REFRESH_MS = 30000;
const CLIMATE_CENTER_PREVIEW_DEBOUNCE_MS = 300;
const CLIMATE_CENTER_AGILE_APPLY_MS = 1500;
const CLIMATE_CENTER_AC_SETTINGS = ["fan_mode", "swing_mode", "swing_horizontal_mode"];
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

// Preheating and defrosting are stages of a heating cycle, not separate modes.
function ccHvacAction(action) {
  return ["preheating", "defrosting"].includes(action) ? "heating" : action;
}

function ccRadiatorActivity(device, running, hasRunning) {
  if (hasRunning) {
    if (["heat", "heating"].includes(running?.state)) return "heating";
    if (["idle", "off"].includes(running?.state)) return device?.state === "off" ? "off" : "idle";
    return "unknown";
  }
  if (!device || ["unknown", "unavailable"].includes(device.state)) return "unknown";
  const action = device.attributes?.hvac_action || (device.state === "off" ? "off" : "");
  return ["heating", "idle", "off"].includes(action) ? action : "unknown";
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
  if (current.nodeName === "INPUT" && current.type === "checkbox" && current.checked !== next.checked) {
    current.checked = next.checked;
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
    this._agile = null;
    this._schedule = null;
    this._scheduleDay = null;
    this._scheduleSnapshot = null;
    this._scheduleExit = null;
    this._scheduleKind = "heating";
    this._error = "";
    this._loading = false;
    this._busy = false;
    this._setup = null;
    this._areaPictures = new Map();
    this._failedAreaImages = new Set();
    this._areaRegistryKey = "";
    this._sharedConfiguration = null;
    this._sharedRevision = null;
    this._sharedLoading = false;
    this._controlOverrides = null;
    this._reviewRequired = false;
    this._overrideEditor = null;
    this.shadowRoot.addEventListener("click", (event) => this._click(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
    this.shadowRoot.addEventListener("input", (event) => this._setupInput(event));
    this.shadowRoot.addEventListener("keydown", (event) => {
      if (this._overrideEditor) {
        if (event.key === "Escape" && !this._busy) {
          event.preventDefault();
          this._overrideEditor = null;
          this._render();
          this.shadowRoot.querySelector('[data-action="override-end-open"]')?.focus();
        } else if (event.key === "Tab") {
          const controls = [...this.shadowRoot.querySelectorAll(".override-dialog input, .override-dialog button:not(:disabled)")];
          if (controls.length) {
            event.preventDefault();
            const current = controls.indexOf(this.shadowRoot.activeElement);
            const index = event.shiftKey ? (current <= 0 ? controls.length - 1 : current - 1) : (current + 1) % controls.length;
            controls[index].focus();
          }
        }
        return;
      }
      if (!this._scheduleExit) return;
      if (event.key === "Escape") {
        event.preventDefault();
        this._scheduleExit = null;
        this._render();
        this.shadowRoot.querySelector('[data-action="cancel-schedule"]')?.focus();
      } else if (event.key === "Tab") {
        const buttons = [...this.shadowRoot.querySelectorAll(".schedule-confirm button")];
        if (!buttons.length) return;
        event.preventDefault();
        const current = buttons.indexOf(this.shadowRoot.activeElement);
        const index = event.shiftKey ? (current <= 0 ? buttons.length - 1 : current - 1) : (current + 1) % buttons.length;
        buttons[index].focus();
      }
    });
    this.shadowRoot.addEventListener("toggle", (event) => {
      if (event.target.matches?.("details.setup-picker") && event.target.open) {
        event.target.querySelector("input")?.focus();
      }
    }, true);
    this.shadowRoot.addEventListener("error", (event) => {
      if (!event.target.classList?.contains("area-picture")) return;
      this._failedAreaImages.add(event.target.getAttribute("src"));
      this._render();
    }, true);
  }

  connectedCallback() {
    this._render();
    this._startData();
  }

  disconnectedCallback() {
    clearTimeout(this._agileApplyTimer);
    this._stopLivePreview();
    if (this._setup) this._setup.actionHistoryRequest++;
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
    if (this._setup?.tab === "preview") void this._refreshActionHistory();
    void this._refreshSharedConfiguration();
    void this._refreshSchedules();
    void this._refreshHistory();
    if (this._setup?.tab === "preview") void this._refreshActionHistory();
    void this._refreshSharedConfiguration();
    this._refreshTimer = setInterval(() => {
      if (!this._schedule && !this._busy) void this._refreshSchedules();
      void this._refreshHistory();
      this._resolveAreaPictures();
    }, CLIMATE_CENTER_REFRESH_MS);
    if (!this._clockTimer) this._clockTimer = setInterval(() => {
      if (this._tab === "schedules") this._updateScheduleNow();
      if (this._tab === "home") this._updateHomeScene();
      void this._refreshSharedConfiguration();
    }, 30000);
  }

  setConfig(config) {
    this._cardConfig = { ...CLIMATE_CENTER_DEFAULTS, ...config };
    this._applyDisplayConfiguration(this._sharedConfiguration
      ? { ...this._cardConfig, ...this._sharedConfiguration } : this._cardConfig);
  }

  _applyDisplayConfiguration(config) {
    this._config = config;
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

  _useSharedConfiguration(configuration, revision) {
    const shared = {
      occupancy: "", heating_schedule: "", ac_schedule: "", boiler: "", outdoor: "", weather: "",
      ...configuration,
      systems: configuration.systems.map((system) => typeof system === "string" ? system : system.mode_helper).filter(Boolean),
    };
    this._sharedConfiguration = shared;
    this._sharedRevision = revision;
    this._applyDisplayConfiguration({ ...this._cardConfig, ...shared });
  }

  async _refreshSharedConfiguration() {
    if (this._sharedLoading || !this._hass?.callWS || !this._cardConfig) return;
    this._sharedLoading = true;
    try {
      const result = await this._hass.callWS({ type: "climate_control_center/dashboard_configuration" });
      if (!result || typeof result.configured !== "boolean" || !Number.isInteger(result.revision)
        || !Array.isArray(result.configuration?.rooms) || !Array.isArray(result.configuration?.systems)) {
        throw new Error("Invalid shared dashboard configuration");
      }
      const overrides = result.control_overrides;
      if (overrides !== undefined && (!overrides || typeof overrides !== "object" || Array.isArray(overrides)
        || Object.values(overrides).some((value) => !value || typeof value.paused !== "boolean" || typeof value.manual !== "boolean"
          || (value.timed_available !== undefined && typeof value.timed_available !== "boolean")
          || (value.until != null && (typeof value.until !== "string" || !Number.isFinite(Date.parse(value.until))))))) {
        throw new Error("Invalid equipment control indicators");
      }
      let indicatorsChanged = false;
      if (this._sharedRevision === null || result.revision >= this._sharedRevision) {
        indicatorsChanged = JSON.stringify(this._controlOverrides) !== JSON.stringify(overrides ?? null)
          || this._reviewRequired !== (result.review_required === true);
        this._controlOverrides = overrides ?? null;
        this._reviewRequired = result.review_required === true;
      }
      if (result.configured && (this._sharedRevision === null || result.revision >= this._sharedRevision)
        && (result.revision !== this._sharedRevision
        || JSON.stringify(result.configuration) !== JSON.stringify(this._sharedConfiguration))) {
        this._useSharedConfiguration(result.configuration, result.revision);
      } else if (indicatorsChanged && !this._schedule && !this._busy) {
        this._render();
      }
    } catch (error) {
      const hadIndicators = this._controlOverrides !== null || this._reviewRequired;
      this._controlOverrides = null;
      this._reviewRequired = false;
      if (error?.code !== "unknown_command") {
        this._error = `Climate setup refresh failed: ${error?.message || String(error)}`;
        this._render();
      } else if (hadIndicators && !this._schedule && !this._busy) {
        this._render();
      }
    } finally {
      this._sharedLoading = false;
    }
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    if (previous && this._config) {
      const changed = [["heating", this._config.heating_schedule], ["ac", this._config.ac_schedule], ["ac", this._agile?.helper]]
        .filter(([, id]) => id && previous.states?.[id] !== hass.states?.[id]);
      if (changed.length) {
        for (const [kind] of changed) delete this._schedules[kind];
        this._scheduleRequest++;
        this._scheduleLoading = false;
        if (this.isConnected) void this._refreshSchedules();
      }
    }
    const areaKey = JSON.stringify(Object.values(hass.areas || {}).map((area) => [area.area_id, area.name, area.picture]));
    const areasChanged = this._areaRegistryKey !== areaKey;
    this._areaRegistryKey = areaKey;
    if (previous && this._setup?.livePreview && this._previewEntities().some((id) => previous.states?.[id] !== hass.states?.[id])) {
      this._queuePreview(CLIMATE_CENTER_PREVIEW_DEBOUNCE_MS);
    }
    if (previous && this._setup?.tab === "control" && !this._busy &&
        (this._setup.automations || []).some((item) => previous.states?.[item.entity_id] !== hass.states?.[item.entity_id])) {
      this._render();
    }
    if (!this._schedule && !this._setup && !this._busy && (!previous || areasChanged || this._watchedEntities().some((id) => previous.states?.[id] !== hass.states?.[id]))) {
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

  _previewEntities() {
    const draft = this._setup?.draft;
    if (!draft) return [];
    return [draft.occupancy, draft.heating_schedule, draft.ac_schedule, draft.boiler, draft.outdoor, draft.weather,
      ...draft.systems.map((system) => system.mode_helper),
      ...draft.rooms.flatMap((room) => [room.radiator, room.heat_target, room.heat_boost, room.running,
        room.ac, room.ac_target, room.ac_boost, room.sensor, room.override, room.window])].filter(Boolean);
  }

  static getConfigForm() { return { schema: [] }; }

  getCardSize() { return 12; }
  getGridOptions() {
    return this._isEmbeddedInYad()
      ? { columns: 12, min_columns: 6, rows: 10, min_rows: 6 }
      : { columns: "full", min_columns: 6, rows: 11, min_rows: 11 };
  }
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
    if (this.isConnected && ["home", "rooms"].includes(this._tab) && !this._schedule && !this._busy) this._render();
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
    const agile = this._refreshAgile();
    const results = await Promise.allSettled(entries.map(async ([, entityId]) => {
      if (!entityId) throw new Error("No schedule configured.");
      const result = await this._hass.callWS({
        type: "call_service", domain: "schedule", service: "get_schedule",
        target: { entity_id: entityId }, return_response: true,
      });
      const schedule = result?.response?.[entityId];
      if (!schedule || typeof schedule !== "object") throw new Error(`No schedule returned for ${entityId}.`);
      return schedule;
    }));
    await agile;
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

  async _refreshAgile() {
    try {
      const result = await this._hass.callWS({ type: "climate_control_center/agile/status" });
      this._agile = typeof result?.enabled === "boolean" ? result : null;
    } catch (error) {
      if (error?.code === "unknown_command") this._agile = null;
    }
  }

  _agileDay(weekday) {
    return this._agile?.days?.find((day) => day.weekday === weekday);
  }

  _acScheduleState() {
    const raw = this._value(this._config.ac_schedule);
    if (!this._agile?.enabled) return raw;
    const timeZone = this._hass?.config?.time_zone;
    const now = Date.now();
    const weekday = new Intl.DateTimeFormat("en-US", { timeZone, weekday: "long" }).format(new Date(now)).toLowerCase();
    const day = this._agileDay(weekday);
    if (!day || this._scheduleActiveAt({ [weekday]: day.fallback }, now, timeZone)) return raw;
    return this._scheduleActiveAt({ [weekday]: day.schedule }, now, timeZone) ? "on" : "off";
  }

  _effectiveAcSchedule() {
    if (!this._agile?.enabled) return this._schedules.ac;
    return Object.fromEntries((this._agile.days || []).map((day) => {
      const normal = this._schedules.ac?.[day.weekday] || [];
      const fallback = day.fallback.flatMap((gap) => normal.map((block) => ({
        from: block.from > gap.from ? block.from : gap.from,
        to: block.to < gap.to ? block.to : gap.to,
      })).filter((block) => block.from < block.to));
      return [day.weekday, [...day.schedule, ...fallback].sort((a, b) => a.from.localeCompare(b.from))];
    }));
  }

  async _refreshHistory() {
    if (this._historyLoading) return;
    const ids = [...new Set([this._config.boiler, ...this._config.rooms.flatMap((room) =>
      [room.radiator, room.running, room.ac, room.sensor, room.heat_target, room.ac_target])].filter(Boolean))];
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

  _activity(id, label, runningId) {
    if (!id) return "";
    if (!this._historyWindow) return `<div class="activity-row"><span>${ccEscape(label)}</span><div class="activity-track"></div></div>`;
    const { start, end } = this._historyWindow;
    const points = this._historySeries(runningId || id).slice().sort((a, b) => Date.parse(a.last_updated || a.last_changed) - Date.parse(b.last_updated || b.last_changed));
    const segments = points.map((point, index) => {
      const from = Math.max(start, Date.parse(point.last_updated || point.last_changed));
      const to = Math.min(end, index + 1 < points.length ? Date.parse(points[index + 1].last_updated || points[index + 1].last_changed) : end);
      if (!Number.isFinite(from) || !Number.isFinite(to) || to <= from) return "";
      const state = runningId ? ccRadiatorActivity(null, point, true)
        : ["unknown", "unavailable"].includes(point.state) ? "unknown" : point.attributes?.hvac_action || (point.state === "off" ? "off" : "unknown");
      const heating = ccHvacAction(state) === "heating";
      const color = heating ? "hot" : state === "cooling" ? "cold" : ["idle", "off"].includes(state) ? "idle" : "unknown";
      return `<span class="segment ${color}" style="left:${(from - start) / (end - start) * 100}%;width:${(to - from) / (end - start) * 100}%" title="${ccEscape(state)}"></span>`;
    }).join("");
    return `<div class="activity-row"><span>${ccEscape(label)}</span><div class="activity-track" aria-label="${ccEscape(label)} activity over 12 hours">${segments}</div></div>`;
  }

  _scheduleOutlook(kind) {
    const schedule = kind === "ac" ? this._effectiveAcSchedule() : this._schedules[kind];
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

  _entityButton(id, label, value = this._value(id)) {
    if (!id) return "";
    return `<button class="entity" data-action="more" data-id="${ccEscape(id)}"><span>${ccEscape(label || this._name(id))}</span><b>${ccEscape(value)}</b></button>`;
  }

  _control(room, kind) {
    const isHeat = kind === "heat";
    const device = room[isHeat ? "radiator" : "ac"];
    const target = room[isHeat ? "heat_target" : "ac_target"];
    const boost = room[isHeat ? "heat_boost" : "ac_boost"];
    if (!device) return "";
    const state = this._state(device);
    const action = isHeat ? ccRadiatorActivity(state, this._state(room.running), !!room.running)
      : state?.attributes?.hvac_action || state?.state || "unavailable";
    const helper = this._state(target);
    const validTarget = this._available(target) && Number.isFinite(Number(helper?.state));
    const active = this._value(boost) === "active";
    const windowState = this._value(room.window);
    const flags = this._controlOverrides?.[device];
    const timedOverride = !isHeat && flags?.timed_available
      && (flags.manual || this._value(room.override) === "on" || flags.until);
    const untilLabel = flags?.until ? new Intl.DateTimeFormat(undefined, {
      timeZone: this._hass?.config?.time_zone, weekday: "short", hour: "2-digit", minute: "2-digit",
    }).format(new Date(flags.until)) : "Set time";
    return `<section class="device ${isHeat ? "heat" : "cool"}">
      <div class="device-top"><div><span class="eyebrow">${isHeat ? "RADIATOR" : "AIR CONDITIONING"}</span><div class="status"><i></i>${ccEscape(action)}</div></div><button class="icon-btn" data-action="more" data-id="${ccEscape(device)}" aria-label="Device details">↗</button></div>
      <div class="target"><div><span class="muted">Target</span><strong>${validTarget ? ccEscape(this._temperature(helper.state)) : "—"}</strong></div><div class="stepper"><button data-action="adjust" data-id="${ccEscape(target)}" data-delta="-1" aria-label="Decrease target" ${validTarget ? "" : "disabled"}>−</button><button data-action="adjust" data-id="${ccEscape(target)}" data-delta="1" aria-label="Increase target" ${validTarget ? "" : "disabled"}>+</button></div></div>
      <button class="boost ${active ? "active" : ""}" data-action="boost" data-id="${ccEscape(boost)}" ${this._available(boost) ? "" : "disabled"}>${active ? "■  End boost" : "↗  Start boost"}<span>${active ? "Running" : "Timer default"}</span></button>
      ${isHeat ? this._entityButton(room.running, "Running state") : this._entityButton(room.override, "Manual override")}
      ${timedOverride ? `<button class="entity" data-action="override-end-open" data-id="${ccEscape(device)}"><span>Manual override stops at</span><b>${ccEscape(untilLabel)}</b></button>` : ""}
      ${this._entityButton(room.window, "Window", windowState === "on" ? "Open" : windowState === "off" ? "Closed" : windowState)}
    </section>`;
  }

  _header() {
    const heat = this._value(this._config.heating_schedule);
    const ac = this._acScheduleState();
    return `<header><div><div class="eyebrow brand">HOME / CLIMATE</div><h1>Climate control<span>.</span></h1><p>Your home, in its comfort zone.</p></div><div class="header-pills">${this._reviewRequired ? `<button class="pill review-alert" data-action="review-open"><i></i>Review</button>` : ""}<span class="pill"><i class="${this._value(this._config.occupancy) === "on" ? "on" : ""}"></i> ${this._value(this._config.occupancy) === "on" ? "Home" : ccEscape(this._value(this._config.occupancy))}</span><button class="pill setup-open" data-action="setup-open">⚙ Setup</button></div></header>
      <div class="summary"><div><span>HEATING SCHEDULE</span><b><i class="${heat === "on" ? "on" : ""}"></i>${ccEscape(heat)}</b></div><div><span>${this._agile?.enabled ? "AGILE AC SCHEDULE" : "AC SCHEDULE"}</span><b><i class="${ac === "on" ? "on" : ""}"></i>${ccEscape(ac)}</b></div><div><span>OUTSIDE</span><b>${ccEscape(this._temperature(this._available(this._config.outdoor) ? this._value(this._config.outdoor) : this._state(this._config.weather)?.attributes?.temperature))}</b></div><div><span>MULTISPLITS</span><b>${this._config.systems.map((id) => ccEscape(this._value(id))).join(" · ")}</b></div></div>`;
  }

  _equipmentSummary(ids, activeActions, getAction) {
    const unique = [...new Set(ids.filter(Boolean))];
    let active = 0, idle = 0, unknown = 0;
    for (const id of unique) {
      const state = this._state(id);
      const action = getAction ? getAction(id)
        : this._available(id) ? ccHvacAction(state?.attributes?.hvac_action) || (state?.state === "off" ? "off" : "") : "";
      if (activeActions.includes(action)) active++;
      else if (action === "idle") idle++;
      else if (!["idle", "off", "heating", "cooling", "drying", "fan"].includes(action)) unknown++;
    }
    return { total: unique.length, active, idle, unknown };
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

  _homeControlStatus(room, kind) {
    const flags = this._controlOverrides?.[room[kind]];
    const boostId = room[kind === "radiator" ? "heat_boost" : "ac_boost"];
    const boost = this._value(boostId);
    const override = kind === "ac" && room.override ? this._value(room.override) : "off";
    const reasons = [];
    if (flags?.manual) reasons.push("Manual mode");
    if (override === "on") reasons.push("Manual override");
    if (boost === "active" || boost === "paused") reasons.push(boost === "active" ? "Boost active" : "Boost paused");
    if (flags?.paused) reasons.push("Schedule paused");
    if (reasons.length) return { mode: "manual", label: reasons.join(", ") };
    if (!flags) return { mode: "unknown", label: "Control status unavailable; check the companion integration" };
    if (!this._available(room[kind]) || boostId && boost !== "idle" || !["on", "off"].includes(override)
      || !this._available(this._config[kind === "radiator" ? "heating_schedule" : "ac_schedule"])) {
      return { mode: "unknown", label: "Control status unknown" };
    }
    return { mode: "scheduled", label: "Scheduled control" };
  }

  _equipmentIconShape(kind) {
    if (kind === "radiator") return `<rect x="11" y="15" width="42" height="34" rx="4"/><path d="M20 20v24m8-24v24m8-24v24m8-24v24M5 25h6m42 0h6M17 49v6m30-6v6"/>`;
    if (kind === "ac") return `<rect x="6" y="13" width="52" height="27" rx="6"/><path d="M12 32h40m-36 8v7c0 5-4 5-4 9m20-16v16m16-16v7c0 5 4 5 4 9M46 21h5"/>`;
    return `<rect x="13" y="6" width="38" height="49" rx="6"/><path d="M21 45h22M25 55v4m14-4v4M32 16c3 5 7 8 7 13a7 7 0 0 1-14 0c0-3 2-6 4-8 0 3 2 4 3 4 2-3 1-6 0-9Z"/>`;
  }

  _homeEquipment(room, kind) {
    if (!room[kind]) return "";
    const status = this._roomDeviceStatus(room, kind);
    const control = this._homeControlStatus(room, kind);
    const label = `${kind === "radiator" ? "Radiator" : "Air conditioner"}: ${{ heat: "Heating", cool: "Cooling", idle: "Idle", off: "Off", unknown: "Unknown" }[status]} · ${control.label}`;
    return `<span class="home-equipment home-equipment--${status}" role="img" aria-label="${label}" title="${label}"><span class="home-control-led home-control-led--${control.mode}" aria-hidden="true"></span><svg viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${this._equipmentIconShape(kind)}</svg></span>`;
  }

  _homeSceneTime(date = new Date()) {
    const parts = new Intl.DateTimeFormat("en", {
      timeZone: this._hass?.config?.time_zone || undefined,
      hour: "numeric",
      hourCycle: "h23",
    }).formatToParts(date);
    const hour = Number(parts.find((part) => part.type === "hour")?.value);
    if (hour >= 5 && hour < 7) return "dawn";
    if (hour >= 7 && hour < 11) return "morning";
    if (hour >= 11 && hour < 14) return "lunchtime";
    if (hour >= 14 && hour < 17) return "afternoon";
    if (hour >= 17 && hour < 19) return "evening";
    if (hour >= 19 && hour < 21) return "dusk";
    return "night";
  }

  _homeSunPosition(timeOfDay) {
    return {
      dawn: [112, 110],
      morning: [570, 110],
      lunchtime: [336, 25],
      afternoon: [570, 110],
      evening: [575, 240],
      dusk: [112, 140],
    }[timeOfDay] || null;
  }

  _homeSceneWeather() {
    const state = this._state(this._config.weather)?.state;
    const conditions = {
      sunny: "sunny",
      "clear-night": "clear-night",
      partlycloudy: "partly-cloudy",
      cloudy: "cloudy",
      rainy: "rain",
      pouring: "heavy-rain",
      snowy: "snow",
      "snowy-rainy": "sleet",
      fog: "fog",
      lightning: "lightning",
      "lightning-rainy": "storm",
      hail: "hail",
      windy: "windy",
      "windy-variant": "windy",
      exceptional: "exceptional",
    };
    return conditions[state] || "none";
  }

  _homeRainDrops() {
    let seed = 0x51f15e;
    const random = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x100000000;
    };
    return Array.from({ length: 48 }, () => {
      const duration = 1.8 + random() * 3.8;
      return `<i style="--rain-x:${(random() * 100).toFixed(2)}%;--rain-duration:${duration.toFixed(2)}s;--rain-delay:${(-random() * duration).toFixed(2)}s;--rain-width:${(1.8 + random() * 1.5).toFixed(1)}px;--rain-height:${(5 + random() * 5).toFixed(1)}px;--rain-opacity:${(0.35 + random() * 0.4).toFixed(2)};--rain-drift:${(-9 + random() * 18).toFixed(1)}px"></i>`;
    }).join("");
  }

  _updateHomeScene() {
    const stage = this.shadowRoot.querySelector(".house-stage");
    if (!stage) return;
    const timeOfDay = this._homeSceneTime();
    const weather = this._homeSceneWeather();
    stage.dataset.timeOfDay = timeOfDay;
    stage.dataset.weather = weather;
    const caption = `${timeOfDay === "night" ? "Night" : timeOfDay[0].toUpperCase() + timeOfDay.slice(1)}${weather !== "none" ? ` · ${weather.replace("-", " ")}` : ""}`;
    stage.querySelector(".house-condition").textContent = caption;
    const sunPosition = this._homeSunPosition(timeOfDay);
    for (const orb of stage.querySelectorAll(".sky-sun, .sky-sun-halo")) {
      if (sunPosition) {
        orb.setAttribute("cx", sunPosition[0]);
        orb.setAttribute("cy", sunPosition[1]);
      }
    }
  }

  _areaTile(room, index, list = false) {
    const picture = this._areaPicture(room);
    const heat = room.radiator ? `♨ ${ccRadiatorActivity(this._state(room.radiator), this._state(room.running), !!room.running)} ${this._temperature(this._value(room.heat_target))}` : "";
    const ac = room.ac ? `❄ ${this._state(room.ac)?.attributes?.hvac_action || this._value(room.ac)} ${this._temperature(this._value(room.ac_target))}` : "";
    const boosted = [room.heat_boost, room.ac_boost].some((id) => id && this._value(id) === "active");
    const summary = list ? `<small class="room-summary">${ccEscape([heat, ac].filter(Boolean).join("  ·  "))}${boosted ? "  ·  Boost" : ""}</small>` : "";
    const selected = index === this._room;
    return `<button class="home-area ${list ? `room ${selected ? "selected " : ""}` : ""}${picture.url ? "has-picture" : ""}" data-action="${list ? "room" : "open-room"}" data-index="${index}" ${list ? `aria-pressed="${selected}"` : ""}><span class="home-area-heading"><span class="home-area-name"><b>${ccEscape(room.name)}</b><small>${room.radiator && room.ac ? "Radiator · AC" : room.radiator ? "Radiator" : room.ac ? "Air conditioning" : "No equipment"}</small>${picture.error ? `<small class="area-image-error" title="${ccEscape(picture.error)}">Image unavailable</small>` : ""}</span><strong>${ccEscape(this._roomTemperature(room))}</strong></span><span class="home-area-equipment">${this._homeEquipment(room, "radiator")}${this._homeEquipment(room, "ac")}</span>${summary}${picture.url ? `<img class="area-picture" src="${ccEscape(picture.url)}" alt="" aria-hidden="true">` : ""}</button>`;
  }

  _homeView() {
    const rooms = this._config.rooms;
    const timeOfDay = this._homeSceneTime();
    const weather = this._homeSceneWeather();
    const sceneCaption = `${timeOfDay === "night" ? "Night" : timeOfDay[0].toUpperCase() + timeOfDay.slice(1)}${weather !== "none" ? ` · ${weather.replace("-", " ")}` : ""}`;
    const sunPosition = this._homeSunPosition(timeOfDay);
    const heat = this._equipmentSummary(rooms.map((room) => room.radiator), ["heating"], (id) => {
      const room = rooms.find((item) => item.radiator === id);
      return ccRadiatorActivity(this._state(id), this._state(room?.running), !!room?.running);
    });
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
    const status = (summary, label) => summary.total ? `${summary.active} ${label} · ${summary.idle} idle · ${summary.total} configured${summary.unknown ? ` · ${summary.unknown} unknown` : ""}` : "None configured";
    const flowLabel = (value, label, kind, x, y) =>
      `<g class="flow-count"><rect x="${x}" y="${y}" width="150" height="51" rx="10"></rect><g class="flow-count-icon" transform="translate(${x + 7} ${y + 10}) scale(.48)" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">${this._equipmentIconShape(kind)}</g><text x="${x + 42}" y="${y + 18}" class="flow-count-name">${label}</text><text x="${x + 42}" y="${y + 39}" class="flow-count-value">${value}</text></g>`;
    const heatingCount = (summary) => !summary.total ? "Not configured"
      : summary.unknown && !summary.active ? "Unknown"
      : `${summary.active}${summary.unknown ? "+" : ""} heating now`;
    const boilerLabel = !boilerActivity.total ? "Not configured"
      : boilerActivity.unknown ? "Unknown"
      : boilerActivity.active ? "Heating now" : boiler === "off" ? "Off" : "Idle";
    return `<div class="home-page">
      <div class="home-intro"><div><h2>Your climate, in focus.</h2><p>A live snapshot of your connected heating and cooling.</p></div><button class="home-link" data-action="tab" data-tab="history">Explore history <span>↗</span></button></div>
      <div class="home-scene">
        <div class="home-stats">
          <div class="home-stat"><span class="stat-icon heat-icon">♨</span><div><span class="eyebrow">RADIATORS</span><strong>${heat.active} heating</strong><small>${ccEscape(status(heat, "heating"))}</small><small>${ccEscape(comparisonText(heatComparison))}</small></div></div>
          <div class="home-stat"><span class="stat-icon cool-icon">❄</span><div><span class="eyebrow">AIR CONDITIONING</span><strong>${ac.active} active</strong><small>${ccEscape(status(ac, "active"))}${ac.active ? ` · ${acHeating.active} heating now` : ""}</small><small>${ccEscape(comparisonText(acComparison))}</small></div></div>
        </div>
        <div class="house-stage" data-time-of-day="${timeOfDay}" data-weather="${weather}" aria-hidden="true"><span class="house-condition">${ccEscape(sceneCaption)}</span><div class="house-rain">${this._homeRainDrops()}</div><svg viewBox="0 0 680 460" role="presentation">
          <g class="sky-stars" fill="#f6e8be"><circle cx="71" cy="100" r="1.8"/><circle cx="124" cy="65" r="1.4"/><circle cx="190" cy="91" r="1.2"/><circle cx="542" cy="56" r="1.7"/><circle cx="604" cy="96" r="1.4"/><circle cx="583" cy="165" r="1.1"/><circle cx="475" cy="35" r="1.2"/><circle cx="41" cy="172" r="1.1"/></g>
          <circle class="sky-sun-halo" cx="${sunPosition?.[0] || 112}" cy="${sunPosition?.[1] || 220}" r="42"/>
          <circle class="sky-sun" cx="${sunPosition?.[0] || 112}" cy="${sunPosition?.[1] || 220}" r="23"/>
          <path class="sky-cloud sky-cloud--left" d="M37 145c0-11 9-20 20-20 5-12 22-15 32-5 13-1 22 8 22 21H37Z"/>
          <path class="sky-cloud sky-cloud--right" d="M525 188c0-9 7-16 16-16 5-10 18-12 26-4 10-1 18 7 18 17h-60Z"/>
          <path class="sky-moon" d="M565 75a28 28 0 1 0 28 42 25 25 0 0 1-28-42Z"/>
          <ellipse cx="343" cy="402" rx="286" ry="28" fill="#253238" opacity=".14"/>
          <path class="house-ground" d="M76 361 322 222 602 357 356 450Z" fill="#879589"/>
          <path class="house-lawn" d="M96 359 323 233 582 356 356 434Z" fill="#a8b4a2"/>
          <path d="M94 361 175 315 235 345 155 393Z M454 349 548 304 586 324 490 370Z" fill="#778c78"/>
          <path d="M288 349 318 334 422 389 392 405Z" fill="#c4b8a5"/>
          <path d="M302 356 314 350 403 397 391 403Z" fill="#ddd1bf" opacity=".8"/>
          <g class="landscaping">
            <path d="M116 354v-48m0 22-18-17m18 8 19-21m-19 8-2-26" fill="none" stroke="#645b4e" stroke-width="5" stroke-linecap="round"/>
            <path d="M91 315 83 297l13-16 20-5 18 10 5 18-13 16-20 5Z" fill="#718574"/>
            <path d="m92 293 12-15 17-2 12 10-7 12-17 4Z" fill="#8a9a87"/>
            <path d="m119 315 8-18 17-9 12 9 2 17-14 14-18-2Z" fill="#657c6c"/>
            <path d="M560 349v-34m0 19-12-11m12 4 14-14" fill="none" stroke="#645b4e" stroke-width="4" stroke-linecap="round"/>
            <path d="m540 318 1-15 11-11 15 1 8 11-4 14-14 7-13-2Z" fill="#7c8e7b"/>
            <path d="m562 309 8-14 13-4 10 9-1 14-11 9-14-3Z" fill="#687f6e"/>
          </g>
          <g class="house-structure">
            <path class="house-facade" d="M175 160 267.5 150 360 250 360 385 175 295Z" fill="#ded6ca"/>
            <path class="house-side" d="M360 250 520 160 520 295 360 385Z" fill="#b9b1a5"/>
            <path class="house-roof-back" d="M175 160 335 70 427.5 60 267.5 150Z" fill="#77736d"/>
            <path class="house-roof-front" d="M267.5 150 427.5 60 520 160 360 250Z" fill="#5f5b56"/>
            <path d="M175 160 267.5 150 360 250" fill="none" stroke="#4d4a46" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
            <path d="M267.5 150 427.5 60 M360 250 520 160" fill="none" stroke="#494642" stroke-width="4" stroke-linecap="round"/>
            <path d="M286 170 446 80 M309 195 469 105 M332 220 492 130" fill="none" stroke="#a7a29a" stroke-width="1.5" opacity=".55"/>
            <path class="house-window" d="M198 190 249 215 249 264 198 239Z M278 229 329 254 329 289 278 264Z M382 263 427 238 427 290 382 315Z M449 225 495 199 495 251 449 277Z" fill="#607b84" stroke="#e4ded4" stroke-width="3.5" stroke-linejoin="round"/>
            <path d="M223 202 223 251 M198 215 249 240 M303 241 303 277 M278 247 329 272 M404 251V303 M472 212V264 M382 289 427 264 M449 251 495 225" fill="none" stroke="#d7d4ca" stroke-width="2"/>
            <path d="m204 196 33 16m-34 7 28 14m53 3 35 17m-36 7 28 14m77-47 29-16m-29 28 29-16m42-47 29-16m-29 28 29-16" fill="none" stroke="#d4e0df" stroke-width="2" opacity=".55"/>
            <path d="M266 286 309 307 309 360 266 339Z" fill="#56655e" stroke="#d1c7b9" stroke-width="3"/>
            <path d="m273 294 29 14v18l-29-14Z M273 319l29 14v17l-29-14Z" fill="none" stroke="#8b9788" stroke-width="1.5"/>
            <circle cx="300" cy="334" r="2.5" fill="#c7aa72"/>
          </g>
          ${flow(heat, heatComparison, "M18 224 H112 L205 271")}${flow(ac, acComparison, "M662 219 H582 L477 274")}${flow(boilerActivity, heatComparison, "M662 328 H570 L473 349")}
          <circle cx="205" cy="271" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/><circle cx="477" cy="274" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/><circle cx="473" cy="349" r="6" fill="#fff9f1" stroke="#b5856d" stroke-width="3"/>
          ${flowLabel(heatingCount(heat), "RADIATORS", "radiator", 8, 161)}${flowLabel(heatingCount(acHeating), "AIR CONDITIONING", "ac", 522, 161)}${flowLabel(boilerLabel, "BOILER", "boiler", 522, 266)}
        </svg><div class="house-badge"><span>AVERAGE AREA TEMPERATURE</span><strong>${ccEscape(average)}</strong><small>${temperatures.length ? `${temperatures.length} of ${rooms.length} areas reporting` : "No readings available"}</small></div></div>
        <div class="home-stats">
          <button class="home-stat home-stat-button" data-action="more" data-id="${ccEscape(this._config.boiler)}" ${this._config.boiler ? "" : "disabled"}><span class="stat-icon heat-icon">◉</span><span><span class="eyebrow">BOILER</span><strong>${ccEscape(boiler)}</strong><small>${ccEscape(boilerActivity.unknown || !boilerActivity.total ? "Activity unknown" : "Tap for details ↗")}</small></span></button>
          <button class="home-stat home-stat-button" data-action="tab" data-tab="schedules"><span class="stat-icon schedule-icon">◷</span><span><span class="eyebrow">SHARED SCHEDULES</span><strong>Your weekly rhythm</strong><small>Heating ${ccEscape(this._value(this._config.heating_schedule))} · ${this._agile?.enabled ? "Agile AC" : "AC"} ${ccEscape(this._acScheduleState())} ↗</small></span></button>
        </div>
      </div><p class="flow-guide">Active flows move when motion is enabled · deeper colour means closer to the paired average target · grey means idle or missing data</p>
      <div class="home-areas"><div class="section-title">Your areas <span>Tap an area to explore</span></div><div class="home-area-grid">${rooms.map((room, index) => this._areaTile(room, index)).join("") || `<p>No areas configured.</p>`}</div></div>
    </div>`;
  }

  _roomsView() {
    const rooms = this._config.rooms;
    const room = rooms[this._room];
    if (!room) return `<div class="empty">No areas configured.</div>`;
    return `<div class="workspace"><aside><div class="section-title">Your areas <span>${rooms.length} areas</span></div><div class="room-list">${rooms.map((item, index) => this._areaTile(item, index, true)).join("")}</div></aside>
      <main><div class="section-top space-heading"><div><h2>${ccEscape(room.name)}</h2><p>Comfort, at a glance</p></div><div class="room-temp">${ccEscape(this._roomTemperature(room))}<small>AREA TEMPERATURE</small></div></div>
      <div class="device-grid">${this._control(room, "heat")}${this._control(room, "ac")}</div>
      <div class="space-insights"><section class="insight comfort-insight"><div class="insight-head"><div><span class="eyebrow">RECENT COMFORT</span><h3>Temperature & activity</h3></div><span class="caption">LAST 12 HOURS</span></div>${this._historyError ? `<p class="inline-error">History refresh failed: ${ccEscape(this._historyError)}</p>` : ""}${this._chart(room, { comfort: true })}<div class="activity-stack">${this._activity(room.radiator, "Radiator", room.running)}${this._activity(room.ac, "AC")}</div></section>
      <section class="insight outlook-insight"><div class="insight-head"><div><span class="eyebrow">COMING UP</span><h3>Schedule outlook</h3></div><span class="caption">NEXT 12 HOURS</span></div><p class="insight-note">Shared schedule windows · occupancy and boosts also affect operation</p>${room.radiator ? `<div class="outlook-row"><span>Heating</span>${this._scheduleOutlook("heating")}</div>` : ""}${room.ac ? `<div class="outlook-row"><span>AC</span>${this._scheduleOutlook("ac")}</div>` : ""}<div class="time-labels"><span>Now</span><span>+6h</span><span>+12h</span></div></section></div>
      <section class="details"><div class="section-title">Connected entities <span>Tap for details</span></div>${this._entityButton(room.sensor, "Room sensor")}${this._entityButton(this._config.boiler, "Boiler")}${this._config.systems.map((id) => this._entityButton(id)).join("")}${this._entityButton(this._config.outdoor, "Outdoor sensor")}${this._entityButton(this._config.weather, "Weather fallback")}</section></main></div>`;
  }

  _scheduleNow() {
    const timeZone = this._hass?.config?.time_zone || Intl.DateTimeFormat().resolvedOptions().timeZone;
    const formatter = new Intl.DateTimeFormat("en-US", { timeZone, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    const parts = Object.fromEntries(formatter.formatToParts(new Date(Date.now())).map((part) => [part.type, part.value]));
    const day = CLIMATE_CENTER_DAYS.find((day) => day.slice(0, 3) === parts.weekday.toLowerCase());
    return { day, position: (Number(parts.hour) * 60 + Number(parts.minute)) / 1440 * 100, label: `Now · ${parts.weekday} ${parts.hour}:${parts.minute}` };
  }

  _updateScheduleNow() {
    const marker = this.shadowRoot.querySelector(".week-now-marker");
    const label = this.shadowRoot.querySelector(".week-now-time");
    if (!marker || !label) return;
    const now = this._scheduleNow();
    marker.style.left = `${now.position}%`;
    label.textContent = now.label;
    this.shadowRoot.querySelectorAll(".week-day-name[data-weekday]").forEach((day) => {
      day.setAttribute("aria-current", day.dataset.weekday === now.day ? "date" : "false");
    });
  }

  _weekBars(blocks, className, label) {
    const minutes = (value) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
    return blocks.map((block) => {
      const from = minutes(block.from), to = minutes(block.to);
      if (!Number.isFinite(from) || !Number.isFinite(to) || to <= from) return "";
      return `<span class="week-block ${className}" style="left:${from / 1440 * 100}%;width:${(to - from) / 1440 * 100}%" title="${ccEscape(`${label} ${block.from.slice(0, 5)}–${block.to.slice(0, 5)}`)}"></span>`;
    }).join("");
  }

  _weekRanges(blocks) {
    return blocks.map((block) => `${block.from.slice(0, 5)}–${block.to.slice(0, 5)}`).join(" · ");
  }

  _agileComparison() {
    return !this._agile?.enabled && !!this._agile?.show_comparison;
  }

  _agileWeekLine(weekday, comparison = false) {
    const day = this._agileDay(weekday);
    const open = `<div class="week-line${comparison ? ' week-line--disabled" title="Comparison only: the Agile AC schedule is not enabled' : ""}"><span>Agile</span>`;
    if (!day) return `${open}<div class="week-track">${this._agileRuleBars(weekday)}</div><span class="week-times">Not generated yet</span></div>`;
    const wholeDay = day.fallback.length === 1 && day.fallback[0].from.startsWith("00:00") && day.fallback[0].to.startsWith("24:00");
    const times = [
      day.schedule.length ? this._weekRanges(day.schedule) : day.fallback.length ? "" : "Off all day",
      wholeDay ? "No rates · Non Agile" : day.fallback.length ? `Non Agile ${this._weekRanges(day.fallback)}` : "",
    ].filter(Boolean).join(" · ");
    return `${open}<div class="week-track">${this._weekBars(day.fallback, "week-fallback", "Non Agile schedule applies")}${this._weekBars(day.schedule, "cold", "Agile AC")}${this._agileRuleBars(weekday)}</div><span class="week-times">${ccEscape(times)}</span></div>`;
  }

  _weekOverview(now = this._scheduleNow(), agileOnly = false) {
    const agile = !!this._agile?.enabled;
    const comparison = !agileOnly && this._agileComparison();
    return `<div class="week-head"><span>12 AM</span><span>6 AM</span><span>12 PM</span><span>6 PM</span><span>12 AM</span></div>
      <div class="week-grid"><div class="week-now-area" aria-hidden="true"><span class="week-now-marker" style="left:${now.position}%"></span></div>${CLIMATE_CENTER_DAYS.map((day) => `<div class="week-day"><div class="week-day-name" data-weekday="${day}" aria-current="${day === now.day ? "date" : "false"}">${day.slice(0, 3)}</div><div class="week-lines">${(agileOnly ? [] : [["heating", "Heat"], ["ac", "AC"]]).map(([kind, label]) => {
        const disabled = agile && kind === "ac";
        const line = `<div class="week-line${disabled ? ' week-line--disabled" title="Replaced by the Agile AC schedule' : ""}"><span>${label}</span>`;
        const schedule = this._schedules[kind];
        if (!schedule) return `${line}<div class="week-track week-unavailable">${this._scheduleLoading ? "Loading…" : "Unavailable"}</div></div>`;
        const blocks = schedule[day] || [];
        return `${line}<div class="week-track">${this._weekBars(blocks, kind === "heating" ? "hot" : "cold", label)}</div><span class="week-times">${ccEscape(blocks.length ? this._weekRanges(blocks) : "Off all day")}</span></div>`;
      }).join("")}${agile || agileOnly || comparison ? this._agileWeekLine(day, comparison) : ""}</div></div>`).join("")}</div>`;
  }

  _scheduleTimeControl(day, index, field, value) {
    const minutes = Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
    const label = `${day} period ${index + 1} ${field === "from" ? "start" : "end"}`;
    const max = field === "from" ? 1435 : 1440;
    const sliderValue = Math.min(max, Math.round(minutes / 5) * 5);
    const sliderTime = `${String(Math.floor(sliderValue / 60)).padStart(2, "0")}:${String(sliderValue % 60).padStart(2, "0")}`;
    return `<div class="schedule-time"><label>${field === "from" ? "Start" : "End"}</label><button data-action="schedule-adjust" data-day="${day}" data-index="${index}" data-field="${field}" data-delta="-5" aria-label="${label} 5 minutes earlier">−</button><input type="range" min="0" max="${max}" step="5" value="${sliderValue}" data-schedule-slider data-day="${day}" data-index="${index}" data-field="${field}" aria-label="${label}" aria-valuetext="${sliderTime}"><button data-action="schedule-adjust" data-day="${day}" data-index="${index}" data-field="${field}" data-delta="5" aria-label="${label} 5 minutes later">+</button><input class="schedule-time-text" aria-label="${label} time" type="text" inputmode="numeric" placeholder="HH:MM" data-day="${day}" data-index="${index}" data-field="${field}" value="${ccEscape(value.slice(0, 5))}"></div>`;
  }

  _setScheduleMinutes(day, index, field, minutes) {
    const max = field === "from" ? 1439 : 1440;
    const value = Math.max(0, Math.min(max, minutes));
    const time = `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
    this._schedule[day][index][field] = `${time}:00`;
    return time;
  }

  _scheduleDaySummary(schedule, day) {
    const blocks = schedule[day] || [];
    return blocks.length ? blocks.map((block) => `${block.from.slice(0, 5)}–${block.to.slice(0, 5)}`).join(" · ") : "No active periods";
  }

  _updateScheduleDaySummary(day) {
    const summary = this.shadowRoot.querySelector(`[data-action="schedule-day"][data-day="${day}"] small`);
    if (summary) summary.textContent = this._scheduleDaySummary(this._schedule, day);
  }

  _scheduleDayView(schedule, day) {
    const blocks = schedule[day] || [];
    const expanded = this._scheduleDay === day;
    const summary = this._scheduleDaySummary(schedule, day);
    return `<section class="day"><div class="schedule-day-head"><button class="schedule-day-toggle" data-action="schedule-day" data-day="${day}" aria-expanded="${expanded}" aria-controls="schedule-day-${day}"><span><b>${ccEscape(day)}</b><small>${ccEscape(summary)}</small></span><span aria-hidden="true">${expanded ? "▴" : "▾"}</span></button></div>${expanded ? `<div id="schedule-day-${day}"><div class="schedule-day-actions"><button data-action="add-block" data-day="${day}" aria-label="Add ${day} time block">+</button></div><div class="blocks">${blocks.map((block, index) => `<div class="block"><div class="schedule-block-head"><b>Period ${index + 1}</b><button data-action="delete-block" data-day="${day}" data-index="${index}" aria-label="Remove ${day} period ${index + 1}">×</button></div>${this._scheduleTimeControl(day, index, "from", block.from)}${this._scheduleTimeControl(day, index, "to", block.to)}</div>`).join("") || `<small>No active periods</small>`}</div></div>` : `<div id="schedule-day-${day}" hidden></div>`}</section>`;
  }

  _scheduleView() {
    const id = this._scheduleKind === "heating" ? this._config.heating_schedule : this._config.ac_schedule;
    const schedule = this._schedule;
    const now = this._scheduleNow();
    const locked = this._scheduleKind === "ac" && this._agile?.enabled;
    return `<div class="panel"><div class="section-top"><div><div class="eyebrow">WEEKLY ROUTINE</div><h2>Schedules</h2><p>Separate windows for heating and air conditioning.</p></div></div>
      <section class="week-card"><div class="insight-head"><div><span class="eyebrow">THE WEEK AHEAD</span><h3>Your weekly rhythm</h3></div><div class="graph-key"><span><i class="heat-line"></i>Heating</span><span><i class="ac-line"></i>Air conditioning</span><span><i class="week-now-key"></i><span class="week-now-time">${ccEscape(now.label)}</span></span></div></div><p class="insight-note">Shared schedule windows in Home Assistant’s time zone. Tap Edit to adjust.${this._agileComparison() ? " The greyed Agile row is for comparison only and does not control the AC." : ""}</p>${this._weekOverview(now)}${this._agile?.enabled || this._agileComparison() ? this._agileKey() : ""}${Object.entries(this._scheduleErrors).map(([kind, error]) => `<p class="inline-error">${kind === "heating" ? "Heating" : "AC"}: ${ccEscape(error)}</p>`).join("")}<button class="subtle-button" data-action="refresh-data">↻ Refresh schedules</button></section>
      <div class="edit-heading"><div><div class="eyebrow">MAKE A CHANGE</div><h3>Edit a schedule</h3></div><div class="segmented"><button data-action="schedule-kind" data-kind="heating" class="${this._scheduleKind === "heating" ? "selected" : ""}">♨ Heating</button><button data-action="schedule-kind" data-kind="ac" class="${this._scheduleKind === "ac" ? "selected" : ""}">❄ Air conditioning</button></div></div>
      <div class="schedule-head"><div><b>${ccEscape(this._name(id))}</b><p>${ccEscape(this._value(id))} now · Times use Home Assistant's time zone</p></div>${schedule ? `<div class="schedule-actions"><button class="schedule-secondary" data-action="cancel-schedule" ${this._busy ? "disabled" : ""}>Cancel changes</button><button class="primary" data-action="save-schedule" ${this._busy ? "disabled" : ""}>Save changes</button></div>` : `<button class="primary" data-action="load-schedule" ${this._loading || locked ? "disabled" : ""}>${this._loading ? "Loading…" : "Edit schedule"}</button>`}</div>${this._agile?.enabled ? `<p class="note agile-note">Agile mode is on: AC follows the read-only Agile schedule, and the Non Agile AC schedule is disabled. It only applies when rates are unavailable. Turn Agile off in Setup › Agile to edit it.</p>` : ""}
      ${schedule ? `<div class="days">${CLIMATE_CENTER_DAYS.map((day) => this._scheduleDayView(schedule, day)).join("")}</div><p class="note">Tap a day to edit it. Sliders use five-minute increments; the time field allows other values. Existing times are unchanged until edited. Times use the 24-hour clock; 24:00 is the end of the day. Changes apply only after saving. Existing block data is preserved.</p>` : `<p class="note">UI-managed schedules can be edited here; YAML schedules must be edited in YAML.</p>`}
      </div>`;
  }

  _historyView() {
    return `<div class="history-page"><div class="section-top"><div><div class="eyebrow">THE BIGGER PICTURE</div><h2>Home history</h2><p>Temperatures, targets and equipment activity · last 12 hours</p></div><button class="primary" data-action="refresh-history" ${this._historyLoading ? "disabled" : ""}>${this._historyLoading ? "Loading…" : "↻ Refresh"}</button></div>
      ${this._historyError ? `<div class="inline-error">History could not be loaded: ${ccEscape(this._historyError)}</div>` : ""}
      <div class="history-legend"><span><i class="hot"></i>Heating</span><span><i class="cold"></i>Cooling</span><span><i class="idle"></i>Idle / off</span><span><i class="unknown"></i>Unknown</span><span>Striped = no recorded data</span></div>
      <div class="history-scroll"><div class="history-grid"><section class="history-tile boiler-tile"><div class="insight-head"><div><span class="eyebrow">HEATING SYSTEM</span><h3>Boiler</h3></div><span class="caption">${ccEscape(this._state(this._config.boiler)?.attributes?.hvac_action || this._value(this._config.boiler))}</span></div>${this._activity(this._config.boiler, "Boiler")}<div class="time-labels"><span>12h ago</span><span>6h ago</span><span>Now</span></div></section>
      ${this._config.rooms.map((room) => `<section class="history-tile"><div class="insight-head"><h3>${ccEscape(room.name)}</h3><span class="history-current">${ccEscape(this._roomTemperature(room))}</span></div>${this._chart(room)}<div class="activity-stack">${this._activity(room.radiator, "Radiator", room.running)}${this._activity(room.ac, "AC")}</div></section>`).join("")}</div></div>
      <p class="note">Based on Recorder data and configured running-state sensors or reported HVAC action, not energy use. Missing or unavailable readings are not estimated.${this._historyWindow ? ` Last updated ${ccEscape(new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", timeZone: this._hass?.config?.time_zone }).format(this._historyWindow.end))}.` : ""}</p></div>`;
  }

  _setupDirty() {
    return !!this._setup?.draft && JSON.stringify(this._setup.draft) !== this._setup.snapshot;
  }

  _automationSelectionDirty() {
    const setup = this._setup;
    return !!setup?.automationSelection && JSON.stringify([...setup.selectedAutomations].sort()) !== setup.automationSelectionSnapshot;
  }

  _loadAutomationSelection(setup, selection) {
    if (!selection || !Number.isInteger(selection.revision) || !Array.isArray(selection.automations) ||
        !selection.automations.every((id) => typeof id === "string")) {
      setup.automationSelection = null;
      setup.selectedAutomations = [];
      return;
    }
    setup.automationSelection = selection;
    setup.selectedAutomations = [...selection.automations];
    setup.automationSelectionSnapshot = JSON.stringify([...selection.automations].sort());
  }

  async _openSetup() {
    const setup = this._setup = {
      loading: true, draft: null, tab: "global", selected: 0, error: "", preview: null,
      searchQueries: {}, livePreview: false, previewGeneration: 0, previewRunning: false,
      previewPending: false, previewError: "", actionHistory: null, actionHistoryError: "",
      actionHistoryLoading: false, actionHistoryRequest: 0, actionHistoryMode: "", actionHistoryStatus: "",
      schedulePausesExpanded: false, notificationsExpanded: false,
    };
    this._render();
    try {
      const result = await this._hass.callWS({ type: "climate_control_center/configuration" });
      if (!result?.configuration || !Number.isInteger(result.revision) || !Array.isArray(result.configuration.rooms) || !Array.isArray(result.configuration.systems)) {
        throw new Error("The integration did not return a valid setup. Install or update the companion integration and try again.");
      }
      if (this._setup !== setup) return;
      setup.draft = JSON.parse(JSON.stringify(result.configuration));
      setup.exclusions = result.exclusions || {};
      setup.controlStatus = result.control_status;
      setup.handover = result.handover;
      setup.automations = result.automations || [];
      this._loadAutomationSelection(setup, result.automation_selection);
      setup.notifications = result.notifications;
      setup.revision = result.revision;
      setup.snapshot = JSON.stringify(setup.draft);
    } finally {
      setup.loading = false;
      this._render();
    }
  }

  _setupTarget(scope, index) {
    if (scope === "global") return this._setup.draft;
    if (scope === "agile") return this._setup.draft.agile ||= {};
    return this._setup.draft[scope][Number(index)];
  }

  _pruneAgile() {
    const agile = this._setup.draft.agile;
    if (agile && Object.values(agile).every((value) => value === "" || (Array.isArray(value) && !value.length))) {
      delete this._setup.draft.agile;
    }
  }

  _agileChanged() {
    this._pruneAgile();
    this._setup.error = "";
    this._setup.message = "";
    this._invalidatePreview();
    if (!this._setupDirty() && this._setup.livePreview) this._queuePreview(0);
    this._render();
    this._queueAgileApply();
  }

  _queueAgileApply() {
    clearTimeout(this._agileApplyTimer);
    const setup = this._setup;
    this._agileApplyTimer = setTimeout(() => void this._applyAgileSettings(setup), CLIMATE_CENTER_AGILE_APPLY_MS);
  }

  // The saved setup with only the draft's price and times changed, or null when they need no saving.
  _pendingAgile() {
    const saved = JSON.parse(this._setup.snapshot || "{}");
    const draft = this._setup.draft.agile;
    if (!saved.agile || !Number.isFinite(draft?.max_price)) return null;
    const agile = { ...saved.agile, max_price: draft.max_price, must_have: draft.must_have || [], must_not_have: draft.must_not_have || [] };
    if (draft.show_comparison) agile.show_comparison = true;
    else delete agile.show_comparison;
    return JSON.stringify(agile) === JSON.stringify(saved.agile) ? null : { ...saved, agile };
  }

  async _applyAgileSettings(setup) {
    // An open time picker means the time is still being chosen; closing it queues again.
    if (this._setup !== setup || setup.timePicker) return;
    if (this._busy) return this._queueAgileApply();
    const configuration = this._pendingAgile();
    if (!configuration) return;
    const onlyAgileEdited = JSON.stringify({ ...setup.draft, agile: configuration.agile }) === JSON.stringify(configuration);
    const sent = JSON.stringify(setup.draft.agile);
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/configuration/save", revision: setup.revision, configuration,
      });
      if (!result?.configuration?.agile || !Number.isInteger(result.revision)) throw new Error("The integration did not confirm the Agile settings.");
      setup.revision = result.revision;
      setup.snapshot = JSON.stringify(result.configuration);
      if (JSON.stringify(setup.draft.agile) === sent) {
        const { max_price, must_have, must_not_have } = result.configuration.agile;
        if (onlyAgileEdited) setup.draft = JSON.parse(setup.snapshot);
        else setup.draft.agile = { ...setup.draft.agile, max_price, must_have, must_not_have };
      }
      this._useSharedConfiguration(result.configuration, result.revision);
      await this._refreshAgile();
      this._nextScheduleCache = null;
      setup.message = result.control_enabled ? "Agile schedule updated and applied to active control." : "Agile schedule updated.";
    } catch (error) {
      setup.error = error?.message || String(error);
    } finally {
      this._busy = false;
      this._render();
      if (setup.livePreview && this._setup === setup) this._queuePreview(0);
    }
  }

  async _agileRequest(type, extra, message) {
    const setup = this._setup;
    this._busy = true;
    setup.error = "";
    setup.message = "";
    this._render();
    try {
      const result = await this._hass.callWS({ type, ...extra });
      if (typeof result?.enabled !== "boolean") throw new Error("The integration did not confirm the Agile change.");
      this._agile = result;
      this._nextScheduleCache = null;
      setup.message = message;
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _agileWindows(list, title, description) {
    const windows = this._setup.draft.agile?.[list] || [];
    return `<div class="setup-card"><div class="setup-section-head"><div><h3>${title}</h3><p>${description}</p></div><button class="setup-secondary" data-action="agile-add-window" data-list="${list}">＋ Add time</button></div>${windows.map((window, index) => {
      const data = `data-agile-list="${list}" data-index="${index}"`;
      const label = `${title} ${index + 1}`;
      const open = ["from", "to"].find((field) => this._setup.timePicker === `${list}:${index}:${field}`);
      const times = ["from", "to"].map((field) => `<div class="setup-field agile-time"><span>${field === "from" ? "From" : "To"}</span><button type="button" data-action="agile-time-open" data-list="${list}" data-index="${index}" data-field="${field}" aria-expanded="${open === field}" aria-label="${label} ${field} ${ccEscape(window[field])}">${ccEscape(window[field])}</button></div>`).join("");
      return `<fieldset class="agile-window"><legend>${ccEscape(label)}</legend><div class="agile-days">${CLIMATE_CENTER_DAYS.map((day) => `<label><input type="checkbox" ${data} data-agile-field="day" value="${day}" ${window.days.includes(day) ? "checked" : ""}>${day.slice(0, 3)}</label>`).join("")}</div><div class="agile-times">${times}<button class="setup-remove" data-action="agile-remove-window" data-list="${list}" data-index="${index}" aria-label="Remove ${label}">Remove</button></div>${open ? this._agileTimePicker(list, index, open, window[open], label) : ""}${window.to < window.from ? `<p class="agile-overnight">Runs overnight: ${ccEscape(window.from)} to ${ccEscape(window.to)} the next day.</p>` : ""}</fieldset>`;
    }).join("") || `<p>None added.</p>`}</div>`;
  }

  _agileTimePicker(list, index, field, value, label) {
    const [hour, minute] = value.split(":");
    const buttons = (part, count, step, selected) => Array.from({ length: count }, (_, position) => {
      const option = String(position * step).padStart(2, "0");
      return `<button type="button" data-action="agile-time-set" data-list="${list}" data-index="${index}" data-field="${field}" data-part="${part}" data-value="${option}" aria-pressed="${option === selected}" ${part === "minute" && hour === "24" && option !== "00" ? "disabled" : ""}>${part === "minute" ? ":" : ""}${option}</button>`;
    }).join("");
    return `<div class="agile-picker" role="group" aria-label="${label} ${field} time"><b>${field === "from" ? "From" : "To"} · hour</b><div>${buttons("hour", field === "to" ? 25 : 24, 1, hour)}</div><b>Minute</b><div>${buttons("minute", 12, 5, minute)}</div><button type="button" class="setup-secondary" data-action="agile-time-close">Done</button></div>`;
  }

  // Saved must-have / must-not-have times shown on a weekday, including spill-over from the night before.
  _agileRuleBlocks(list, weekday) {
    const previous = CLIMATE_CENTER_DAYS[(CLIMATE_CENTER_DAYS.indexOf(weekday) + 6) % 7];
    return (this._agile?.[list] || []).flatMap(({ days, from, to }) => {
      const overnight = to < from;
      return [
        ...(days.includes(weekday) ? [{ from, to: overnight ? "24:00" : to }] : []),
        ...(overnight && days.includes(previous) && to !== "00:00" ? [{ from: "00:00", to }] : []),
      ];
    });
  }

  _agileRuleBars(weekday) {
    return this._weekBars(this._agileRuleBlocks("must_have", weekday), "week-must", "Must have")
      + this._weekBars(this._agileRuleBlocks("must_not_have", weekday), "week-must-not", "Must not have");
  }

  _agileKey() {
    return `<div class="graph-key agile-key"><span><i class="ac-line"></i>Agile on</span><span><i class="week-must"></i>Must have</span><span><i class="week-must-not"></i>Must not have</span><span><i class="week-fallback"></i>Non Agile (no rates)</span></div>`;
  }

  _agilePriceStep(step) {
    const label = `${step > 0 ? "+" : "−"}${Math.abs(step)}`;
    return `<button type="button" class="setup-secondary" data-action="agile-price-step" data-delta="${step}" aria-label="${step > 0 ? "Raise" : "Lower"} maximum cost by ${Math.abs(step)}p">${label}</button>`;
  }

  _agileSetupView() {
    const draft = this._setup.draft;
    const settings = draft.agile || {};
    const select = (label, key, domain) => this._setupSelect(label, "agile", key, 0, settings[key], [domain]);
    const agile = this._agile;
    const dirty = this._setupDirty();
    const ready = !!agile?.configured && !dirty && !this._busy;
    const notes = agile?.configured ? [
      agile.helper_error,
      ...(agile.days || []).map((day) => ({ ...day, label: day.weekday.charAt(0).toUpperCase() + day.weekday.slice(1) })).flatMap((day) => [
        day.rates_error ? `${day.label}: ${day.rates_error}` : day.rates_available ? "" : `${day.label}: rates not available yet; the Non Agile schedule applies outside must-have and must-not-have times.`,
        day.clock_change ? `${day.label}: the clocks change, so the schedule helper times are approximate. Control uses exact times.` : "",
      ]),
    ].filter(Boolean) : [];
    const status = !agile ? "Agile status is unavailable. Check the integration is up to date."
      : !agile.configured ? "Choose all four settings above and save the setup to generate a schedule."
        : `Agile mode is <b>${agile.enabled ? "on" : "off"}</b> · AC allowed up to ${ccEscape(agile.max_price)}p per kWh${agile.generated_at ? ` · Generated ${ccEscape(new Date(agile.generated_at).toLocaleString())}` : ""}`;
    return `<div class="setup-card"><div class="setup-section-head"><div><h3>Octopus Agile</h3><p>Run AC units only when electricity is cheap enough, using rate events from the Octopus Energy integration. Select a separate UI-created schedule helper; its times are overwritten.</p></div></div><div class="setup-grid">
        ${select("Agile AC schedule helper", "schedule", "schedule")}${select("Current day rates", "current_rates", "event")}${select("Next day rates", "next_rates", "event")}<div class="setup-field"><span>Maximum cost (pence per kWh)</span><div class="agile-price">${[-5, -1].map((step) => this._agilePriceStep(step)).join("")}<input type="number" step="0.01" min="-100" max="1000" aria-label="Maximum cost in pence per kWh" data-agile-price value="${ccEscape(settings.max_price ?? "")}">${[1, 5].map((step) => this._agilePriceStep(step)).join("")}</div></div></div></div>
      ${this._agileWindows("must_have", "Must have", "AC is always enabled in these times, whatever the price. An end before the start runs overnight.")}
      ${this._agileWindows("must_not_have", "Must not have", "Scheduled AC is always disabled in these times. Boosts and manual control still work.")}
      <div class="setup-card"><div class="setup-section-head"><div><h3>Agile AC schedule</h3><p>${status}</p></div><div class="schedule-actions"><button class="setup-secondary" data-action="agile-generate" ${ready ? "" : "disabled"}>Generate schedule</button><button class="primary" data-action="agile-toggle" ${agile?.enabled ? this._busy ? "disabled" : "" : ready ? "" : "disabled"}>${agile?.enabled ? "Disable Agile schedule" : "Enable Agile schedule"}</button></div></div><label class="agile-compare"><input type="checkbox" data-agile-compare ${settings.show_comparison ? "checked" : ""} ${agile?.configured ? "" : "disabled"}><span>Show on the Schedules tab for comparison while Agile is off (greyed out)</span></label>${dirty ? `<p>${this._pendingAgile() && !this._setup.error ? "Your changes are applied shortly after you finish." : "Save the setup to apply your changes before generating."}</p>` : ""}${notes.map((note) => `<div class="setup-message">${ccEscape(note)}</div>`).join("")}${agile?.configured ? this._weekOverview(this._scheduleNow(), true) + this._agileKey() : ""}</div>`;
  }

  _importSetup() {
    const fields = ["name", "area_id", "radiator", "heat_target", "heat_boost", "running", "ac", "ac_target", "ac_boost", "sensor", "override", "window", "ac_system", ...CLIMATE_CENTER_AC_SETTINGS];
    const draft = { rooms: [], systems: [] };
    for (const key of ["occupancy", "heating_schedule", "ac_schedule", "boiler", "outdoor", "weather"]) {
      if (this._config[key]) draft[key] = this._config[key];
    }
    draft.systems = this._config.systems.map((helper, index) => ({
      id: `system_${index + 1}`, name: this._name(helper), mode_helper: helper,
    }));
    draft.rooms = this._config.rooms.map((room) => Object.fromEntries(
      fields.filter((field) => room[field] !== undefined).map((field) => [field, room[field]])
    ));
    if (this._setup.draft.agile) draft.agile = this._setup.draft.agile;
    this._setup.draft = draft;
    this._setup.selected = 0;
    this._setup.searchQueries = {};
    this._invalidatePreview();
    this._setup.message = "Dashboard entities copied. Assign each AC to its multisplit before saving.";
    this._render();
  }

  async _saveSetup() {
    const setup = this._setup;
    this._invalidatePreview();
    let saved = false;
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/configuration/save", revision: setup.revision, configuration: setup.draft,
      });
      if (!result?.configuration || !Number.isInteger(result.revision)) throw new Error("The integration did not confirm the saved setup.");
      setup.draft = JSON.parse(JSON.stringify(result.configuration));
      setup.revision = result.revision;
      setup.snapshot = JSON.stringify(setup.draft);
      setup.preview = null;
      this._useSharedConfiguration(result.configuration, result.revision);
      const latest = await this._hass.callWS({ type: "climate_control_center/configuration" });
      if (latest?.revision !== setup.revision || !Array.isArray(latest.automations)) {
        throw new Error("Setup was saved, but automation discovery could not be refreshed. Reopen setup.");
      }
      setup.automations = latest.automations;
      setup.controlStatus = latest.control_status;
      setup.handover = latest.handover;
      await this._refreshAgile();
      setup.message = result.control_enabled
        ? "Configuration saved and applied to active control."
        : "Configuration saved. Automatic control remains in simulation.";
      saved = true;
    } catch (error) {
      await this._refreshFailedSetup(setup, error);
    } finally {
      this._busy = false;
      this._render();
      if (saved && this.isConnected) void this._refreshSchedules();
      if (saved && setup.livePreview && this._setup === setup) this._queuePreview(0);
    }
  }

  _invalidatePreview() {
    const setup = this._setup;
    if (!setup) return;
    setup.previewGeneration++;
    setup.previewPending = false;
    setup.previewStale = !!setup.preview;
    clearTimeout(setup.previewTimeout);
    setup.previewTimeout = undefined;
  }

  _stopLivePreview() {
    const setup = this._setup;
    if (!setup) return;
    setup.livePreview = false;
    this._invalidatePreview();
    clearInterval(setup.previewInterval);
    setup.previewInterval = undefined;
  }

  _toggleLivePreview() {
    const setup = this._setup;
    if (setup.livePreview) {
      this._stopLivePreview();
    } else {
      setup.livePreview = true;
      setup.previewInterval = setInterval(() => this._queuePreview(0), CLIMATE_CENTER_PREVIEW_REFRESH_MS);
      this._queuePreview(0);
    }
    this._render();
  }

  async _refreshActionHistory() {
    const setup = this._setup;
    if (!setup) return;
    const request = ++setup.actionHistoryRequest;
    setup.actionHistoryLoading = true;
    this._render();
    try {
      const result = await this._hass.callWS({ type: "climate_control_center/action_history" });
      if (!Array.isArray(result?.action_history)) throw new Error("The integration did not return valid action history.");
      if (this._setup !== setup || request !== setup.actionHistoryRequest) return;
      setup.actionHistory = result;
      setup.actionHistoryError = "";
    } catch (error) {
      if (this._setup === setup && request === setup.actionHistoryRequest) {
        setup.actionHistoryError = error?.message || String(error);
      }
    } finally {
      if (this._setup === setup && request === setup.actionHistoryRequest) {
        setup.actionHistoryLoading = false;
        this._render();
      }
    }
  }

  _queuePreview(delay) {
    const setup = this._setup;
    if (!setup?.livePreview || this._setupDirty()) return;
    setup.previewStale = !!setup.preview;
    if (setup.previewRunning || this._busy) {
      setup.previewPending = true;
      return;
    }
    clearTimeout(setup.previewTimeout);
    setup.previewTimeout = setTimeout(() => {
      setup.previewTimeout = undefined;
      void this._previewSetup();
    }, delay);
  }

  async _previewSetup() {
    if (this._setupDirty()) throw new Error("Save your setup before running a preview.");
    const setup = this._setup;
    if (setup.previewRunning) {
      setup.previewPending = true;
      return;
    }
    clearTimeout(setup.previewTimeout);
    setup.previewTimeout = undefined;
    setup.previewRunning = true;
    setup.previewPending = false;
    const generation = setup.previewGeneration;
    this._render();
    try {
      const result = await this._hass.callWS({ type: "climate_control_center/preview" });
      if (!Array.isArray(result?.actions) || !Array.isArray(result?.issues)) throw new Error("The integration did not return a valid preview.");
      if (result.revision !== setup.revision) throw new Error("The setup changed elsewhere. Close and reopen setup before previewing.");
      if (this._setup !== setup || generation !== setup.previewGeneration || this._setupDirty()) return;
      setup.preview = result;
      setup.previewStale = setup.previewPending;
      setup.previewError = "";
      setup.exclusions = result.exclusions || {};
      setup.controlStatus = result.control_status;
      if (setup.tab === "preview") void this._refreshActionHistory();
    } catch (error) {
      if (this._setup === setup && generation === setup.previewGeneration && !this._setupDirty()) {
        setup.previewStale = !!setup.preview;
        setup.previewError = error?.message || String(error);
      }
    } finally {
      setup.previewRunning = false;
      if (this._setup === setup) {
        if (setup.previewPending && setup.livePreview && !this._setupDirty()) this._queuePreview(0);
        this._render();
      }
    }
  }

  _setupInput(event) {
    const input = event.target;
    if (input.dataset.overrideSlider && this._overrideEditor) {
      this._overrideEditor[input.dataset.overrideSlider] = Number(input.value);
      this._overrideEditor.error = "";
      this._overrideEditor.invalid = false;
      const value = this.shadowRoot.querySelector(`[data-override-value="${input.dataset.overrideSlider}"]`);
      if (value) value.textContent = String(input.value).padStart(2, "0");
      const time = this.shadowRoot.querySelector("[data-override-time]");
      if (time) time.value = `${String(this._overrideEditor.hour).padStart(2, "0")}:${String(this._overrideEditor.minute).padStart(2, "0")}`;
      const save = this.shadowRoot.querySelector('[data-action="override-end-save"]');
      if (save) save.disabled = false;
      this.shadowRoot.querySelector(".override-dialog [role=alert]")?.remove();
      return;
    }
    if (input.dataset.scheduleSlider !== undefined && this._schedule) {
      const { day, index, field } = input.dataset;
      const time = this._setScheduleMinutes(day, Number(index), field, Number(input.value));
      input.setAttribute("aria-valuetext", time);
      const text = input.closest(".schedule-time")?.querySelector(".schedule-time-text");
      if (text) text.value = time;
      this._updateScheduleDaySummary(day);
      return;
    }
    if (input.dataset.pickerSearch !== undefined && this._setup?.draft) {
      const { pickerScope, pickerField, pickerIndex, pickerKind, pickerDomains } = input.dataset;
      const key = `${pickerScope}:${pickerField}:${pickerIndex}`;
      this._setup.searchQueries[key] = input.value;
      const target = pickerScope === "agile" ? this._setup.draft.agile || {} : this._setupTarget(pickerScope, pickerIndex);
      const result = this._pickerOptions(pickerKind, pickerDomains, target[pickerField], input.value);
      const picker = input.closest("details");
      picker.querySelector("select").innerHTML = result.options;
      picker.querySelector(".setup-picker-hint").textContent = result.hint;
      return;
    }
    if (!this._setup?.draft || input.tagName !== "INPUT") return;
    if (input.dataset.agilePrice !== undefined) {
      const agile = this._setup.draft.agile ||= {};
      if (input.value === "") delete agile.max_price;
      else agile.max_price = Number(input.value);
      this._pruneAgile();
    } else {
      if (!input.dataset.setupScope) return;
      const { setupScope, field, index } = input.dataset;
      this._setupTarget(setupScope, index)[field] = input.value;
    }
    this._invalidatePreview();
    if (!this._setupDirty() && this._setup.livePreview) this._queuePreview(0);
    this._setup.message = "";
    const save = this.shadowRoot.querySelector('[data-action="setup-save"]');
    const preview = this.shadowRoot.querySelector('[data-action="setup-preview"]');
    const status = this.shadowRoot.querySelector(".setup-footer span");
    if (save) save.disabled = !this._setupDirty();
    if (preview) preview.disabled = this._setupDirty();
    if (status) status.textContent = this._setupDirty() ? "Unsaved changes" : "Setup saved";
  }

  _setupSelect(label, scope, field, index, value, domains) {
    return this._setupPicker(label, scope, field, index, value, "entity", domains.join(","));
  }

  _pickerChoices(kind, domains) {
    const source = kind === "area" ? this._hass.areas : kind === "system" ? JSON.stringify(this._setup.draft.systems) : this._hass.states;
    const key = `${kind}:${domains}`;
    const cache = this._setup.pickerCache ||= {};
    if (cache[key]?.source === source) return cache[key].choices;
    let choices;
    if (kind === "area") {
      choices = Object.values(this._hass.areas || {}).map((area) => ({ id: area.area_id, name: area.name }));
    } else if (kind === "system") {
      choices = this._setup.draft.systems.map((system) => ({ id: system.id, name: system.name }));
    } else {
      const allowed = domains.split(",");
      choices = Object.keys(this._hass.states || {}).filter((id) => allowed.includes(id.split(".")[0]))
        .map((id) => ({ id, name: this._name(id) }));
    }
    choices.sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
    cache[key] = { source, choices };
    return choices;
  }

  _pickerOptions(kind, domains, value, query) {
    const choices = this._pickerChoices(kind, domains);
    const needle = query.trim().toLocaleLowerCase();
    const matches = choices.filter((item) => `${item.name} ${item.id}`.toLocaleLowerCase().includes(needle));
    const visible = matches.slice(0, CLIMATE_CENTER_PICKER_LIMIT);
    const selected = choices.find((item) => item.id === value);
    const extra = value && !visible.some((item) => item.id === value)
      ? `<option value="${ccEscape(value)}" selected>${ccEscape(selected ? `${selected.name} · ${selected.id} · current` : `${value} · unavailable`)}</option>` : "";
    const options = `<option value="" ${value ? "" : "selected"}>Not configured</option>${extra}${visible.map((item) => `<option value="${ccEscape(item.id)}" ${item.id === value ? "selected" : ""}>${ccEscape(item.name)} · ${ccEscape(item.id)}</option>`).join("")}`;
    const hint = matches.length > visible.length
      ? `Showing ${visible.length} of ${matches.length}; type more to narrow the results.`
      : `${matches.length} ${matches.length === 1 ? "match" : "matches"}.`;
    return { options, hint, selected };
  }

  _setupPicker(label, scope, field, index, value, kind, domains = "") {
    const key = `${scope}:${field}:${index}`;
    const query = this._setup.searchQueries[key] || "";
    const result = this._pickerOptions(kind, domains, value, query);
    const display = value ? result.selected ? `${result.selected.name} · ${value}` : `${value} · unavailable` : "Not configured";
    return `<div class="setup-field"><span>${ccEscape(label)}</span><details class="setup-picker"><summary aria-label="${ccEscape(label)}: ${ccEscape(display)}">${ccEscape(display)}</summary><div class="setup-picker-body"><input type="search" autocomplete="off" placeholder="Search name or ID" aria-label="Search ${ccEscape(label)}" data-picker-search data-picker-scope="${scope}" data-picker-field="${field}" data-picker-index="${index}" data-picker-kind="${kind}" data-picker-domains="${ccEscape(domains)}" value="${ccEscape(query)}"><small class="setup-picker-hint" aria-live="polite">${ccEscape(result.hint)}</small><select size="6" aria-label="${ccEscape(label)} choices" data-setup-scope="${scope}" data-field="${field}" data-index="${index}">${result.options}</select></div></details></div>`;
  }

  _setupACSetting(label, field, index, room) {
    const attributes = this._state(room.ac)?.attributes || {};
    const modes = attributes[`${field}s`];
    const choices = Array.isArray(modes) ? modes.filter((mode) => typeof mode === "string" && mode.trim()) : [];
    const value = room[field];
    const unavailable = value && !choices.includes(value)
      ? `<option value="${ccEscape(value)}" selected>${ccEscape(value)} (unavailable)</option>` : "";
    const current = typeof attributes[field] === "string" ? ` Current: ${attributes[field]}.` : "";
    return `<label class="setup-field"><span>${ccEscape(label)}</span><select data-setup-scope="rooms" data-field="${field}" data-index="${index}" ${!room.ac ? "disabled" : ""}><option value="" ${value ? "" : "selected"}>Leave unchanged</option>${unavailable}${choices.map((mode) => `<option value="${ccEscape(mode)}" ${mode === value ? "selected" : ""}>${ccEscape(mode)}</option>`).join("")}</select><small>${ccEscape(choices.length ? `Options supplied by Home Assistant.${current}` : "No supported options reported by Home Assistant.")}</small></label>`;
  }

  async _manualAction(id, operation, value = null) {
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/manual_action", entity_id: id, operation, value,
      });
      if (result?.completed !== true) throw new Error("The integration did not confirm the manual action.");
    } catch (error) {
      if (error?.code !== "unknown_command") throw error;
      const data = { entity_id: id };
      if (operation === "set_value") data.value = value;
      await this._hass.callService(id.split(".")[0], operation, data);
    }
  }

  async _toggleSetupExclusion(id) {
    if (this._setupDirty()) throw new Error("Save your setup before changing schedule pauses.");
    const setup = this._setup;
    this._invalidatePreview();
    const live = setup.controlStatus?.enabled === true;
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: live ? "climate_control_center/control/pause" : "climate_control_center/exclusion/set",
        entity_id: id, [live ? "paused" : "excluded"]: !setup.exclusions[id], revision: setup.revision,
      });
      if (!result || !Object.hasOwn(result, "exclusion")) throw new Error("The integration did not confirm the schedule pause.");
      if (result.exclusion) setup.exclusions[id] = result.exclusion;
      else delete setup.exclusions[id];
      if (live && this._controlOverrides?.[id]) this._controlOverrides[id].paused = !!result.exclusion;
      if (live) setup.controlStatus = result.control_status;
      setup.preview = null;
      setup.message = live ? "Scheduled control updated. The pause does not turn the device off." : "Simulation updated. No device was changed.";
    } finally {
      this._busy = false;
      this._render();
      if (setup.livePreview && this._setup === setup) this._queuePreview(0);
    }
  }

  async _controlRequest(type, extra = {}) {
    if (type === "takeover" && (this._setupDirty() || this._automationSelectionDirty() || !this._setup.automationSelection)) throw new Error("Save your setup and automation choices before changing control mode.");
    if (type === "takeover" && this._setup.selectedAutomations.some((id) => !this._setup.automations.some((item) => item.entity_id === id))) throw new Error("Restore or deselect missing automations before handover.");
    const setup = this._setup;
    this._invalidatePreview();
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({ type: `climate_control_center/control/${type}`, confirmed: true, ...extra });
      if (!result?.control_status || typeof result.control_status.enabled !== "boolean") {
        throw new Error("The integration did not confirm the control state. Reopen setup to check it.");
      }
      setup.controlStatus = result.control_status;
      const latest = await this._hass.callWS({ type: "climate_control_center/configuration" });
      if (latest?.revision !== setup.revision || !latest.control_status || !latest.handover) {
        throw new Error("Control may have changed, but its status could not be refreshed. Reopen setup.");
      }
      setup.controlStatus = latest.control_status;
      setup.handover = latest.handover;
      setup.exclusions = latest.exclusions || {};
      setup.automations = latest.automations || [];
      this._loadAutomationSelection(setup, latest.automation_selection);
      setup.preview = null;
      setup.message = type === "stop"
        ? !Array.isArray(result.manual_automations)
          ? "Control stopped, but automation restoration could not be verified. Check the original automations manually."
          : result.manual_automations.length
          ? `Control stopped. Original automation states were not recorded; review these manually: ${result.manual_automations.join(", ")}.`
          : "Control stopped. Recorded automation states were restored; check the equipment."
        : "Control status updated. Check the equipment and any competing automations.";
    } catch (error) {
      await this._refreshFailedSetup(setup, error);
    } finally {
      this._busy = false;
      this._render();
      if (setup.livePreview && this._setup === setup) this._queuePreview(0);
    }
  }

  async _openControlReview() {
    const setup = this._setup;
    const latest = await this._hass.callWS({ type: "climate_control_center/configuration" });
    if (!latest?.control_status || !latest.handover || latest.revision !== setup.revision) {
      throw new Error("Control status could not be refreshed. Close and reopen setup.");
    }
    setup.controlStatus = latest.control_status;
    setup.handover = latest.handover;
    this._setControlReview(setup, latest.control_status);
    setup.error = "";
    setup.message = "";
    this._render();
    this.shadowRoot.querySelector(".control-review")?.scrollIntoView?.({ block: "nearest" });
  }

  _setControlReview(setup, status) {
    const targets = Object.entries(status.pending_targets || {}).map(([entity, pending]) => {
      const state = this._state(pending.source || entity);
      const raw = pending.source ? state?.attributes?.temperature : state?.state;
      const value = raw === null || raw === undefined || raw === "" || ["unknown", "unavailable"].includes(state?.state)
        ? NaN : Number(raw);
      return { entity, pending: { ...pending }, reported: Number.isFinite(value) ? value : null };
    });
    setup.controlReview = { status: JSON.parse(JSON.stringify(status)), targets, choice: null };
  }

  _controlReviewView() {
    const review = this._setup.controlReview;
    const status = review.status;
    const modes = Object.entries(status.pending_modes || {});
    const blocked = !status.enabled || status.external_review_required || modes.length > 0;
    const commands = (status.external_commands || []).map((command) =>
      `<div>${ccEscape(command.service)} · ${ccEscape(command.targets)}</div>`).join("");
    const targets = review.targets.map(({ entity, pending, reported }) => `<div class="control-review-item">
      <b>${ccEscape(pending.source || entity)}</b><small>Target helper: ${ccEscape(entity)}</small>
      <span>Requested: <strong>${ccEscape(pending.value)}</strong> · Reported: <strong>${reported === null ? "Unavailable" : ccEscape(reported)}</strong></span>
      <div class="control-review-actions"><button class="setup-secondary" data-action="control-review-choice" data-id="${ccEscape(entity)}" data-kind="retry" ${blocked || reported === null || this._busy ? "disabled" : ""}>Retry requested target</button><button class="setup-secondary" data-action="control-review-choice" data-id="${ccEscape(entity)}" data-kind="reported" ${blocked || reported === null || this._busy ? "disabled" : ""}>Use reported target</button></div>
    </div>`).join("");
    const choice = review.choice;
    const confirmation = choice ? `<div class="setup-warning"><b>Confirm target choice</b><p>${choice.resolution === "retry"
      ? `Retry ${ccEscape(choice.pending.value)} on ${ccEscape(choice.pending.source || choice.entity)}. This sends a command and may cause equipment to operate.`
      : `Use the reported target ${ccEscape(choice.reported)} for ${ccEscape(choice.pending.source || choice.entity)}. The configured helper will be updated if needed.`} Control may resume after verification.</p><div class="control-review-actions"><button class="setup-secondary" data-action="control-review-cancel">Cancel</button><button class="primary" data-action="control-review-resolve" ${this._busy ? "disabled" : ""}>Confirm choice</button></div></div>` : "";
    return `<section class="control-review" aria-label="Review outside commands"><div class="setup-section-head"><h3>Review outside commands</h3><div class="control-review-actions"><button class="setup-secondary" data-action="control-review-refresh" ${this._busy ? "disabled" : ""}>Refresh review</button><button class="setup-secondary" data-action="control-review-close">Close review</button></div></div>
      <p>Check that outside commands have finished and review the equipment, including manual modes retained from before a restart. Values below are a snapshot; refresh if they change. If a target is not confirmed, it remains held. Control may resume after confirmation.</p>
      ${this._setup.error ? `<div class="setup-alert" role="alert">${ccEscape(this._setup.error)}</div>` : ""}
      ${status.external_review_required ? `<div class="control-review-item"><b>Outside commands</b>${commands || "<span>No command details captured.</span>"}<span>Confirm only after all outside commands have finished.</span></div>` : ""}
      ${modes.map(([entity, mode]) => `<div class="control-review-item"><b>${ccEscape(entity)}</b><span>Requested mode: ${ccEscape(mode.mode)} · Reported mode: ${ccEscape(this._value(entity))}</span></div>`).join("")}
      ${status.external_review_required || modes.length ? `<button class="primary" data-action="control-review-confirm" ${this._busy ? "disabled" : ""}>Confirm reviewed commands</button>` : ""}
      ${!status.enabled && targets ? "<p>Activate the controller before resolving targets.</p>" : (status.external_review_required || modes.length) && targets ? "<p>Review outside commands and modes before resolving targets.</p>" : ""}
      ${targets || (!status.external_review_required && !modes.length ? "<p>No outside commands are awaiting review.</p>" : "")}${confirmation}</section>`;
  }

  async _saveAutomationSelection() {
    const setup = this._setup;
    if (!setup.automationSelection) throw new Error("Update the companion integration before saving automation choices.");
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/automation_selection/save",
        revision: setup.automationSelection.revision, automations: setup.selectedAutomations,
      });
      if (!result || result.revision !== setup.automationSelection.revision + 1 ||
          !Array.isArray(result.automations) ||
          JSON.stringify([...result.automations].sort()) !== JSON.stringify([...setup.selectedAutomations].sort())) {
        throw new Error("The integration did not confirm the saved automation choices. Reopen setup.");
      }
      this._loadAutomationSelection(setup, result);
      setup.message = "Automation choices saved. No automations or equipment were changed.";
    } finally {
      this._busy = false;
      this._render();
    }
  }

  _notificationsSection() {
    const setup = this._setup;
    const saved = setup.notifications;
    let body = "<p>Restart Home Assistant after updating the integration to choose notification devices.</p>";
    if (saved) {
      const names = Object.fromEntries(saved.available.map(({ id, name }) => [id, name]));
      const chosen = saved.targets.map((id) => `<div class="setup-notify-item"><span><strong>${ccEscape(names[id] || id)}</strong><small>${ccEscape(id)}${names[id] ? "" : " · Unavailable"}</small></span><button class="setup-remove" data-action="notification-remove" data-id="${ccEscape(id)}" aria-label="Remove ${ccEscape(names[id] || id)}" ${this._busy ? "disabled" : ""}>Remove</button></div>`).join("");
      const options = saved.available.filter(({ id }) => !saved.targets.includes(id))
        .map(({ id, name }) => `<option value="${ccEscape(id)}">${ccEscape(name)} (${ccEscape(id)})</option>`).join("");
      const categories = Array.isArray(saved.categories)
        ? `<p>Choose which events can send notifications:</p>${[["outside_review", "Outside commands and target or mode reviews"], ["radiator_recovery", "Interrupted radiator recovery"], ["ac_unavailable", "AC unavailable for over 5 minutes"]].map(([id, label]) => `<label class="setup-notify-category"><input type="checkbox" data-notification-category="${id}" ${saved.categories.includes(id) ? "checked" : ""} ${this._busy ? "disabled" : ""}> ${label}</label>`).join("")}`
        : "<p>Restart Home Assistant after updating the integration to choose notification categories.</p>";
      body = `<p>Selected reviews alert after about a minute. AC availability alerts after more than 5 minutes. Changes save straight away.</p>${categories}${chosen || "<p>No notification devices added yet.</p>"}${options
        ? `<div class="setup-notify-add"><select aria-label="Notification device" data-notification-device>${options}</select><button class="setup-secondary" data-action="notification-add" ${this._busy ? "disabled" : ""}>Add device</button></div>`
        : "<p>No other notification devices are available.</p>"}`;
    }
    return `<div class="setup-card"><h3 class="setup-pauses-heading"><button class="setup-pauses-toggle" data-action="setup-toggle-notifications" aria-expanded="${setup.notificationsExpanded}" aria-controls="setup-notifications">Notifications${saved?.targets.length ? ` (${saved.targets.length})` : ""}<span aria-hidden="true">${setup.notificationsExpanded ? "▴" : "▾"}</span></button></h3><div id="setup-notifications" class="setup-notify" ${setup.notificationsExpanded ? "" : "hidden"}>${body}</div></div>`;
  }

  async _saveNotifications(targets, categories = this._setup.notifications.categories) {
    const setup = this._setup;
    this._busy = true;
    setup.error = "";
    setup.message = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/notifications/save",
        revision: setup.notifications.revision, targets,
        ...(Array.isArray(categories) ? { categories } : {}),
      });
      if (!result || result.revision !== setup.notifications.revision + 1 || !Array.isArray(result.targets)
        || (Array.isArray(categories) && (!Array.isArray(result.categories)
          || result.categories.length !== categories.length || categories.some((category) => !result.categories.includes(category))))) {
        throw new Error("The integration did not confirm the notification settings. Reopen setup.");
      }
      setup.notifications = { ...setup.notifications, ...result };
      setup.message = "Notification settings saved.";
    } finally {
      this._busy = false;
      this._render();
    }
  }

  async _refreshFailedSetup(setup, error) {
    let latest;
    try {
      latest = await this._hass.callWS({ type: "climate_control_center/configuration" });
      if (!latest?.control_status || !latest.handover || !Number.isInteger(latest.revision)) {
        throw new Error("Invalid control status");
      }
    } catch (refreshError) {
      setup.controlStatus = null;
      setup.controlReview = null;
      throw new Error(`${error?.message || String(error)} Control status could not be refreshed: ${refreshError?.message || String(refreshError)}. Reopen setup.`);
    }
    setup.controlStatus = latest.control_status;
    setup.handover = latest.handover;
    if (setup.controlReview) this._setControlReview(setup, latest.control_status);
    throw new Error(`${error?.message || String(error)}${latest.revision !== setup.revision ? " Setup may have changed; close and reopen setup." : ""}`);
  }

  async _clearSetupExclusions() {
    if (this._setupDirty()) throw new Error("Save your setup before changing simulated pauses.");
    const setup = this._setup;
    this._invalidatePreview();
    this._busy = true;
    setup.error = "";
    this._render();
    try {
      const result = await this._hass.callWS({
        type: "climate_control_center/exclusion/clear", revision: setup.revision,
      });
      if (!result?.exclusions || typeof result.exclusions !== "object" || Array.isArray(result.exclusions) || Object.keys(result.exclusions).length) throw new Error("The integration did not confirm the simulated pauses were cleared.");
      setup.exclusions = result.exclusions;
      setup.preview = null;
      setup.message = "Simulated pauses cleared. No equipment was changed.";
    } finally {
      this._busy = false;
      this._render();
      if (setup.livePreview && this._setup === setup) this._queuePreview(0);
    }
  }

  _previewInput(inputs, label, id) {
    if (!id) return "";
    const state = inputs[id];
    const attributes = state?.attributes || {};
    const details = [
      attributes.current_temperature != null ? `current ${attributes.current_temperature}°` : "",
      attributes.temperature != null ? `target ${attributes.temperature}°` : "",
      attributes.hvac_action != null ? `reported action ${attributes.hvac_action}` : "",
    ].filter(Boolean);
    return `<span tabindex="0" title="Entity: ${ccEscape(id)}"><b>${ccEscape(label)}:</b> ${ccEscape(state ? state.state : "missing")}${details.length ? ` (${ccEscape(details.join(", "))})` : ""}</span>`;
  }

  _previewDeviceStatus(state) {
    if (!state || ["unknown", "unavailable"].includes(state.state)) return "unknown";
    if (state.state === "off") return "off";
    const action = ccHvacAction(state.attributes?.hvac_action) || state.state;
    if (action === "heating" || action === "heat") return "heat";
    if (action === "cooling" || action === "cool") return "cool";
    return ["off", "idle"].includes(action) ? action : "unknown";
  }

  _roomDeviceStatus(room, kind, states = this._hass?.states || {}) {
    return kind === "radiator" && room.running
      ? this._previewDeviceStatus({ state: ccRadiatorActivity(states[room[kind]], states[room.running], true) })
      : this._previewDeviceStatus(states[room[kind]]);
  }

  _scheduleActiveAt(schedule, time, timeZone) {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
      timeZone, weekday: "long", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(new Date(time)).map((part) => [part.type, part.value]));
    const blocks = schedule[parts.weekday.toLowerCase()];
    if (!Array.isArray(blocks)) return null;
    const normalize = (value, end) => {
      if (end && ["24:00", "24:00:00", "23:59:59.999999"].includes(value)) return 86400;
      const match = typeof value === "string" && /^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(?:\.(\d{1,6}))?)?$/.exec(value);
      if (!match) return null;
      return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3] || 0)
        + (match[4] ? Number(`0.${match[4]}`) : 0);
    };
    const ranges = blocks.map((block) => [normalize(block?.from, false), normalize(block?.to, true)]);
    if (ranges.some(([from, to]) => from === null || to === null || from >= to)) return null;
    const localTime = Number(parts.hour) * 3600 + Number(parts.minute) * 60 + Number(parts.second) + (time % 1000) / 1000;
    return ranges.some(([from, to]) => localTime >= from && localTime < to);
  }

  _previewScheduleOutlook(draft, now = Date.now()) {
    const entries = [
      { kind: "heating", label: "Heating", id: draft.heating_schedule,
        equipment: [draft.rooms.some((room) => room.radiator) ? "radiators" : "", draft.boiler ? "boiler" : ""].filter(Boolean).join(" and ") },
      { kind: "ac", label: "AC", id: draft.ac_schedule,
        equipment: draft.rooms.some((room) => room.ac) ? "AC units" : "" },
    ].filter((entry) => entry.id && entry.equipment);
    if (!entries.length) return "";
    const timeZone = this._hass?.config?.time_zone;
    const rows = entries.map(({ kind, label, id, equipment }) => {
      if (kind === "ac" && this._agile?.enabled) return `<div><b>AC:</b> The Agile schedule is in control; see the Agile tab.</div>`;
      const state = this._hass.states?.[id];
      if (!state || !["on", "off"].includes(state.state)) return `<div><b>${label}:</b> Schedule state unavailable.</div>`;
      const raw = state.attributes?.next_event;
      if (raw == null) return `<div><b>${label}:</b> No future schedule boundary reported by Home Assistant.</div>`;
      const next = typeof raw === "string" && /(?:Z|[+-]\d\d:\d\d)$/i.test(raw) ? Date.parse(raw) : NaN;
      if (!Number.isFinite(next)) return `<div><b>${label}:</b> Home Assistant reported an invalid schedule boundary.</div>`;
      if (next <= now) return `<div><b>${label}:</b> The reported boundary has passed; waiting for an updated schedule state.</div>`;
      const minutes = Math.ceil((next - now) / 60000);
      const countdown = minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} hr${minutes % 60 ? ` ${minutes % 60} min` : ""}`;
      const schedule = this._config[`${kind === "heating" ? "heating" : "ac"}_schedule`] === id ? this._schedules[kind] : null;
      let before = null, after = null, current = null, time = "";
      if (timeZone && schedule) {
        try {
          current = this._scheduleActiveAt(schedule, now, timeZone);
          before = this._scheduleActiveAt(schedule, next - 1, timeZone);
          after = this._scheduleActiveAt(schedule, next, timeZone);
          time = new Intl.DateTimeFormat(undefined, { timeZone, weekday: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(next));
        } catch (error) {
          if (!(error instanceof RangeError)) throw error;
        }
      }
      const when = `in ${countdown}${time ? ` (${ccEscape(time)})` : ""}`;
      let impact = "Schedule details are unavailable or inconsistent; the effect is unknown.";
      if (current === (state.state === "on") && before === current && after !== null) {
        if (before && !after) impact = `Scheduled control is expected to end; ${equipment} may turn off.`;
        else if (!before && after) impact = `Scheduled control is expected to start; ${equipment} may turn on.`;
        else impact = `The schedule is expected to remain ${after ? "on" : "off"} at this boundary.`;
      }
      return `<div><b>${label}:</b> Next schedule boundary ${when}. ${ccEscape(impact)}</div>`;
    });
    return `<div class="preview-outlook"><h3>Coming up · schedule outlook</h3>${rows.join("")}<p>Estimated from the current Home Assistant schedule and saved schedule details, not a future command plan. Boosts, occupancy, pauses, overrides, demand and safety checks can change what happens.</p></div>`;
  }

  _previewContext(preview, draft) {
    const outlook = this._setupDirty() ? "" : this._previewScheduleOutlook(draft);
    if (!preview.inputs || typeof preview.inputs !== "object") {
      return `${outlook}<p>Input snapshot unavailable. Update the companion integration to see planner inputs.</p>`;
    }
    const inputs = preview.inputs;
    const shared = [["Occupancy", draft.occupancy], ["Heating schedule", draft.heating_schedule],
      ["AC schedule", draft.ac_schedule], ["Outdoor", draft.outdoor], ["Weather", draft.weather]];
    const rooms = draft.rooms.flatMap((room) => [["radiator", "Radiator"], ["ac", "Air conditioner"]]
      .filter(([key]) => room[key]).map(([key, label]) => {
        const id = room[key];
        const actions = preview.actions.filter((action) => action.entity_id === id);
        const system = draft.systems.find((item) => item.id === room.ac_system);
        const fields = key === "radiator"
          ? [["Device", id], ["Target", room.heat_target], ["Boost", room.heat_boost], ["Running state", room.running]]
          : [["Device", id], ["Target", room.ac_target], ["Boost", room.ac_boost], ["Multisplit mode", system?.mode_helper]];
        fields.push(["Temperature sensor", room.sensor], ["Window", room.window], ["Override", room.override]);
        const status = this._roomDeviceStatus(room, key, inputs);
        return `<div class="preview-device preview-device--${status}"><strong>${ccEscape(room.name || "Area")} · ${label}</strong><span class="preview-device-summary"> · ${actions.length ? `${actions.length} proposed ${actions.length === 1 ? "command" : "commands"}` : "No immediate command proposed"}</span><div class="preview-inputs">${fields.map(([name, entity]) => this._previewInput(inputs, name, entity)).join("")}</div></div>`;
      }));
    if (draft.boiler) rooms.push(`<div class="preview-device preview-device--${this._previewDeviceStatus(inputs[draft.boiler])}"><strong>Boiler</strong><span class="preview-device-summary"> · ${preview.actions.some((action) => action.entity_id === draft.boiler) ? "Command proposed" : "No immediate command proposed"}</span><div class="preview-inputs">${this._previewInput(inputs, "Device", draft.boiler)}</div></div>`);
    return `${outlook}<h3>Inputs at snapshot</h3><div class="preview-inputs">${shared.map(([name, entity]) => this._previewInput(inputs, name, entity)).join("") || "<span>No shared inputs configured.</span>"}</div>${rooms.join("")}`;
  }

  _previewActionHistory(preview) {
    const entries = preview.action_history;
    const error = preview.action_history_error
      ? `<div class="setup-alert" role="alert">${ccEscape(preview.action_history_error)}</div>` : "";
    if (!Array.isArray(entries)) {
      return `<h3>Controller action history · last 24 hours</h3><p>Action history unavailable. Update the companion integration.</p>`;
    }
    const mode = this._setup?.actionHistoryMode || "";
    const status = this._setup?.actionHistoryStatus || "";
    const rows = entries.filter((entry) => {
      const displayedStatus = entry.mode === "state" && entry.status === "changed" ? "observed" : entry.status;
      return (!mode || entry.mode === mode) && (!status || displayedStatus === status);
    }).map((entry) => {
      const date = new Date(entry.at);
      const timestamp = Number.isFinite(date.getTime()) ? date.toLocaleString() : "Time unavailable";
      const kind = entry.mode === "simulation" ? "Simulated · Proposed"
        : entry.mode === "external" ? entry.status === "requested" ? "Outside · Requested" : entry.status === "observed" ? "Outside · Observed" : "Outside · Review"
        : entry.mode === "state" ? "State · Observed"
        : entry.mode === "control" ? "Controller · Decision"
        : entry.status === "failed" ? "Live · Failed" : "Live · Attempted";
      const action = entry.mode === "external" && entry.status === "review"
        ? `${ccEscape(entry.operation)} · ${ccEscape(entry.entity_id)}`
        : entry.operation === "multisplit_conflict_off"
        ? `${ccEscape(entry.entity_id)} · Multisplit conflict: turn off · Group mode: ${ccEscape(entry.value)}`
        : `${ccEscape(entry.entity_id)} · ${ccEscape(entry.operation)}${entry.value == null ? "" : ` · ${ccEscape(entry.value)}`}`;
      return `<div class="action-history-row"><time>${ccEscape(timestamp)}</time><strong>${kind}</strong><span>${action}</span></div>`;
    }).join("");
    const empty = entries.length ? "No actions match the selected filters." : "No actions recorded in the last 24 hours.";
    return `<h3>Controller action history · last 24 hours</h3><p>State entries are reported changes, not proof of their cause. Controller decisions do not confirm equipment response. Simulated entries are preview proposals. Live entries are service attempts, not confirmation of equipment state. Outside observations are matching reports, not proof that a service completed.</p>${error}<div class="action-history" role="region" aria-label="Controller action history" tabindex="0">${rows || `<p>${empty}</p>`}</div>`;
  }

  _actionHistoryControls() {
    const setup = this._setup;
    const options = (values, selected) => values.map(([value, label]) =>
      `<option value="${value}" ${selected === value ? "selected" : ""}>${label}</option>`).join("");
    const modes = [["", "All types"], ["state", "State"], ["live", "Live"], ["simulation", "Simulated"], ["external", "Outside"], ["control", "Controller"]];
    const statuses = [["", "All outcomes"], ["observed", "Observed"], ["attempted", "Attempted"], ["failed", "Failed"], ["proposed", "Proposed"], ["requested", "Requested"], ["review", "Review"], ["decision", "Decision"]];
    return `<div class="action-history-controls"><select aria-label="Filter history by type" data-history-filter="mode">${options(modes, setup.actionHistoryMode)}</select><select aria-label="Filter history by outcome" data-history-filter="status">${options(statuses, setup.actionHistoryStatus)}</select><button class="setup-secondary" data-action="setup-refresh-action-history" ${setup.actionHistoryLoading ? "disabled" : ""}>${setup.actionHistoryLoading ? "Loading…" : "Refresh history"}</button></div>`;
  }

  _isEmbeddedInYad() {
    for (let node = this.parentNode; node; node = node.parentNode || node.host) {
      if (node.localName === "yad-widget-card") return true;
    }
    return false;
  }

  _setupView() {
    const setup = this._setup;
    const status = setup.controlStatus;
    const warning = status?.enabled && status?.external_review_required
      ? `<b>Controller paused</b> · An outside command requires review. Do not run competing automations while this controller is active.`
      : status?.enabled
      ? `<b>Controller active</b> · Automatic actions can operate equipment. Do not run competing automations while this controller is active. External manual commands may pause control.`
      : status?.starting
        ? `<b>Handover in progress</b> · Do not run competing automations. You can stop the pending handover from Control.`
      : status?.recovery_required
        ? `<b>Handover recovery pending</b> · Equipment control has not resumed. Check the original automations and equipment; recovery may retry automatically after startup.`
        : status
          ? `<b>Simulation mode · Preview only</b> · Proposed controller actions do not operate equipment. Target, boost and schedule controls elsewhere on the card still change Home Assistant and may affect your equipment. If you have existing equipment automations, keep them enabled.`
          : `<b>Controller status unavailable</b> · Do not change the original automations until you have checked their status and the integration.`;
    const controlIssues = status?.enabled && Array.isArray(status.issues) ? status.issues : [];
    const outsideCommands = Array.isArray(status?.external_commands) ? status.external_commands : [];
    const pendingTargets = Object.entries(status?.pending_targets || {});
    const pendingModes = Object.entries(status?.pending_modes || {});
    const outsideDetails = outsideCommands.length
      ? `<p>Flagged service calls (most recent last):</p>${outsideCommands.map((command) => `<div>${ccEscape(new Date(command.at).toLocaleString())} · <b>${ccEscape(command.service)}</b> · ${ccEscape(command.targets)}</div>`).join("")}<p>These calls may be unrelated; their originating automation is not identified here.</p>`
      : `<p>No command details were captured for this review.</p>`;
    const issueAlerts = [...new Set([
      status?.last_error,
      ...controlIssues.filter((issue) => issue !== "An external control command requires review; equipment control is paused"),
    ].filter((issue) => typeof issue === "string" && issue))].map((issue) =>
      `<div class="setup-alert" role="alert">${ccEscape(issue)}</div>`
    ).join("");
    const heading = `<div class="setup-heading"><div><span class="eyebrow">ADMINISTRATION</span><h2>Climate setup</h2></div><button class="setup-close" data-action="setup-close" aria-label="Close setup">×</button></div><div class="setup-warning">${warning} Status is checked when setup opens or preview refreshes.</div>${status?.recovery_required ? `<div class="setup-alert" role="alert">A previous handover requires review. Equipment control has not resumed. Check the original automations and equipment.</div>` : ""}${status?.external_review_required ? `<div class="setup-alert" role="alert">An outside command requires review${status.enabled ? "; automatic equipment control is paused" : " before enabling control"}. Open the Control tab to review it.${outsideDetails}</div>` : ""}${pendingTargets.length ? `<div class="setup-alert" role="alert">Outside target changes await a matching report or review; affected equipment is held. ${pendingTargets.map(([entity, target]) => `${target.source ? `${ccEscape(target.source)} → ` : ""}${ccEscape(entity)}: ${ccEscape(target.value)}`).join("; ")}</div>` : ""}${pendingModes.length ? `<div class="setup-alert" role="alert">Outside mode changes await a matching report or review; affected equipment is held. ${pendingModes.map(([entity, mode]) => `${ccEscape(entity)}: ${ccEscape(mode.mode)}`).join("; ")}</div>` : ""}${issueAlerts}`;
    if (setup.loading) return `<section class="setup-overlay" role="dialog" aria-modal="true" aria-label="Climate setup">${heading}<div class="empty">Loading setup…</div></section>`;
    if (!setup.draft) return `<section class="setup-overlay" role="dialog" aria-modal="true" aria-label="Climate setup">${heading}<div class="setup-alert" role="alert">${ccEscape(setup.error || "Setup is unavailable.")}</div><p>Install the companion integration and sign in as an administrator to use setup.</p></section>`;
    const draft = setup.draft;
    const field = (label, key, domains) => this._setupSelect(label, "global", key, 0, draft[key], domains);
    let body;
    if (setup.tab === "global") {
      body = `<div class="setup-card"><div class="setup-section-head"><div><h3>Shared entities</h3><p>Choose the schedules, occupancy and equipment used throughout your home. New installation? Create the required helpers in Home Assistant and select them here. <a href="https://github.com/therealcarnivor/climate-control-center#creating-helpers" target="_blank" rel="noopener noreferrer">Helper setup guide</a></p><p>Copy dashboard setup is optional; it copies the card's current entities, not automations.</p></div><button class="setup-secondary" data-action="setup-import">Copy dashboard setup</button></div><div class="setup-grid">
        ${field("Occupancy", "occupancy", ["input_boolean"])}${field("Heating schedule", "heating_schedule", ["schedule"])}${field("AC schedule", "ac_schedule", ["schedule"])}${field("Boiler", "boiler", ["climate"])}${field("Outdoor temperature", "outdoor", ["sensor"])}${field("Weather fallback", "weather", ["weather"])}
      </div></div><section class="setup-card" aria-label="YAD embedding"><h3>YAD embedding</h3><p>${this._isEmbeddedInYad() ? "YAD embedding detected for this card." : "YAD embedding not detected for this card."}</p></section>`;
    } else if (setup.tab === "systems") {
      body = `<div class="setup-section-head"><div><h3>Multisplit systems</h3><p>Group indoor units that share one outdoor unit.</p></div><button class="setup-secondary" data-action="setup-add-system">＋ Add system</button></div>${draft.systems.length ? draft.systems.map((system, index) => `<div class="setup-card"><div class="setup-section-head"><h3>${ccEscape(system.name || "New system")}</h3><button class="setup-remove" data-action="setup-remove-system" data-index="${index}">Remove</button></div><div class="setup-grid"><label class="setup-field"><span>System name</span><input data-setup-scope="systems" data-field="name" data-index="${index}" value="${ccEscape(system.name)}"></label>${this._setupSelect("Mode helper (required for AC control)", "systems", "mode_helper", index, system.mode_helper, ["input_select"])}</div></div>`).join("") : `<div class="empty">No multisplit systems added yet.</div>`}`;
    } else if (setup.tab === "rooms") {
      const room = draft.rooms[setup.selected];
      const index = setup.selected;
      const select = (label, key, domains) => this._setupSelect(label, "rooms", key, index, room[key], domains);
      body = `<div class="setup-section-head"><div><h3>Areas and equipment</h3><p>Add an area, then choose its connected entities.</p></div><button class="setup-secondary" data-action="setup-add-room">＋ Add area</button></div><div class="setup-areas"><div class="setup-area-list">${draft.rooms.map((item, i) => `<button class="${i === index ? "selected" : ""}" data-action="setup-room" data-index="${i}">${ccEscape(item.name || "New area")}</button>`).join("")}</div>${room ? `<div class="setup-card"><div class="setup-section-head"><h3>${ccEscape(room.name || "New area")}</h3><button class="setup-remove" data-action="setup-remove-room" data-index="${index}">Remove area</button></div><section aria-label="General Area details"><h3>General Area details</h3><div class="setup-grid">
        <label class="setup-field"><span>Area name</span><input data-setup-scope="rooms" data-field="name" data-index="${index}" value="${ccEscape(room.name)}"></label>${this._setupPicker("Home Assistant area (optional)", "rooms", "area_id", index, room.area_id, "area")}
        ${select("Room temperature", "sensor", ["sensor"])}${select("Window sensor", "window", ["binary_sensor"])}
        </div></section><section aria-label="Radiator"><h3>Radiator</h3><div class="setup-grid">
        ${select("Radiator", "radiator", ["climate"])}${select("Radiator target", "heat_target", ["input_number", "number"])}${select("Radiator boost", "heat_boost", ["timer"])}${select("Radiator running state", "running", ["sensor"])}
        </div></section><section aria-label="AC"><h3>AC</h3><div class="setup-grid">
        ${select("Air conditioner", "ac", ["climate"])}${select("AC target", "ac_target", ["input_number", "number"])}${select("AC boost", "ac_boost", ["timer"])}${select("AC manual override", "override", ["input_boolean"])}
        ${this._setupPicker("Multisplit system", "rooms", "ac_system", index, room.ac_system, "system")}
        ${this._setupACSetting("Fan mode", "fan_mode", index, room)}${this._setupACSetting("Swing mode", "swing_mode", index, room)}${this._setupACSetting("Horizontal swing mode", "swing_horizontal_mode", index, room)}
      </div><p>Fan and swing settings apply only when the controller starts an AC unit from off. Outside fan/swing changes are accepted until the next start. Commands to the same unit are spaced one second apart.</p></section></div>` : `<div class="empty">Add an area to configure its equipment.</div>`}</div>`;
    } else if (setup.tab === "agile") {
      body = this._agileSetupView();
    } else if (setup.tab === "control") {
      const automations = setup.automations || [];
      const candidates = automations.filter((item) => item.candidate);
      const others = automations.filter((item) => !item.candidate);
      const missing = setup.selectedAutomations.filter((id) => !automations.some((item) => item.entity_id === id));
      const record = setup.handover || {};
      const choice = (item, readOnly = false) => {
        const state = this._hass?.states?.[item.entity_id]?.state;
        const status = state === "on" ? "on" : state === "off" ? "off" : "unknown";
        const label = status === "on" ? "Enabled" : status === "off" ? "Disabled" : "Unavailable";
        const selected = readOnly ? record.legacy?.includes(item.entity_id) : setup.selectedAutomations.includes(item.entity_id);
        return `<label class="setup-automation"><input type="checkbox" data-control-automation="${ccEscape(item.entity_id)}" ${selected ? "checked" : ""} ${readOnly ? "disabled" : ""}><span><strong>${ccEscape(item.name)}</strong><small>${ccEscape(item.entity_id)}</small><small class="automation-status automation-status--${status}"><span aria-hidden="true">${status === "on" ? "●" : status === "off" ? "○" : "?"}</span> ${label}</small><small>${ccEscape([item.name_match ? "Matches an original automation name" : "", item.devices?.length ? `References ${item.devices.join(", ")}` : ""].filter(Boolean).join(" · ") || "Not automatically identified")}</small></span></label>`;
      };
      const controls = status?.enabled
        ? `<p>Selected automations are disabled while control is active. Stopping control restores their recorded pre-handover states.</p>${!record.original_automation_states && record.legacy?.length ? `<div class="setup-alert" role="alert">This handover predates state recording. You must review and restore its automations manually.</div>` : ""}${candidates.length ? `<div class="setup-grid">${candidates.map((item) => choice(item, true)).join("")}</div>` : ""}${others.length ? `<details><summary>Other automations (${others.length})</summary><div class="setup-grid">${others.map((item) => choice(item, true)).join("")}</div></details>` : ""}<button class="setup-secondary" data-action="control-stop" ${this._busy ? "disabled" : ""}>Stop control and restore automations</button>${status.external_review_required || pendingTargets.length || pendingModes.length ? `<button class="setup-secondary" data-action="control-review" ${this._busy ? "disabled" : ""}>Review outside command</button>` : ""}`
        : status?.starting
          ? `<p>The handover is still in progress.</p><button class="setup-secondary" data-action="control-stop" ${this._busy ? "disabled" : ""}>Stop pending handover</button>`
        : status?.recovery_required
          ? `<p>${record.restoration_pending ? "Automation restoration was interrupted. Review the equipment and retry stopping control." : record.migration_pending || record.configuration_pending ? "An interrupted change requires stopping and reviewing the equipment before a new handover." : record.pending_recovery ? "Review and release the radiator below before resuming the recorded handover." : "Review the equipment and confirmed automations before resuming the recorded handover."}</p>${!record.pending_recovery && !record.migration_pending && !record.configuration_pending && !record.restoration_pending ? `<button class="setup-secondary" data-action="control-resume" ${this._busy ? "disabled" : ""}>Resume after review</button>` : ""}<button class="setup-secondary" data-action="control-stop" ${this._busy ? "disabled" : ""}>Stop and restore automations</button>`
          : status && setup.handover
            ? `<p>Review possible competing automations below. New matches are suggestions, not proof, and start unchecked. Select each automation that controls this equipment, including any under Other automations. Discovery can miss templates and differently configured automations.</p>${!setup.automationSelection ? `<div class="setup-alert" role="alert">Update the companion integration to save automation choices.</div>` : ""}${candidates.length ? `<div class="setup-grid">${candidates.map((item) => choice(item)).join("")}</div>` : `<p>No likely legacy automations found. Check for other controllers before continuing.</p>`}${others.length ? `<details><summary>Other automations (${others.length})</summary><div class="setup-grid">${others.map((item) => choice(item)).join("")}</div></details>` : ""}${missing.length ? `<div class="setup-alert" role="alert">Previously selected automations are missing. Restore or deselect them before handover.</div><div class="setup-grid">${missing.map((id) => choice({ entity_id: id, name: id, state: "missing" })).join("")}</div>` : ""}<p>Save your choices to keep them across devices and restarts. Confirmed automations will be disabled and their active runs stopped. Wait for outside commands to finish; simulated pauses will be cleared.</p><button class="setup-secondary" data-action="control-save-selection" ${this._busy || !setup.automationSelection || !this._automationSelectionDirty() ? "disabled" : ""}>Save automation choices</button>${status.external_review_required ? `<button class="setup-secondary" data-action="control-review" ${this._busy ? "disabled" : ""}>Review outside command</button>` : ""}<button class="primary" data-action="control-takeover" ${this._busy || this._setupDirty() || !setup.automationSelection || this._automationSelectionDirty() || missing.length ? "disabled" : ""}>Review and take control</button>`
            : `<p>Controller status is unavailable. Reopen setup after updating the integration.</p>`;
      const recoveryIds = new Set(status?.recovery_holds || []);
      if (status?.recovery_required && record.pending_recovery) recoveryIds.add(record.pending_recovery);
      const recoveryHolds = [...recoveryIds].map((id) => {
        const state = this._hass.states[id];
        const available = state && !["unknown", "unavailable"].includes(state.state) && state.last_updated;
        return `<div class="control-review-item"><b>${ccEscape(id)}</b><span>Interrupted recovery · Reported mode: ${ccEscape(state?.state || "unavailable")} · Reported target: ${ccEscape(state?.attributes?.temperature ?? "unavailable")}</span><button class="setup-secondary" data-action="control-release-recovery" data-id="${ccEscape(id)}" ${this._busy || !available ? "disabled" : ""}>Review and release radiator</button></div>`;
      }).join("");
      body = `${this._notificationsSection()}<div class="setup-card"><div class="setup-section-head"><div><h3>Equipment control</h3><p>Only confirmed automations are disabled; stopping restores their states when recorded. If no other automation controls your equipment, leave the selection empty.</p></div></div>${controls}${setup.controlReview ? this._controlReviewView() : ""}${recoveryHolds}</div>`;
    } else {
      const preview = setup.preview;
      const devices = draft.rooms.flatMap((room) => [["radiator", "Radiator"], ["ac", "Air conditioner"]]
        .filter(([key]) => room[key]).map(([key, label]) => ({ id: room[key], name: `${room.name || "Area"} · ${label}` })));
      const orphans = Object.keys(setup.exclusions).filter((id) => !devices.some((device) => device.id === id));
      const live = status?.enabled === true;
      const canChange = live || (status && !status.recovery_required && !status.starting);
      body = `<div class="setup-card"><div class="setup-section-head"><div><h3>Control preview</h3><p>Preview requests do not operate devices or start takeover. ${live ? "The active controller can still operate equipment." : "Keep existing automations enabled during simulation."}</p></div><button class="setup-secondary" data-action="setup-preview" ${this._busy || this._setupDirty() || setup.previewRunning ? "disabled" : ""}>${setup.previewRunning ? "Updating…" : "Run preview"}</button></div><div class="preview-toolbar"><button class="setup-secondary" data-action="setup-live-preview" aria-pressed="${setup.livePreview}">${setup.livePreview ? "Disable live preview" : "Enable live preview"}</button><span>${setup.livePreview ? this._setupDirty() ? "Paused: save setup to resume." : "Live preview on · updates on input changes and every 30 seconds" : "Live preview off"}</span></div>${setup.previewError ? `<div class="setup-alert" role="alert">Preview failed: ${ccEscape(setup.previewError)}${preview ? " · Last successful snapshot is stale." : ""}</div>` : ""}${preview ? `<div class="setup-preview"><p>${setup.previewStale || this._setupDirty() ? "<b>Stale snapshot</b> · " : ""}${preview.captured_at ? `Captured ${ccEscape(new Date(preview.captured_at).toLocaleString())}` : "Capture time unavailable"}</p><h3>${preview.actions.length} proposed ${preview.actions.length === 1 ? "action" : "actions"}</h3>${preview.actions.map((action) => `<div>${ccEscape(action.entity_id)} · ${ccEscape(action.operation)}${action.value == null ? "" : ` · ${ccEscape(action.value)}`}</div>`).join("") || "<p>No immediate actions proposed. Check inputs and warnings below.</p>"}${preview.issues.length ? `<h3>Needs attention</h3>${preview.issues.map((issue) => `<div>${ccEscape(issue)}</div>`).join("")}` : ""}${(preview.limitations || []).map((issue) => `<p>${ccEscape(issue)}</p>`).join("")}${this._previewContext(preview, draft)}</div>` : `<div class="empty">Run a preview to inspect the current configuration.</div>`}</div><div class="setup-card"><div class="setup-section-head action-history-head"><h3>Recent history</h3>${this._actionHistoryControls()}</div>${setup.actionHistoryError ? `<div class="setup-alert" role="alert">History refresh failed: ${ccEscape(setup.actionHistoryError)}${setup.actionHistory ? " · Showing last successful history." : ""}</div>` : ""}${setup.actionHistory ? this._previewActionHistory(setup.actionHistory) : `<p>${setup.actionHistoryLoading ? "Loading history…" : "History unavailable."}</p>`}</div>
      <div class="setup-card"><h3 class="setup-pauses-heading"><button class="setup-pauses-toggle" data-action="setup-toggle-pauses" aria-expanded="${setup.schedulePausesExpanded}" aria-controls="setup-schedule-pauses">${live ? "Schedule pauses" : "Simulated schedule pauses"}<span aria-hidden="true">${setup.schedulePausesExpanded ? "▴" : "▾"}</span></button></h3><div id="setup-schedule-pauses" ${setup.schedulePausesExpanded ? "" : "hidden"}><div class="setup-section-head"><p>${live ? "Pause scheduled control without turning the device off. Boosts still work; control resumes at the next verified schedule period." : "Test exclusions in the preview only; these buttons do not change devices or automations."}</p>${!live && canChange && Object.keys(setup.exclusions).length ? `<button class="setup-secondary" data-action="setup-clear-exclusions" ${this._busy || this._setupDirty() ? "disabled" : ""}>Clear simulations</button>` : ""}</div>${[...devices, ...orphans.map((id) => ({ id, name: `${id} · no longer configured` }))].map((device) => {
        const record = setup.exclusions[device.id];
        const label = record ? record.resume_at ? `${live ? "Paused" : "Simulated"} until ${new Date(record.resume_at).toLocaleString()}` : `${live ? "Paused" : "Simulated"} · requires review` : live ? "Scheduled control enabled" : "Included in preview";
        return `<div class="setup-pause"><div><b>${ccEscape(device.name)}</b><small>${ccEscape(label)}</small></div><button class="setup-secondary" data-action="setup-exclusion" data-id="${ccEscape(device.id)}" ${this._busy || this._setupDirty() || !canChange ? "disabled" : ""}>${live ? record ? "Resume schedule" : "Pause schedule" : record ? "Clear simulation" : "Simulate pause"}</button></div>`;
      }).join("") || `<p>No configured devices yet.</p>`}</div></div>`;
    }
    return `<section class="setup-overlay" role="dialog" aria-modal="true" aria-label="Climate setup">${heading}<div class="setup-tabs">${[["global", "Shared"], ["systems", "Multisplits"], ["rooms", "Areas"], ["agile", "Agile"], ["preview", "Preview"], ["control", "Control"]].map(([key, label]) => `<button data-action="setup-tab" data-tab="${key}" class="${setup.tab === key ? "selected" : ""}" ${setup.tab === key ? 'aria-current="page"' : ""}>${label}</button>`).join("")}</div>${setup.error ? `<div class="setup-alert" role="alert">${ccEscape(setup.error)}</div>` : ""}${setup.message ? `<div class="setup-message">${ccEscape(setup.message)}</div>` : ""}<div class="setup-body">${body}</div><div class="setup-footer"><span>${this._setupDirty() ? "Unsaved changes" : setup.revision ? "Setup saved" : "No setup saved yet"}</span><button class="primary" data-action="setup-save" ${this._busy || !this._setupDirty() ? "disabled" : ""}>Save setup</button></div></section>`;
  }

  _overrideDialog() {
    const editor = this._overrideEditor;
    if (!editor) return "";
    const time = `${String(editor.hour).padStart(2, "0")}:${String(editor.minute).padStart(2, "0")}`;
    return `<div class="schedule-confirm-overlay"><section class="schedule-confirm override-dialog" role="dialog" aria-modal="true" aria-labelledby="override-end-title"><h3 id="override-end-title">Manual override stops at</h3><p>The next occurrence of this time, in Home Assistant's time zone. Scheduled control resumes then.</p><label>Time <input type="time" step="300" value="${time}" data-override-time aria-label="Override end time"></label><label>Hours <b data-override-value="hour">${String(editor.hour).padStart(2, "0")}</b><input type="range" min="0" max="23" step="1" value="${editor.hour}" data-override-slider="hour" aria-label="Hours"></label><label>Minutes <b data-override-value="minute">${String(editor.minute).padStart(2, "0")}</b><input type="range" min="0" max="55" step="5" value="${editor.minute}" data-override-slider="minute" aria-label="Minutes"></label>${editor.error ? `<p role="alert">${ccEscape(editor.error)}</p>` : ""}<div class="schedule-actions">${editor.until ? `<button class="schedule-secondary" data-action="override-end-remove">Remove time</button>` : ""}<button class="schedule-secondary" data-action="override-end-close">Cancel</button><button class="primary" data-action="override-end-save" ${editor.invalid ? "disabled" : ""}>Save</button></div></section></div>`;
  }

  _render() {
    if (!this._config || !this._hass) return;
    const scheduleExit = this._scheduleExit ? `<div class="schedule-confirm-overlay"><section class="schedule-confirm" role="dialog" aria-modal="true" aria-labelledby="schedule-confirm-title" aria-describedby="schedule-confirm-text"><h3 id="schedule-confirm-title">Unsaved schedule changes</h3><p id="schedule-confirm-text">Discard your changes and leave the editor?</p><div class="schedule-actions"><button class="schedule-secondary" data-action="schedule-keep-editing">Keep editing</button><button class="primary" data-action="schedule-discard-leave">Discard changes</button></div></section></div>` : "";
    const markup = `<style>${ClimateControlCenter.styles}</style><ha-card${this._isEmbeddedInYad() ? "" : ' class="standard-dashboard"'}><div class="shell">${this._header()}<nav>${[["home", "Home"], ["rooms", "Areas"], ["schedules", "Schedules"], ["history", "History"]].map(([key, label]) => `<button data-action="tab" data-tab="${key}" class="${this._tab === key ? "active" : ""}" ${this._tab === key ? 'aria-current="page"' : ""}>${label}</button>`).join("")}</nav>${this._error ? `<div class="error" role="alert">${ccEscape(this._error)} <button data-action="dismiss" aria-label="Dismiss error">×</button></div>` : ""}<div class="content">${this._tab === "home" ? this._homeView() : this._tab === "rooms" ? this._roomsView() : this._tab === "schedules" ? this._scheduleView() : this._historyView()}</div>${this._setup ? this._setupView() : ""}${scheduleExit}${this._overrideDialog()}</div></ha-card>`;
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

  _clearScheduleDraft() {
    this._schedule = null;
    this._scheduleDay = null;
    this._scheduleSnapshot = null;
    this._scheduleExit = null;
    this._error = "";
  }

  async _leaveSchedule(destination) {
    if (this._schedule && JSON.stringify(this._schedule) !== this._scheduleSnapshot) {
      this._scheduleExit = destination;
      this._render();
      this.shadowRoot.querySelector('[data-action="schedule-keep-editing"]')?.focus();
      return;
    }
    await this._continueScheduleExit(destination);
  }

  async _continueScheduleExit(destination) {
    this._clearScheduleDraft();
    if (destination.action === "setup-open") {
      await this._openSetup();
    } else if (destination.action === "review-open") {
      await this._openSetup();
      if (!this._setup?.draft) return;
      this._setup.tab = "control";
      await this._openControlReview();
    } else {
      if (destination.action === "tab") this._tab = destination.tab;
      else this._scheduleKind = destination.kind;
      this._render();
    }
  }

  async _click(event) {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled || this._busy) return;
    const { action, id, index, kind, day, tab, delta, field } = button.dataset;
    try {
      if (this._overrideEditor && !["override-end-save", "override-end-remove", "override-end-close"].includes(action)) return;
      if (this._scheduleExit && !["schedule-keep-editing", "schedule-discard-leave"].includes(action)) return;
      if (action === "override-end-open") {
        const until = this._controlOverrides?.[id]?.until;
        const instant = until ? new Date(until) : new Date(Math.ceil(Date.now() / 300000) * 300000);
        const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
          timeZone: this._hass?.config?.time_zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
        }).formatToParts(instant).map((part) => [part.type, part.value]));
        this._overrideEditor = { id, until, hour: Number(parts.hour), minute: Number(parts.minute), error: "" };
        this._render();
        this.shadowRoot.querySelector('[data-override-slider="hour"]')?.focus();
      } else if (action === "override-end-close") {
        this._overrideEditor = null;
        this._render();
        this.shadowRoot.querySelector('[data-action="override-end-open"]')?.focus();
      } else if (action === "override-end-save" || action === "override-end-remove") {
        const editor = this._overrideEditor;
        if (!editor) return;
        const time = action === "override-end-remove" ? null : `${String(editor.hour).padStart(2, "0")}:${String(editor.minute).padStart(2, "0")}`;
        this._busy = true;
        try {
          const result = await this._hass.callWS({ type: "climate_control_center/manual_override_end", entity_id: editor.id, time });
          if (!result || !(result.until === null || typeof result.until === "string")) throw new Error("Invalid controller response");
          if (this._controlOverrides?.[editor.id]) {
            this._controlOverrides[editor.id].until = result.until;
            this._controlOverrides[editor.id].manual = true;
          }
          this._overrideEditor = null;
          this._render();
        } catch (error) {
          editor.error = error?.message || String(error);
        } finally {
          this._busy = false;
          this._render();
        }
      } else if (action === "schedule-keep-editing") {
        this._scheduleExit = null;
        this._render();
        this.shadowRoot.querySelector('[data-action="cancel-schedule"]')?.focus();
      } else if (action === "schedule-discard-leave") {
        await this._continueScheduleExit(this._scheduleExit);
      } else if (action === "setup-open" || action === "review-open") {
        await this._leaveSchedule({ action });
      } else if (action === "setup-close") {
        if ((this._setupDirty() || this._automationSelectionDirty()) && !confirm("Discard unsaved setup or automation choice changes?")) return;
        this._stopLivePreview();
        this._setup = null;
        this._render();
        void this._refreshSharedConfiguration();
      } else if (action === "setup-tab") {
        this._setup.tab = tab;
        if (this._setup.timePicker) {
          this._setup.timePicker = "";
          this._queueAgileApply();
        }
        this._render();
        if (tab === "preview") await this._refreshActionHistory();
        if (tab === "agile") {
          await this._refreshAgile();
          this._render();
        }
      } else if (action === "agile-add-window") {
        const list = button.dataset.list;
        const agile = this._setup.draft.agile ||= {};
        const [from, to] = list === "must_have" ? ["05:00", "06:00"] : ["16:00", "19:00"];
        (agile[list] ||= []).push({ days: [...CLIMATE_CENTER_DAYS], from, to });
        this._agileChanged();
      } else if (action === "agile-remove-window") {
        this._setup.draft.agile[button.dataset.list].splice(Number(index), 1);
        this._setup.timePicker = "";
        this._agileChanged();
      } else if (action === "agile-time-open") {
        const key = `${button.dataset.list}:${index}:${button.dataset.field}`;
        this._setup.timePicker = this._setup.timePicker === key ? "" : key;
        this._render();
        if (!this._setup.timePicker) this._queueAgileApply();
      } else if (action === "agile-time-close") {
        this._setup.timePicker = "";
        this._render();
        this._queueAgileApply();
      } else if (action === "agile-time-set") {
        const { list, field, part, value } = button.dataset;
        const window = this._setup.draft.agile[list][Number(index)];
        const [hour, minute] = window[field].split(":");
        window[field] = part === "hour" ? `${value}:${value === "24" ? "00" : minute}` : `${hour}:${value}`;
        if (part === "minute") this._setup.timePicker = "";
        this._agileChanged();
      } else if (action === "agile-price-step") {
        const agile = this._setup.draft.agile ||= {};
        const price = (Number(agile.max_price) || 0) + Number(button.dataset.delta);
        agile.max_price = Math.max(-100, Math.min(1000, Math.round(price * 100) / 100));
        this._agileChanged();
      } else if (action === "agile-generate") {
        await this._agileRequest("climate_control_center/agile/generate", {}, "Agile schedule generated.");
      } else if (action === "agile-toggle") {
        const enabled = !this._agile?.enabled;
        if (this._setup.controlStatus?.enabled && !confirm(`${enabled ? "Switch AC to the Agile schedule" : "Return AC to the normal schedule"}? Equipment may operate immediately.`)) return;
        await this._agileRequest("climate_control_center/agile/enable", { enabled },
          enabled ? "Agile schedule enabled." : "Agile schedule disabled.");
      } else if (action === "setup-import") {
        if (this._setupDirty() && !confirm("Replace your unsaved setup changes?")) return;
        this._importSetup();
      } else if (action === "setup-add-system") {
        let number = 1;
        while (this._setup.draft.systems.some((system) => system.id === `system_${number}`)) number++;
        this._setup.draft.systems.push({ id: `system_${number}`, name: `System ${number}` });
        this._setup.searchQueries = {};
        this._invalidatePreview();
        this._render();
      } else if (action === "setup-remove-system") {
        const system = this._setup.draft.systems[Number(index)];
        if (!confirm(`Remove ${system.name}? Areas assigned to it will need a new multisplit.`)) return;
        this._setup.draft.rooms.forEach((room) => { if (room.ac_system === system.id) delete room.ac_system; });
        this._setup.draft.systems.splice(Number(index), 1);
        this._setup.searchQueries = {};
        this._invalidatePreview();
        this._render();
      } else if (action === "setup-add-room") {
        this._setup.draft.rooms.push({ name: "" });
        this._setup.selected = this._setup.draft.rooms.length - 1;
        this._invalidatePreview();
        this._render();
      } else if (action === "setup-room") {
        this._setup.selected = Number(index);
        this._setup.searchQueries = {};
        this._render();
      } else if (action === "setup-remove-room") {
        const room = this._setup.draft.rooms[Number(index)];
        if (!confirm(`Remove ${room.name || "this area"} from the setup? Removed equipment stays in its current state.`)) return;
        this._setup.draft.rooms.splice(Number(index), 1);
        this._setup.searchQueries = {};
        this._setup.selected = Math.max(0, Math.min(this._setup.selected, this._setup.draft.rooms.length - 1));
        this._invalidatePreview();
        this._render();
      } else if (action === "setup-save") {
        if (this._setup.controlStatus?.enabled && !confirm("Apply these configuration changes to active control? Equipment may operate immediately. Removed devices stay in their current state.")) return;
        await this._saveSetup();
      } else if (action === "setup-preview") {
        await this._previewSetup();
      } else if (action === "setup-refresh-action-history") {
        await this._refreshActionHistory();
      } else if (action === "setup-live-preview") {
        this._toggleLivePreview();
      } else if (action === "setup-toggle-pauses") {
        this._setup.schedulePausesExpanded = !this._setup.schedulePausesExpanded;
        this._render();
      } else if (action === "setup-exclusion") {
        await this._toggleSetupExclusion(id);
      } else if (action === "setup-clear-exclusions") {
        if (!confirm("Clear all simulated pauses? This will not change any equipment.")) return;
        await this._clearSetupExclusions();
      } else if (action === "setup-toggle-notifications") {
        this._setup.notificationsExpanded = !this._setup.notificationsExpanded;
        this._render();
      } else if (action === "notification-add") {
        const device = this.shadowRoot.querySelector("[data-notification-device]")?.value;
        if (device) await this._saveNotifications([...this._setup.notifications.targets, device]);
      } else if (action === "notification-remove") {
        await this._saveNotifications(this._setup.notifications.targets.filter((item) => item !== id));
      } else if (action === "control-save-selection") {
        await this._saveAutomationSelection();
      } else if (action === "control-takeover") {
        const selected = this._setup.selectedAutomations;
        const discovered = this._setup.automations.filter((item) => item.candidate).map((item) => item.entity_id);
        const skipped = discovered.filter((id) => !selected.includes(id));
        if (!confirm(`Take control of equipment?\n\nDisable and stop these automations:\n${selected.join("\n") || "(none)"}\n\nSuggested matches not selected:\n${skipped.join("\n") || "(none)"}\n\nConfirm no other automation controls this equipment, outside commands have finished, and you have reviewed the preview. Simulated pauses will be cleared and equipment may operate immediately.`)) return;
        await this._controlRequest("takeover", {
          automations: selected, reviewed: this._setup.automations, revision: this._setup.revision,
        });
      } else if (action === "control-stop") {
        const original = this._setup.handover?.original_automation_states;
        const details = original
          ? Object.entries(original).map(([id, state]) => `${id}: ${state === "on" ? "enable" : "disable"}`).join("\n") || "(none)"
          : "Previous states were not recorded; review the automations manually.";
        if (!confirm(`Stop the controller and restore the recorded automation states?\n\n${details}\n\nRestored automations may operate equipment. Check the equipment and other controllers first.`)) return;
        await this._controlRequest("stop", { restore_automations: true });
      } else if (action === "control-resume") {
        if (!confirm("Resume equipment control? Confirm you have checked the equipment and original automations, and that all outside commands have finished. The controller may act immediately.")) return;
        await this._controlRequest("resume");
      } else if (action === "control-release-recovery") {
        const setup = this._setup;
        setup.error = "";
        this._busy = true;
        this._render();
        let state;
        try {
          state = await this._hass.callWS({ type: "climate_control_center/control/recovery_snapshot", entity_id: id });
        } finally {
          this._busy = false;
          this._render();
        }
        if (state?.entity_id !== id || !state.last_updated || typeof state.state !== "string"
          || ["unknown", "unavailable"].includes(state.state)) throw new Error("Radiator state is unavailable. Refresh before reviewing recovery.");
        if (!confirm(`Release the interrupted recovery hold for ${id}?\n\nReported mode: ${state.state}\nReported target: ${state.temperature ?? "unavailable"}\n\nConfirm you have checked the radiator and that outside commands have finished. The controller may operate it immediately.`)) return;
        await this._controlRequest("release_recovery", {
          entity_id: id, expected_state: state.state, expected_updated: state.last_updated,
        });
      } else if (action === "control-review") {
        await this._openControlReview();
      } else if (action === "control-review-refresh") {
        await this._openControlReview();
      } else if (action === "control-review-close") {
        this._setup.controlReview = null;
        this._render();
      } else if (action === "control-review-confirm") {
        const status = this._setup.controlReview?.status;
        if (!status) throw new Error("Refresh the review before confirming.");
        await this._controlRequest("review_command", status.external_review_required
          ? { review_kind: "external", expected_commands: status.external_commands || [] }
          : { review_kind: "modes", expected_modes: status.pending_modes || {} });
        await this._openControlReview();
      } else if (action === "control-review-choice") {
        const review = this._setup.controlReview;
        const target = review?.targets.find((item) => item.entity === id);
        if (!target || target.reported === null || !["retry", "reported"].includes(kind)) {
          throw new Error("Target review is out of date. Refresh the review.");
        }
        this._setup.error = "";
        review.choice = { ...target, resolution: kind };
        this._render();
      } else if (action === "control-review-cancel") {
        this._setup.controlReview.choice = null;
        this._render();
      } else if (action === "control-review-resolve") {
        const choice = this._setup.controlReview?.choice;
        if (!choice) throw new Error("Choose a target resolution first.");
        await this._controlRequest("resolve_target", {
          entity_id: choice.entity, expected: choice.pending,
          reported: choice.reported, resolution: choice.resolution,
        });
        await this._openControlReview();
      } else if (action === "more") {
        this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: id }, bubbles: true, composed: true }));
      } else if (action === "tab") {
        if (this._loading) return;
        if (tab === this._tab) return;
        await this._leaveSchedule({ action, tab });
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
        await this._manualAction(id, "set_value", next);
      } else if (action === "boost") {
        await this._manualAction(id, this._value(id) === "active" ? "cancel" : "start");
      } else if (action === "schedule-kind") {
        if (this._loading) return;
        if (kind === this._scheduleKind) return;
        await this._leaveSchedule({ action, kind });
      } else if (action === "cancel-schedule") {
        this._clearScheduleDraft();
        this._render();
      } else if (action === "load-schedule") {
        await this._loadSchedule();
      } else if (action === "save-schedule") {
        await this._saveSchedule();
      } else if (action === "schedule-day") {
        this._scheduleDay = this._scheduleDay === day ? null : day;
        this._render();
      } else if (action === "add-block") {
        (this._schedule[day] ||= []).push({ from: "09:00:00", to: "10:00:00" });
        this._render();
      } else if (action === "schedule-adjust") {
        const time = this._schedule[day][Number(index)][field];
        const minutes = Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));
        this._setScheduleMinutes(day, Number(index), field, minutes + Number(delta));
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
      if (this._setup) this._setup.error = error?.message || String(error);
      else this._error = error?.message || String(error);
      this._render();
    }
  }

  _change(event) {
    const input = event.target;
    if (input.dataset.overrideTime !== undefined && this._overrideEditor) {
      if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(input.value) || Number(input.value.slice(3)) % 5) {
        this._overrideEditor.error = "Choose a time in five-minute increments.";
        this._overrideEditor.invalid = true;
      } else {
        this._overrideEditor.hour = Number(input.value.slice(0, 2));
        this._overrideEditor.minute = Number(input.value.slice(3, 5));
        this._overrideEditor.error = "";
        this._overrideEditor.invalid = false;
      }
      this._render();
      return;
    }
    if (input.dataset.historyFilter && this._setup) {
      if (input.dataset.historyFilter === "mode") this._setup.actionHistoryMode = input.value;
      else if (input.dataset.historyFilter === "status") this._setup.actionHistoryStatus = input.value;
      this._render();
      return;
    }
    if (input.dataset.notificationCategory !== undefined && this._setup?.notifications && !this._busy) {
      const setup = this._setup;
      const id = input.dataset.notificationCategory;
      const categories = setup.notifications.categories.filter((value) => value !== id);
      if (input.checked) categories.push(id);
      void this._saveNotifications(setup.notifications.targets, categories).catch((error) => {
        if (this._setup === setup) {
          setup.error = error?.message || String(error);
          this._render();
        }
      });
      return;
    }
    if (input.dataset.controlAutomation !== undefined && this._setup) {
      const id = input.dataset.controlAutomation;
      this._setup.selectedAutomations = this._setup.selectedAutomations.filter((value) => value !== id);
      if (input.checked) this._setup.selectedAutomations.push(id);
      this._render();
      return;
    }
    if (input.dataset.agileCompare !== undefined && this._setup?.draft) {
      const agile = this._setupTarget("agile");
      if (input.checked) agile.show_comparison = true;
      else delete agile.show_comparison;
      this._agileChanged();
      return;
    }
    if (input.dataset.agilePrice !== undefined && this._setup?.draft) {
      this._agileChanged();
      return;
    }
    if (input.dataset.agileList !== undefined && this._setup?.draft) {
      const { agileList, agileField, index } = input.dataset;
      const window = this._setup.draft.agile[agileList][Number(index)];
      if (agileField === "day") {
        const days = new Set(window.days);
        if (input.checked) days.add(input.value);
        else days.delete(input.value);
        window.days = CLIMATE_CENTER_DAYS.filter((day) => days.has(day));
      }
      this._agileChanged();
      return;
    }
    if (input.dataset.setupScope && this._setup?.draft) {
      const { setupScope, field, index } = input.dataset;
      const target = this._setupTarget(setupScope, index);
      const picker = input.closest?.("details.setup-picker");
      if (picker) {
        picker.open = false;
        picker.querySelector("summary")?.focus();
        delete this._setup.searchQueries[`${setupScope}:${field}:${index}`];
      }
      if (input.value || field === "name") target[field] = input.value;
      else delete target[field];
      if (setupScope === "rooms" && !input.value && field === "radiator") {
        ["heat_target", "heat_boost", "running"].forEach((key) => delete target[key]);
        if (!target.ac) delete target.window;
      }
      if (setupScope === "rooms" && !input.value && field === "ac") {
        ["ac_target", "ac_boost", "override", "ac_system"].forEach((key) => delete target[key]);
        if (!target.radiator) delete target.window;
      }
      if (setupScope === "rooms" && field === "ac") {
        CLIMATE_CENTER_AC_SETTINGS.forEach((key) => delete target[key]);
      }
      if (setupScope === "agile") this._pruneAgile();
      this._setup.error = "";
      this._setup.message = "";
      this._invalidatePreview();
      if (!this._setupDirty() && this._setup.livePreview) this._queuePreview(0);
      this._render();
      return;
    }
    if (input.dataset.day && this._schedule) {
      if (input.dataset.scheduleSlider !== undefined) return;
      if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(input.value) && !(input.dataset.field === "to" && input.value === "24:00")) {
        this._error = "Use a 24-hour time such as 06:30; an end time may also be 24:00.";
        this._render();
        return;
      }
      this._schedule[input.dataset.day][Number(input.dataset.index)][input.dataset.field] = `${input.value}:00`;
      this._updateScheduleDaySummary(input.dataset.day);
      const slider = input.closest?.(".schedule-time")?.querySelector("[data-schedule-slider]");
      if (slider) {
        const minutes = Number(input.value.slice(0, 2)) * 60 + Number(input.value.slice(3, 5));
        const rounded = Math.min(Number(slider.max), Math.round(minutes / 5) * 5);
        slider.value = String(rounded);
        slider.setAttribute("aria-valuetext", `${String(Math.floor(rounded / 60)).padStart(2, "0")}:${String(rounded % 60).padStart(2, "0")}`);
      }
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
      this._scheduleDay = null;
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
  .override-dialog label{display:grid;grid-template-columns:1fr auto;align-items:center;gap:8px;margin:12px 0;font-weight:700}.override-dialog input[type=range]{grid-column:1 / -1;width:100%;height:44px;accent-color:var(--h-accent,#d4774f)}.override-dialog input[type=time]{max-width:140px;padding:8px;border:1px solid var(--h-border,#e9e1d8);border-radius:8px;background:var(--h-surface,#fff);color:inherit}
  ha-card.standard-dashboard{--h-surface:var(--ha-card-background,var(--card-background-color,var(--primary-background-color,#fff)));--h-surface-2:var(--secondary-background-color,var(--h-surface));--h-text:var(--primary-text-color,#212121);--h-muted:var(--secondary-text-color,#727272);--h-border:var(--divider-color,#e0e0e0);--h-accent:var(--primary-color,#03a9f4);--h-accent-soft:var(--secondary-background-color,var(--h-surface));--h-on-accent:var(--text-primary-color,#fff);color:var(--h-text)}
  .standard-dashboard .home-equipment,.standard-dashboard .home-equipment--off{color:var(--h-text)}.standard-dashboard .stat-icon{background:var(--h-surface);color:var(--h-text)}.standard-dashboard .boost.active{color:var(--h-on-accent)}.standard-dashboard a{color:var(--h-accent)}.standard-dashboard .preview-device{--h-muted:currentColor}
  .standard-dashboard nav{overflow-x:auto;flex-shrink:0}.standard-dashboard nav button{flex:none}
  :host{container-type:inline-size}
  :host{display:block;height:100%;min-height:0;color:var(--h-text,var(--primary-text-color,#2f2a25));font-family:var(--h-font,system-ui,sans-serif)}*{box-sizing:border-box}ha-card{height:100%;min-height:650px;background:var(--h-surface,var(--ha-card-background,#fffcf7));color:inherit;overflow:hidden}.shell{height:100%;min-height:650px;display:flex;flex-direction:column;padding:clamp(18px,2.4vw,36px);gap:18px}button,input,select{font:inherit}button{cursor:pointer;color:inherit}button:disabled{opacity:.45;cursor:not-allowed}button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--h-accent,#d4774f);outline-offset:2px}h1,h2,h3,p{margin:0}h1{font-size:clamp(28px,3vw,44px);letter-spacing:-.05em;line-height:1.1}h1 span{color:var(--h-accent,#d4774f)}h2{font-size:28px;letter-spacing:-.04em}p{color:var(--h-muted,#8c8278);font-size:14px;line-height:1.5}header{display:flex;justify-content:space-between;align-items:center;gap:16px}header p{margin-top:5px}.eyebrow{font-size:10px;font-weight:800;letter-spacing:.14em;color:var(--h-muted,#8c8278)}.brand{color:var(--h-accent,#d4774f);margin-bottom:8px}.header-pills{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}.pill{border:1px solid var(--h-border,#e9e1d8);border-radius:99px;background:transparent;padding:9px 13px;font-size:12px;font-weight:700}.pill i,.summary i,.status i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#c9c1b8;margin-right:6px}.pill i.on,.summary i.on{background:var(--h-sage,#6f9273)}.review-alert{border-color:#e0952f}.pill.review-alert i{background:#e0952f}.summary{display:grid;grid-template-columns:repeat(4,1fr);background:var(--h-surface-2,#f4eee8);border-radius:16px;padding:15px 20px;gap:12px}.summary div{border-right:1px solid var(--h-border,#ded8d0);display:grid;gap:5px}.summary div:last-child{border:0}.summary span{font-size:10px;letter-spacing:.1em;color:var(--h-muted,#8c8278);font-weight:800}.summary b{font-size:15px;text-transform:capitalize}nav{display:flex;border-bottom:1px solid var(--h-border,#e9e1d8);gap:28px}nav button{background:none;border:0;border-bottom:2px solid transparent;padding:8px 0 12px;color:var(--h-muted,#8c8278);font-weight:700}nav button.active{border-color:var(--h-accent,#d4774f);color:var(--h-text,#2f2a25)}.content{flex:1;min-height:0;overflow:auto}.workspace{height:100%;min-height:0;display:grid;grid-template-columns:minmax(210px, .7fr) minmax(0,2fr);gap:28px}.workspace aside{min-height:0;display:flex;flex-direction:column}.section-title{font-size:14px;font-weight:800;display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.section-title span{font-size:11px;color:var(--h-muted,#8c8278);font-weight:600}.room-list{overflow:auto;min-height:0}.room{width:100%;display:flex;align-items:center;text-align:left;gap:11px;padding:10px;border:0;background:transparent;border-radius:13px}.room.selected{background:var(--h-accent-soft,#f9e9df)}.room-icon{display:grid;place-items:center;width:34px;height:34px;border-radius:10px;background:var(--h-surface-2,#f4eee8);color:var(--h-accent,#d4774f);flex:none}.room-label{flex:1;display:grid;gap:3px;min-width:0}.room-label b{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.room-label small{font-size:11px;color:var(--h-muted,#8c8278)}.room strong{font-size:14px}main{overflow:auto;min-width:0}.section-top{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:20px}.section-top h2{margin:6px 0}.room-temp{font-size:34px;font-weight:800;letter-spacing:-.06em;text-align:right}.room-temp small{display:block;font-size:9px;letter-spacing:.08em;color:var(--h-muted,#8c8278)}.device-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.device{border:1px solid var(--h-border,#e9e1d8);border-radius:20px;padding:20px;background:var(--h-surface-2,#f8f4ef)}.device-top,.target{display:flex;justify-content:space-between;align-items:center}.status{font-size:13px;font-weight:700;margin-top:8px;text-transform:capitalize}.heat .status i{background:var(--h-accent,#d4774f)}.cool .status i{background:var(--h-sky,#5f8fb4)}.icon-btn{background:transparent;border:0;font-size:23px;color:var(--h-muted,#8c8278)}.target{margin:24px 0}.target>div:first-child{display:grid;gap:4px}.muted{color:var(--h-muted,#8c8278);font-size:12px}.target strong{font-size:35px;letter-spacing:-.06em}.stepper{display:flex;gap:6px}.stepper button,.day button{width:38px;height:38px;border:1px solid var(--h-border,#e9e1d8);background:var(--h-surface,#fff);border-radius:12px;font-size:20px}.boost{width:100%;border:0;border-radius:12px;text-align:left;padding:12px;background:var(--h-accent-soft,#f9e9df);font-weight:800;color:var(--h-accent,#d4774f)}.boost.active{background:var(--h-accent,#d4774f);color:white}.boost span{float:right;font-weight:500;font-size:11px}.details{margin-top:24px}.entity{display:flex;justify-content:space-between;width:100%;gap:8px;border:0;border-bottom:1px solid var(--h-border,#e9e1d8);background:transparent;padding:10px 0;text-align:left;font-size:12px}.entity span{color:var(--h-muted,#8c8278)}.entity b{font-weight:700}.panel{height:100%;overflow:auto}.segmented{display:inline-flex;background:var(--h-surface-2,#f4eee8);padding:4px;border-radius:12px;gap:4px}.segmented button{padding:10px 15px;border:0;border-radius:9px;background:transparent;font-weight:700}.segmented .selected{background:var(--h-surface,#fff);box-shadow:0 2px 6px #0001}.schedule-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:20px 0}.schedule-head b{font-size:16px}.primary{background:var(--h-accent,#d4774f);color:var(--h-on-accent,#fff);border:0;border-radius:12px;padding:11px 16px;font-weight:800;white-space:nowrap}.days{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:10px}.day{background:var(--h-surface-2,#f4eee8);border-radius:14px;padding:12px}.day>div:first-child{display:flex;justify-content:space-between;align-items:center;text-transform:capitalize;margin-bottom:8px}.day button{width:30px;height:30px}.blocks small,.note{color:var(--h-muted,#8c8278);font-size:11px}.block{display:flex;align-items:center;gap:4px;margin:4px 0}.block input{width:calc((100% - 48px)/2);min-width:0;border:1px solid var(--h-border,#e9e1d8);border-radius:8px;padding:5px;background:var(--h-surface,#fff);color:inherit;font-size:12px}.block span{font-size:10px}.block button{border:0;background:transparent;width:22px;font-size:18px}.note{margin-top:16px}.empty{min-height:180px;display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;color:var(--h-muted,#8c8278);gap:7px}.history-select{display:flex;gap:12px;flex-wrap:wrap}.history-select label{display:grid;gap:5px;font-size:11px;color:var(--h-muted,#8c8278);font-weight:700}.history-select select{background:var(--h-surface-2,#f4eee8);color:inherit;border:1px solid var(--h-border,#e9e1d8);border-radius:10px;padding:10px;min-width:180px}.history-card{margin-top:18px;background:var(--h-surface-2,#f4eee8);padding:25px;border-radius:18px}.history-card h3{margin:8px 0 25px}.timeline{height:44px;background:repeating-linear-gradient(45deg,transparent,transparent 4px,#8882 4px,#8882 8px);position:relative;border-radius:9px;overflow:hidden}.segment{position:absolute;height:100%}.hot{background:var(--h-accent,#d4774f)}.cold{background:var(--h-sky,#5f8fb4)}.idle{background:var(--h-sage,#6f9273)}.unknown{background:#aaa}.time-labels,.legend{display:flex;justify-content:space-between;gap:8px;color:var(--h-muted,#8c8278);font-size:11px;margin-top:8px}.legend{justify-content:flex-start;flex-wrap:wrap;gap:16px;margin-top:22px}.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.error{display:flex;justify-content:space-between;background:#a8323220;color:var(--error-color,#a83232);padding:10px 14px;border-radius:10px;font-size:13px}.error button{border:0;background:none;color:inherit;font-size:18px}
  .room-list{display:flex;flex-direction:column;flex:1}.room{flex:1;min-height:54px}.workspace main{display:flex;flex-direction:column}.device-grid{flex:1}.device{display:flex;flex-direction:column}.device .target{margin:auto 0}.device .boost{margin-top:12px}.details{flex:1;display:flex;flex-direction:column}.details .entity{flex:1}
  @container (max-width: 700px){.workspace{grid-template-columns:1fr;overflow:auto}.workspace aside{max-height:210px}.room-list{flex-direction:row;gap:6px;overflow:auto}.room{min-width:150px}.workspace main{overflow:visible}.summary{grid-template-columns:repeat(2,1fr)}.summary div:nth-child(2){border:0}.shell{gap:12px}.header-pills{max-width:40%}}
  .workspace{grid-template-columns:minmax(230px,.67fr) minmax(0,2fr);gap:clamp(16px,2vw,28px)}
  .room-list{gap:4px;padding-right:4px}.room{flex:0 0 auto;min-height:58px}.room-label small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.room-reading{display:grid;text-align:right;gap:2px}.room-reading small{font-size:10px;color:var(--h-muted,#8c8278)}
  .workspace main{display:block}.space-heading{margin-bottom:14px}.device-grid{flex:none}.device{min-height:190px;padding:16px 18px}.device .target{margin:12px 0}.target strong{font-size:30px}.device .boost{margin-top:auto}.stepper button{width:44px;height:44px}.boost{min-height:44px}.device .entity{padding:9px 0}.icon-btn{min-width:44px;min-height:44px}
  .space-insights{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:12px;margin-top:12px}.insight,.week-card,.history-tile{min-width:0;background:var(--h-surface-2,#f4eee8);border:1px solid var(--h-border,#e9e1d8);border-radius:18px;padding:16px}.insight-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}.insight-head h3,.edit-heading h3{margin-top:5px;font-size:16px;letter-spacing:-.02em}.caption{font-size:10px;font-weight:800;letter-spacing:.08em;color:var(--h-muted,#8c8278);white-space:nowrap}.insight-note{font-size:11px;margin:9px 0 12px}.graph{display:flex;gap:6px;height:100px;margin-top:12px}.graph-scale{display:flex;flex-direction:column;justify-content:space-between;color:var(--h-muted,#8c8278);font-size:10px;padding:4px 0}.graph svg{width:100%;height:100%;overflow:visible}.graph svg path{fill:none;stroke-width:2.5;vector-effect:non-scaling-stroke;stroke-linejoin:round}.graph svg .graph-grid{stroke:var(--h-border,#ddd);stroke-width:1}.graph svg .room-line{stroke:var(--h-sage,#6f9273)}.graph svg .heat-line{stroke:var(--h-accent,#d4774f);stroke-dasharray:5 3}.graph svg .ac-line{stroke:var(--h-sky,#5f8fb4);stroke-dasharray:5 3}.graph-footer{display:flex;justify-content:space-between;align-items:center;gap:6px;color:var(--h-muted,#8c8278);font-size:10px;margin:5px 0 10px}.graph-footer b{padding:0 3px}.graph-key{display:flex;flex-wrap:wrap;gap:10px;color:var(--h-muted,#8c8278);font-size:10px;font-weight:700}.graph-key span,.history-legend span{white-space:nowrap}.graph-key i,.history-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.graph-key .room-line{background:var(--h-sage,#6f9273)}.graph-key .heat-line{background:var(--h-accent,#d4774f)}.graph-key .ac-line{background:var(--h-sky,#5f8fb4)}.chart-empty{min-height:80px;display:grid;place-items:center;text-align:center;color:var(--h-muted,#8c8278);font-size:12px}
  .activity-stack{display:grid;gap:6px;margin-top:8px}.activity-row,.outlook-row{display:grid;grid-template-columns:56px 1fr;align-items:center;gap:8px;color:var(--h-muted,#8c8278);font-size:11px;font-weight:700}.activity-track,.outlook-track{height:12px;position:relative;overflow:hidden;border-radius:99px;background:repeating-linear-gradient(45deg,transparent,transparent 4px,#8883 4px,#8883 8px)}.activity-track .segment{height:100%}.outlook-row{margin-top:13px}.outlook-track{height:14px;background:var(--h-border,#e2dbd3)}.outlook-track span{position:absolute;height:100%;border-radius:99px}.outlook-message{font-size:11px;color:var(--h-muted,#8c8278)}.details{display:block;flex:none;margin-top:12px}
  .week-card{margin-bottom:20px}.week-head{display:flex;justify-content:space-between;margin:20px 0 6px 73px;font-size:10px;color:var(--h-muted,#8c8278)}.week-grid{display:grid;gap:5px}.week-day{display:grid;grid-template-columns:40px 1fr;gap:7px;align-items:center}.week-day+.week-day{border-top:1px solid var(--h-muted,#8c8278);padding-top:5px}.week-day-name{text-transform:capitalize;font-size:12px;font-weight:800}.week-lines{display:grid;gap:3px}.week-line{display:grid;grid-template-columns:26px 1fr;gap:0;align-items:center;font-size:10px;color:var(--h-muted,#8c8278)}.week-track{height:15px;position:relative;overflow:hidden;border-radius:5px;background:linear-gradient(to right,transparent 24.9%,var(--h-border,#ddd) 25%,transparent 25.2%,transparent 49.9%,var(--h-border,#ddd) 50%,transparent 50.2%,transparent 74.9%,var(--h-border,#ddd) 75%,transparent 75.2%),var(--h-surface,#fff)}.week-unavailable{font-size:9px;padding-left:4px}.week-block{position:absolute;top:2px;bottom:2px;border-radius:4px;min-width:2px}.week-fallback{background:repeating-linear-gradient(45deg,var(--h-muted,#8c8278) 0 2px,transparent 2px 6px);opacity:.45}.week-line--disabled{opacity:.4;filter:grayscale(1)}.week-must{background:repeating-linear-gradient(45deg,#2e9e55 0 3px,#8fd9a6 3px 6px)}.week-must-not{background:repeating-linear-gradient(45deg,#d64545 0 3px,#f2a3a3 3px 6px)}.agile-key{flex-wrap:wrap;margin-top:8px}.agile-key i{display:inline-block;width:18px;height:9px;border-radius:3px}.agile-time{flex:1 1 90px}.agile-time button{min-height:48px;font-size:18px;font-weight:800;border:1px solid var(--h-border,#e9e1d8);border-radius:10px;background:var(--h-surface,#fff);color:inherit}.agile-picker{display:grid;gap:8px;margin-top:10px}.agile-picker>div{display:grid;grid-template-columns:repeat(auto-fill,minmax(64px,1fr));gap:6px}.agile-picker>div button{min-height:48px;font-size:16px;border:1px solid var(--h-border,#e9e1d8);border-radius:10px;background:var(--h-surface,#fff);color:inherit;touch-action:manipulation}.agile-picker>div button[aria-pressed="true"]{background:var(--h-accent,#d4774f);border-color:var(--h-accent,#d4774f);color:#fff;font-weight:800}.agile-picker>div button:disabled{opacity:.35}.agile-picker>.setup-secondary{min-height:48px}.agile-overnight{margin:8px 0 0;font-size:11px}.agile-compare{display:flex;align-items:center;gap:10px;min-height:48px;font-size:12px}.agile-compare input{width:24px;height:24px;flex:none}.agile-price{display:flex;gap:6px}.agile-price input{flex:1;min-width:60px;width:60px}.agile-price button{min-width:48px;min-height:48px}.agile-note{margin:0 0 10px}.agile-window{margin:14px 0 0;border:1px solid var(--h-border,#e9e1d8);border-radius:12px;padding:10px 12px;min-width:0}.agile-window legend{font-size:12px;font-weight:750}.agile-days{display:flex;flex-wrap:wrap;gap:4px 12px;text-transform:capitalize;font-size:12px}.agile-days label{display:flex;align-items:center;gap:4px;min-height:32px}.agile-times{display:flex;align-items:flex-end;flex-wrap:wrap;gap:8px;margin-top:8px}.agile-times .setup-field{flex:1 1 90px}.subtle-button{margin-top:10px;min-height:44px;border:0;background:transparent;color:var(--h-accent,#d4774f);font-weight:700}.edit-heading{display:flex;justify-content:space-between;align-items:center;gap:12px}.segmented button{min-height:44px}.day button{width:44px;height:44px}.block input{min-height:44px}.block button{min-height:44px;min-width:32px}.block input{width:calc((100% - 58px)/2)}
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
  .home-area-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));gap:8px}.home-area{aspect-ratio:1;min-width:0;display:flex;flex-direction:column;align-items:stretch;gap:14px;padding:12px;border:1px solid var(--h-border,#e9e1d8);border-radius:14px;background:var(--h-surface-2,#f4eee8);text-align:left}.home-area-heading{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:start;gap:8px}.home-area-name{min-width:0;display:grid;gap:3px}.home-area b{overflow-wrap:anywhere}.home-area small{font-size:10px;color:var(--h-muted,#8c8278)}.home-area strong{font-size:22px;line-height:1;white-space:nowrap}.home-area-equipment{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;gap:12px}.home-equipment{flex:0 1 64px;min-width:0;aspect-ratio:1;display:grid;place-items:center;border-radius:14px}.home-equipment svg{width:80%;height:auto}
  .workspace main{display:flex;flex-direction:column}.device-grid{flex:0 0 auto}.space-insights{display:flex;flex-direction:column;flex:1 0 auto}.comfort-insight{display:flex;flex:1 0 260px;flex-direction:column;justify-content:flex-start}.comfort-insight .graph{height:auto;min-height:140px;flex:1}.outlook-insight{display:block;flex:none}.graph-scale{flex:0 0 26px}.graph-times{display:flex;justify-content:space-between;gap:2px;margin:5px 0 0 32px;color:var(--h-muted,#8c8278);font-size:10px;font-variant-numeric:tabular-nums}.graph-footer{margin:9px 0 10px}.graph svg .graph-grid{opacity:.7}.graph svg .room-line{stroke-width:3;stroke-linecap:round}.history-tile .graph{height:125px}
  @media (orientation:portrait){@container (min-width:761px){.home-page{display:flex;flex-direction:column}.home-scene{grid-template-columns:repeat(2,minmax(0,1fr));flex:1 0 auto}.house-stage{grid-column:1 / -1;grid-row:1}.house-stage svg{max-height:650px}.home-stats{grid-row:2;grid-template-columns:repeat(2,minmax(0,1fr))}.home-areas{display:flex;flex:1 0 auto;flex-direction:column}.home-area-grid{flex:1;grid-auto-rows:minmax(62px,1fr)}}}
  @container (max-width:760px){.home-intro{align-items:flex-start;flex-direction:column}.home-scene{grid-template-columns:1fr;gap:10px}.house-stage{order:-1;min-height:200px}.house-stage svg{max-height:270px}.home-stats{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.home-stat{min-height:105px;padding:12px}.home-stat strong{font-size:16px}.home-area-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,155px),1fr))}}
  .flow-underlay,.flow-line{fill:none;stroke-linecap:round;stroke-linejoin:round}.flow-underlay{stroke:#fffaf0;stroke-width:9;opacity:.8}.flow-line{stroke:var(--flow-color);stroke-width:4;stroke-dasharray:10 8}.flow-line.active{animation:cc-flow 1.8s linear infinite,cc-pulse 2.4s ease-in-out infinite}.flow-label{font-size:10px;letter-spacing:1px;font-weight:800;fill:#8c8278}.house-stage .flow-label{font-family:inherit}
  .flow-count>rect{fill:var(--h-surface,#fffcf7);stroke:var(--h-border,#e9e1d8);stroke-width:1.5}.flow-count-icon{color:var(--h-text,#2f2a25)}.flow-count text{font-family:inherit}.flow-count-name{font-size:9px;letter-spacing:.7px;font-weight:800;fill:var(--h-muted,#8c8278)}.flow-count-value{font-size:13px;font-weight:800;fill:var(--h-accent,#b65d36)}
  .flow-guide{text-align:center;font-size:11px;margin:-12px 0 16px}
  @keyframes cc-flow{to{stroke-dashoffset:-36}}@keyframes cc-pulse{50%{opacity:.55}}@media (prefers-reduced-motion:reduce){.flow-line.active{animation:none}}
  .graph-scale{position:relative;display:block;flex:0 0 40px;padding:0;text-align:right;font-variant-numeric:tabular-nums}.graph-scale span{position:absolute;right:0;transform:translateY(-50%)}.graph-times{margin-left:46px}.graph-key .room-line{background:linear-gradient(90deg,#d19d6b,#b84631)}.chart-comparison{font-size:10px;line-height:1.35;color:var(--h-muted,#8c8278);margin-bottom:3px}
  .graph svg .heat-line{stroke:#b65d36;stroke-width:2.5;stroke-dasharray:6 4}.graph svg .ac-line{stroke:#4e87ab;stroke-width:2;stroke-dasharray:2 4;stroke-dashoffset:3}
  .history-grid{min-height:100%;grid-auto-rows:minmax(340px,1fr);align-content:stretch}.history-tile{display:flex;flex-direction:column}.history-tile .graph{height:auto;flex:1;min-height:125px}.history-tile .activity-stack{flex:none;min-height:38px;align-content:start}
  .home-area.has-picture{position:relative;overflow:hidden}.home-area .area-picture{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:.24;pointer-events:none}.home-area.has-picture>*:not(.area-picture){position:relative;z-index:1}.area-image-error{color:var(--error-color,#a83232)!important}
  .room.home-area{aspect-ratio:auto;gap:8px}.room.home-area.selected{border-color:var(--h-accent,#d4774f)}.room .home-area-equipment{flex:none}.room .home-equipment{flex-basis:44px}.room .room-summary{font-size:11px;line-height:1.4;overflow-wrap:anywhere}
  .comfort-metrics{display:flex;flex-wrap:wrap;gap:6px;margin-top:12px}.comfort-metric{padding:5px 8px;border-radius:8px;font-size:11px;font-weight:750;line-height:1.2}.comfort-metric.low{background:#5f8fb426;color:var(--h-sky,#5f8fb4)}.comfort-metric.high,.comfort-metric.current-heat-target{background:#d4774f26;color:var(--h-accent,#b65d36)}.comfort-metric.current-ac-target{background:#5f8fb426;color:var(--h-sky,#5f8fb4)}.graph svg .comfort-range{fill:var(--h-sage,#6f9273);opacity:.09}.graph svg .comfort-bound{stroke:var(--h-sage,#6f9273);stroke-width:1;stroke-dasharray:2 5;opacity:.4}.graph svg .current-target-guide{stroke-width:1.5;stroke-dasharray:1 5;stroke-linecap:round}.graph svg .current-heat-target{stroke:#b65d36}.graph svg .current-ac-target{stroke:#4e87ab}.current-target-note{font-size:10px;line-height:1.35;color:var(--h-muted,#8c8278);margin-top:3px}
  .week-head{margin-left:89px;margin-right:226px}.week-grid{position:relative}.week-day-name[aria-current="date"]{color:var(--h-accent,#b65d36)}.week-now-area{position:absolute;inset:0 226px 0 89px;pointer-events:none;z-index:1}.week-now-marker{position:absolute;top:0;bottom:0;border-left:2px dashed var(--h-text,#2f2a25);opacity:.8;filter:drop-shadow(0 0 1px var(--h-surface,#fff))}.graph-key .week-now-key{width:12px;height:0;border-top:2px dashed var(--h-text,#2f2a25);border-radius:0;vertical-align:middle}
  @container (max-width:700px){.week-head{margin-left:69px;margin-right:0}.week-now-area{left:69px;right:0}}
  nav{gap:clamp(4px,1vw,14px)}nav button{min-height:48px;padding:10px clamp(5px,1vw,16px);border-radius:12px 12px 0 0;font-size:clamp(14px,1vw,17px);font-weight:750;color:var(--h-text,#2f2a25)}nav button.active{background:var(--h-accent-soft,#f9e9df);color:var(--h-accent,#b65d36)}
  .home-scene{grid-template-rows:repeat(2,minmax(152px,1fr));align-items:stretch}.home-stats{display:contents}.home-stat{height:152px;align-self:center;align-items:center}.house-stage{grid-column:2;grid-row:1 / 3}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:1}.home-stats:first-child .home-stat:last-child{grid-column:1;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:3;grid-row:1}.home-stats:last-child .home-stat:last-child{grid-column:3;grid-row:2}
  @media (orientation:portrait){@container (min-width:761px){.home-scene{grid-template-columns:repeat(4,minmax(0,1fr));grid-template-rows:minmax(0,1fr) 152px}.house-stage{grid-column:1 / -1;grid-row:1}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:2}.home-stats:first-child .home-stat:last-child{grid-column:2;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:3;grid-row:2}.home-stats:last-child .home-stat:last-child{grid-column:4;grid-row:2}}}
  @container (max-width:760px){.home-scene{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:auto repeat(2,152px)}.house-stage{grid-column:1 / -1;grid-row:1}.home-stats:first-child .home-stat:first-child{grid-column:1;grid-row:2}.home-stats:first-child .home-stat:last-child{grid-column:2;grid-row:2}.home-stats:last-child .home-stat:first-child{grid-column:1;grid-row:3}.home-stats:last-child .home-stat:last-child{grid-column:2;grid-row:3}}
  @container (min-width:761px) and (max-width:1000px){.home-stat{padding:12px;gap:8px}.home-stat .stat-icon{width:32px;height:32px}}
  @media (orientation:landscape){@container (min-width:761px) and (max-width:1000px){.home-scene{grid-template-rows:repeat(2,minmax(188px,1fr))}.home-stat{height:188px}}}
  @container (max-width:500px){.home-scene{grid-template-rows:auto repeat(2,176px)}.home-stat{height:176px}}
  ha-card{position:relative}.setup-open{background:var(--h-surface-2,#f4eee8)}.setup-overlay{position:absolute;inset:0;z-index:10;display:flex;flex-direction:column;gap:12px;padding:clamp(18px,2.4vw,36px);background:var(--h-surface,var(--ha-card-background,#fffcf7));overflow:hidden}.setup-heading,.setup-section-head,.setup-footer{display:flex;justify-content:space-between;align-items:center;gap:16px}.setup-heading h2{margin-top:5px}.setup-close{width:48px;height:48px;border:1px solid var(--h-border,#e9e1d8);border-radius:14px;background:var(--h-surface-2,#f4eee8);font-size:26px}.setup-warning,.setup-alert,.setup-message{border-radius:12px;padding:12px 15px;font-size:13px;line-height:1.4}.setup-warning{background:#d4774f20;color:var(--h-text,#2f2a25)}.setup-alert{background:#a8323220;color:var(--error-color,#a83232)}.setup-message{background:#6f927320;color:var(--h-text,#2f2a25)}.setup-tabs{display:flex;gap:6px;overflow:auto;flex:none}.setup-tabs button,.setup-area-list button,.setup-secondary,.setup-remove{min-height:44px;border:1px solid var(--h-border,#e9e1d8);border-radius:12px;padding:10px 14px;background:var(--h-surface,#fff);font-weight:750;white-space:nowrap}.setup-tabs .selected,.setup-area-list .selected{background:var(--h-accent-soft,#f9e9df);color:var(--h-accent,#b65d36);border-color:transparent}.setup-body{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:12px}.setup-card{background:var(--h-surface-2,#f4eee8);border-radius:18px;padding:18px;min-width:0}.setup-card h3,.setup-section-head h3{font-size:17px}.setup-section-head p{margin-top:5px}.setup-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:16px}.setup-field{display:flex;flex-direction:column;gap:6px;min-width:0;font-size:12px;font-weight:750}.setup-field input,.setup-field select{width:100%;min-width:0;min-height:46px;border:1px solid var(--h-border,#e9e1d8);border-radius:11px;padding:10px;background:var(--h-surface,#fff);color:inherit}.setup-areas{display:grid;grid-template-columns:minmax(150px,.45fr) minmax(0,1.55fr);gap:12px;min-height:0}.setup-area-list{display:flex;flex-direction:column;gap:6px;min-width:0}.setup-area-list button{text-align:left;overflow:hidden;text-overflow:ellipsis}.setup-remove{color:var(--error-color,#a83232)}.setup-preview{margin-top:16px;font-size:13px;line-height:1.6;overflow-wrap:anywhere}.setup-preview h3{margin:14px 0 6px}.setup-preview>div{border-bottom:1px solid var(--h-border,#e9e1d8);padding:7px 0}.setup-footer{flex:none;padding-top:8px;color:var(--h-muted,#8c8278);font-size:12px;font-weight:700}.setup-footer .primary{min-height:46px}.setup-notify{margin-top:8px;font-size:13px}.setup-notify[hidden]{display:none}.setup-notify>p{margin:8px 0}.setup-notify-item,.setup-notify-add{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:10px}.setup-notify-item span{min-width:0;overflow-wrap:anywhere}.setup-notify-item small{display:block}.setup-notify-add select{flex:1;min-width:0;min-height:46px;border:1px solid var(--h-border,#e9e1d8);border-radius:11px;padding:10px;background:var(--h-surface,#fff);color:inherit}
  .setup-notify-category{display:flex;align-items:center;gap:8px;min-height:44px}
  .setup-picker{min-width:0;border:1px solid var(--h-border,#e9e1d8);border-radius:11px;background:var(--h-surface,#fff)}.setup-picker summary{min-height:46px;padding:13px 28px 10px 10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer;position:relative;list-style:none}.setup-picker summary::-webkit-details-marker{display:none}.setup-picker summary:after{content:"▾";position:absolute;right:10px}.setup-picker-body{display:flex;flex-direction:column;gap:6px;padding:0 8px 8px}.setup-picker-body select{height:184px;padding:3px}.setup-picker-body option{padding:7px}.setup-picker-hint{color:var(--h-muted,#8c8278);font-weight:500}.preview-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-top:14px;font-size:12px}.preview-inputs{display:flex;flex-wrap:wrap;gap:8px 18px}.preview-inputs span{overflow-wrap:anywhere}.setup-preview>.preview-device{margin-top:12px;padding:12px 14px;border:0;border-radius:12px}.setup-preview>.preview-inputs{margin-top:4px}.action-history{max-height:520px;overflow-y:auto;border:1px solid var(--h-border,#e9e1d8);border-radius:12px;padding:4px 12px}.action-history-row{display:flex;flex-wrap:wrap;gap:4px 14px;padding:8px 0;border-bottom:1px solid var(--h-border,#e9e1d8);overflow-wrap:anywhere}.action-history-row:last-child{border-bottom:0}.action-history-row time{color:var(--h-muted,#8c8278)}
  .setup-card .setup-pauses-heading{margin:0}.setup-pauses-toggle{display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;min-height:44px;padding:0;border:0;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
  .setup-preview>.preview-device{background:#eeeae5;color:#2f2a25}.setup-preview>.preview-device--off{background:#444b50;color:#fff}.setup-preview>.preview-device--idle{background:#93989b}.setup-preview>.preview-device--heat{background:#e9a29b}.setup-preview>.preview-device--cool{background:#dcecf7}
  .action-history-head{flex-wrap:wrap}.action-history-controls{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:8px}.action-history-controls select{max-width:100%;min-height:44px;border:1px solid var(--h-border,#e9e1d8);border-radius:12px;padding:10px;background:var(--h-surface,#fff);color:inherit;font-weight:750}
  .control-review{display:grid;gap:12px;margin-top:18px;padding:16px;border:1px solid var(--h-border,#e9e1d8);border-radius:14px;background:var(--h-surface,#fff);overflow-wrap:anywhere}.control-review .setup-section-head{flex-wrap:wrap}.control-review-item{display:grid;gap:6px;padding:12px;border-radius:12px;background:var(--h-surface-2,#f4eee8)}.control-review-item small{color:var(--h-muted,#8c8278)}.control-review-actions{display:flex;flex-wrap:wrap;gap:8px}.control-review-actions button{min-height:44px}.control-review>.primary{justify-self:start;min-height:44px}.control-review .setup-warning p{margin:8px 0}
  .home-equipment{position:relative;background:#eeeae580;color:#2f2a25}.home-equipment--off{background:#444b5059;color:#2f2a25}.home-equipment--idle{background:#93989b70}.home-equipment--heat{background:#e9a29b70}.home-equipment--cool{background:#a7d2ef70}
  .home-control-led{position:absolute;top:5px;left:5px;width:8px;height:8px;border:1px solid #ffffff99;border-radius:50%;background:var(--led-color);box-shadow:0 0 4px var(--led-color),inset 0 1px 2px #ffffff66}.home-control-led--scheduled{--led-color:#38a169}.home-control-led--manual{--led-color:#f0a535}.home-control-led--unknown{--led-color:#93989b}
  .setup-preview>.preview-outlook{margin:14px 0;padding:14px;border:0;border-radius:12px;background:var(--h-surface,#fff)}.preview-outlook h3{margin:0 0 8px}.preview-outlook>div+div{margin-top:8px}.preview-outlook p{margin:8px 0 0}
  .days{grid-template-columns:1fr}.day{padding:16px}.day>div:first-child{margin-bottom:10px}.day button{width:44px;height:44px;min-width:44px}.blocks{display:grid;gap:12px}.block{display:block;margin:0;padding:12px;border:1px solid var(--h-border,#e9e1d8);border-radius:12px}.schedule-block-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:4px}.block .schedule-block-head button{width:44px;height:44px;border:1px solid var(--h-border,#e9e1d8);background:var(--h-surface,#fff)}.schedule-time{display:grid;grid-template-columns:46px 44px minmax(0,1fr) 44px 68px;align-items:center;gap:10px}.schedule-time+ .schedule-time{margin-top:6px}.schedule-time label{font-size:13px;font-weight:700}.block .schedule-time input[type=range]{width:100%;height:44px;margin:0;padding:0;border:0;background:transparent;accent-color:var(--h-accent,#d4774f);touch-action:pan-y}.schedule-time input[type=range]::-webkit-slider-thumb{width:28px;height:28px}.block .schedule-time-text{width:68px;height:44px;text-align:center;font-size:14px}.block .schedule-time button{width:44px;height:44px;border:1px solid var(--h-border,#e9e1d8);background:var(--h-surface,#fff);font-size:20px}@container (max-width:500px){.schedule-time{grid-template-columns:40px 44px minmax(0,1fr) 44px;gap:6px}.block .schedule-time-text{grid-column:3;grid-row:auto;width:100%}}
  .day>div.schedule-day-head{margin:0}.day .schedule-day-toggle{width:100%;height:auto;min-height:54px;display:flex;justify-content:space-between;align-items:center;gap:12px;padding:4px 8px;border:0;background:transparent;text-align:left;font-size:16px}.schedule-day-toggle>span:first-child{min-width:0;display:grid;gap:5px}.schedule-day-toggle small{font-size:12px;color:var(--h-muted,#8c8278);overflow-wrap:anywhere;text-transform:none}.schedule-day-actions{display:flex;justify-content:flex-end;margin:8px 0}  .schedule-head>div{min-width:0;overflow-wrap:anywhere}.schedule-actions{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:8px}.schedule-actions button{min-height:44px;white-space:nowrap}.schedule-secondary{border:1px solid var(--h-border,#e9e1d8);border-radius:12px;padding:10px 16px;background:var(--h-surface,#fff);font-weight:750}.schedule-confirm-overlay{position:absolute;inset:0;z-index:20;display:grid;place-items:center;padding:20px;background:#0008}.schedule-confirm{width:min(100%,420px);border:1px solid var(--h-border,#e9e1d8);border-radius:18px;padding:22px;background:var(--h-surface,var(--ha-card-background,#fffcf7));box-shadow:0 10px 40px #0004}.schedule-confirm p{margin:10px 0 20px}.block .schedule-time input[type=range]{appearance:none;-webkit-appearance:none}.schedule-time input[type=range]::-webkit-slider-runnable-track{height:8px;border-radius:8px;background:var(--h-border,#c9c1b8)}.schedule-time input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;margin-top:-10px;border:2px solid var(--h-surface,#fff);border-radius:50%;background:var(--h-accent,#d4774f);box-shadow:0 1px 5px #0005}.schedule-time input[type=range]::-moz-range-track{height:8px;border-radius:8px;background:var(--h-border,#c9c1b8)}.schedule-time input[type=range]::-moz-range-thumb{width:26px;height:26px;border:2px solid var(--h-surface,#fff);border-radius:50%;background:var(--h-accent,#d4774f);box-shadow:0 1px 5px #0005}
  .setup-card>section{margin-top:20px;padding-top:18px;border-top:1px solid var(--h-border,#e9e1d8)}.setup-card>section>p{margin-top:14px;font-size:12px;line-height:1.5;color:var(--h-muted,#8c8278)}
  .setup-pause{display:flex;justify-content:space-between;align-items:center;gap:12px;border-top:1px solid var(--h-border,#e9e1d8);padding:10px 0}.setup-pause>div{display:grid;gap:4px;min-width:0;font-size:13px;overflow-wrap:anywhere}.setup-pause small{color:var(--h-muted,#8c8278)}
  @container (max-width:700px){.setup-areas{grid-template-columns:1fr}.setup-area-list{flex-direction:row;overflow:auto}.setup-grid{grid-template-columns:1fr}.setup-section-head{align-items:flex-start;flex-wrap:wrap}}
  .setup-automation{display:flex;align-items:flex-start;gap:12px;min-height:54px;padding:12px;border:1px solid var(--h-border,#e9e1d8);border-radius:12px;background:var(--h-surface,#fff);cursor:pointer}.setup-automation input{flex:none;width:20px;height:20px;margin:2px 0;accent-color:var(--h-accent,#b65d36)}.setup-automation span{display:flex;flex-direction:column;gap:4px;min-width:0;overflow-wrap:anywhere}.setup-automation strong{font-size:13px}.setup-automation small{color:var(--h-muted,#8c8278);font-size:12px}
  .setup-automation .automation-status{font-weight:800}.setup-automation .automation-status span{display:inline}.setup-automation .automation-status--on{color:var(--success-color,#357345)}.setup-automation .automation-status--off{color:var(--h-muted,#71665c)}.setup-automation .automation-status--unknown{color:var(--error-color,#a83232)}
  .house-stage{isolation:isolate;overflow:hidden;background:#d9e2e2;transition:background 1.2s ease}
  .house-stage::before,.house-stage::after{content:"";position:absolute;inset:0;pointer-events:none}
  .house-stage::before{z-index:0;background:linear-gradient(180deg,#8296a3 0%,#c6c8c0 65%,#d4c4ae 100%);transition:background 1.2s ease}
  .house-stage::after{z-index:2;opacity:0;pointer-events:none}
  .house-stage svg{position:relative;z-index:1;filter:drop-shadow(0 10px 12px #2432381a)}
  .house-condition{position:absolute;z-index:3;top:10px;left:50%;transform:translateX(-50%);padding:6px 11px;border:1px solid #ffffff55;border-radius:99px;background:#25323a45;color:#fff;font-size:9px;font-weight:800;letter-spacing:.1em;text-transform:uppercase;white-space:nowrap;backdrop-filter:blur(8px)}
  .house-stage .sky-sun-halo{fill:#fff0bd;opacity:.22}.house-stage .sky-sun{fill:#f4d28d;opacity:.48}.house-stage .sky-moon{fill:#f0e5bd;opacity:0;transition:opacity 1s ease}
  .house-stage .sky-stars{opacity:0;transition:opacity 1s ease}.house-stage .sky-cloud{fill:#edf0eb;opacity:0;transition:opacity 1s ease}
  .house-stage[data-time-of-day="dawn"]::before{background:linear-gradient(180deg,#67788d 0%,#ce9e8d 55%,#e0c3a5 100%)}
  .house-stage[data-time-of-day="morning"]::before{background:linear-gradient(180deg,#8fb3c1 0%,#d8e1d9 68%,#d5c6ae 100%)}
  .house-stage[data-time-of-day="lunchtime"]::before{background:linear-gradient(180deg,#78a9c1 0%,#d8e7e6 70%,#d1c5ae 100%)}
  .house-stage[data-time-of-day="afternoon"]::before{background:linear-gradient(180deg,#8ba8b5 0%,#d6ded8 68%,#d5c4aa 100%)}
  .house-stage[data-time-of-day="evening"]::before{background:linear-gradient(180deg,#717d8c 0%,#d4a080 65%,#d8b99a 100%)}
  .house-stage[data-time-of-day="dusk"]::before{background:linear-gradient(180deg,#34485f 0%,#756c7b 58%,#c18a78 100%)}
  .house-stage[data-time-of-day="night"]::before{background:linear-gradient(180deg,#111b31 0%,#25344c 68%,#48515a 100%)}
  .house-stage[data-time-of-day="night"] .sky-stars,.house-stage[data-time-of-day="night"] .sky-moon{opacity:0}
  .house-stage[data-time-of-day="night"] .sky-sun,.house-stage[data-time-of-day="night"] .sky-sun-halo{opacity:0}
  .house-stage[data-time-of-day="dusk"] .sky-sun,.house-stage[data-time-of-day="evening"] .sky-sun{fill:#f2b780}
  .house-stage[data-time-of-day="dusk"] .house-window,.house-stage[data-time-of-day="evening"] .house-window,.house-stage[data-time-of-day="night"] .house-window{fill:#d6b77d}
  .house-stage[data-time-of-day="dusk"] .landscaping,.house-stage[data-time-of-day="night"] .landscaping{filter:brightness(.72) saturate(.8)}
  .house-stage[data-time-of-day="night"]::before{background-image:linear-gradient(180deg,#111b31 0%,#25344c 68%,#48515a 100%)}
  .house-stage[data-time-of-day="night"] .house-ground{fill:#46534b}
  .house-stage[data-time-of-day="night"] .house-lawn{fill:#596759}
  .house-stage[data-time-of-day="night"] .house-roof-back{fill:#55514c}
  .house-stage[data-time-of-day="night"] .house-roof-front{fill:#45423f}
  .house-stage[data-time-of-day="night"] .house-facade{fill:#b8afa3}
  .house-stage[data-time-of-day="night"] .house-side{fill:#918a80}
  .house-stage[data-time-of-day="night"] .house-window{fill:#e2bb77}
  .house-stage[data-time-of-day="night"] .flow-label{fill:#e2ddd0}
  .house-stage[data-weather="sunny"] .sky-sun-halo{opacity:.58}
  .house-stage[data-weather="sunny"] .sky-sun{opacity:1}
  .house-stage[data-weather="partly-cloudy"] .sky-cloud{opacity:.56}
  .house-stage[data-weather="cloudy"] .sky-cloud,.house-stage[data-weather="rain"] .sky-cloud,.house-stage[data-weather="heavy-rain"] .sky-cloud,.house-stage[data-weather="storm"] .sky-cloud,.house-stage[data-weather="sleet"] .sky-cloud{opacity:.82}
  .house-stage[data-weather="cloudy"] .sky-sun,.house-stage[data-weather="cloudy"] .sky-sun-halo,.house-stage[data-weather="fog"] .sky-sun,.house-stage[data-weather="fog"] .sky-sun-halo{opacity:.12}
  .house-stage[data-weather="cloudy"] .sky-stars,.house-stage[data-weather="fog"] .sky-stars,.house-stage[data-weather="rain"] .sky-stars,.house-stage[data-weather="heavy-rain"] .sky-stars,.house-stage[data-weather="storm"] .sky-stars,.house-stage[data-weather="sleet"] .sky-stars,.house-stage[data-weather="snow"] .sky-stars,.house-stage[data-weather="hail"] .sky-stars,.house-stage[data-weather="lightning"] .sky-stars{opacity:0}
  .house-stage[data-weather="cloudy"] .sky-moon,.house-stage[data-weather="rain"] .sky-moon,.house-stage[data-weather="heavy-rain"] .sky-moon,.house-stage[data-weather="storm"] .sky-moon,.house-stage[data-weather="sleet"] .sky-moon,.house-stage[data-weather="snow"] .sky-moon,.house-stage[data-weather="hail"] .sky-moon,.house-stage[data-weather="fog"] .sky-moon{opacity:.12}
  .house-rain{position:absolute;inset:0;z-index:2;overflow:hidden;pointer-events:none;opacity:0}
  .house-rain i{position:absolute;top:-12px;left:var(--rain-x);width:var(--rain-width);height:var(--rain-height);border-radius:60% 40% 50% 50% / 65% 65% 35% 35%;background:linear-gradient(145deg,#fff 0%,#dcebf0 42%,#9fbac8 100%);box-shadow:0 0 2px #dcebf088;opacity:0;clip-path:polygon(50% 0,82% 39%,100% 67%,88% 88%,69% 100%,31% 100%,12% 88%,0 67%,18% 39%);animation:none}
  .house-stage[data-weather="rain"] .house-rain i,.house-stage[data-weather="heavy-rain"] .house-rain i,.house-stage[data-weather="storm"] .house-rain i,.house-stage[data-weather="sleet"] .house-rain i,.house-stage[data-weather="hail"] .house-rain i{animation:cc-rain-fall var(--rain-duration) linear var(--rain-delay) infinite}
  .house-stage[data-weather="rain"] .house-rain,.house-stage[data-weather="heavy-rain"] .house-rain,.house-stage[data-weather="storm"] .house-rain,.house-stage[data-weather="sleet"] .house-rain,.house-stage[data-weather="hail"] .house-rain{opacity:1}
  .house-stage[data-weather="heavy-rain"] .house-rain i,.house-stage[data-weather="storm"] .house-rain i{animation-duration:calc(var(--rain-duration) * .7);filter:brightness(1.12)}
  .house-stage[data-weather="hail"] .house-rain i{border-radius:50%;background:radial-gradient(circle at 35% 30%,#fff,#d5e6ee 65%,#a6bdc9);box-shadow:0 0 3px #dcebf0cc;clip-path:none}
  .house-stage[data-weather="snow"]::after,.house-stage[data-weather="sleet"]::after{opacity:.64;background-image:radial-gradient(circle,#fff 0 1.5px,transparent 2.4px),radial-gradient(circle,#fff 0 1px,transparent 2px);background-size:38px 44px,57px 63px;background-position:4px 2px,19px 26px;animation:cc-snow 8s linear infinite}
  .house-stage[data-weather="fog"]::after{opacity:.74;background:linear-gradient(180deg,transparent 20%,#e5e9e7b5 48%,#e5e9e778 58%,transparent 80%);filter:blur(10px);animation:cc-fog 12s ease-in-out infinite alternate}
  .house-stage[data-weather="windy"]::after{opacity:.36;background:repeating-linear-gradient(0deg,transparent 0 26px,#f2f3e699 27px 28px,transparent 29px 52px);animation:cc-wind 5s ease-in-out infinite alternate}
  .house-stage[data-weather="lightning"]::after{opacity:.22;animation:cc-lightning 8s steps(1,end) infinite}
  .house-stage[data-weather="storm"]::after{animation:cc-lightning 8s steps(1,end) infinite}
  .house-stage[data-weather="cloudy"]::before,.house-stage[data-weather="rain"]::before,.house-stage[data-weather="heavy-rain"]::before,.house-stage[data-weather="sleet"]::before,.house-stage[data-weather="storm"]::before,.house-stage[data-weather="lightning"]::before{background-image:linear-gradient(180deg,#697b8c 0%,#98a5aa 68%,#b5aea2 100%)}
  .house-stage[data-weather="fog"]::before{background-image:linear-gradient(180deg,#aebbb8 0%,#d0d3ca 72%,#c4bcae 100%)}
  .house-stage[data-time-of-day="night"]::before{background-image:linear-gradient(180deg,#111b31 0%,#25344c 68%,#48515a 100%)}
  .house-stage[data-weather="clear-night"] .sky-stars{opacity:1}
  .house-stage[data-weather="clear-night"] .sky-moon{opacity:1}
  .house-stage[data-time-of-day="night"][data-weather="partly-cloudy"] .sky-stars{opacity:.35}
  .house-stage[data-time-of-day="night"][data-weather="partly-cloudy"] .sky-moon{opacity:.7}
  .house-stage[data-weather="exceptional"]::after{opacity:.28;background:radial-gradient(ellipse at 50% 20%,#c8b3c9,transparent 70%)}
  .house-badge,.house-condition{z-index:3}
  @keyframes cc-rain-fall{0%{top:-12px;opacity:0;transform:translateX(0) rotate(18deg)}8%{opacity:var(--rain-opacity)}88%{opacity:var(--rain-opacity)}100%{top:calc(100% + 12px);opacity:0;transform:translateX(var(--rain-drift)) rotate(18deg)}}
  @keyframes cc-snow{to{background-position:34px 180px,-22px 240px}}
  @keyframes cc-fog{to{transform:translateX(12px) scale(1.05);opacity:.48}}
  @keyframes cc-wind{to{background-position:48px 0}}
  @keyframes cc-lightning{0%,94%,97%,100%{background-color:transparent}95%,96%{background-color:#f4f4e733}}
  @media (prefers-reduced-motion:reduce){.house-stage,.house-stage::before,.house-stage::after,.house-rain i{animation:none!important;transition:none!important}}
`;

if (!customElements.get("climate-control-center")) customElements.define("climate-control-center", ClimateControlCenter);
window.customCards = window.customCards || [];
window.customCards.push({ type: "climate-control-center", name: "Climate control center", description: "A climate dashboard for heating, air conditioning and boiler history." });
