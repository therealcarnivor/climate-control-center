const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

let Card;
class HTMLElement {
  attachShadow() {
    this.shadowRoot = { innerHTML: "", addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; } };
  }
}
const context = {
  HTMLElement,
  window: {},
  customElements: {
    get() { return undefined; },
    define(_name, element) { Card = element; },
  },
  confirm: () => true,
  console,
  setTimeout, clearTimeout, setInterval, clearInterval,
};
vm.runInNewContext(fs.readFileSync(require("node:path").join(__dirname, "..", "custom_components", "climate_control_center", "frontend", "climate-control-center.js"), "utf8"), context);

function makeCard() {
  const card = new Card();
  card.setConfig({});
  card.hass = { states: {}, callService: async () => {}, callWS: async () => { throw { code: "unknown_command" }; } };
  return card;
}

function click(card, dataset) {
  return card._click({ target: { closest: () => ({ dataset, disabled: false }) } });
}

test("header displays occupancy without a control or boiler indicator", () => {
  const card = makeCard();
  const occupancy = card._config.occupancy;
  for (const [state, label, indicator] of [["on", "Home", "on"], ["off", "off", ""], ["unavailable", "unavailable", ""]]) {
    card._hass.states[occupancy] = { state, attributes: {} };
    const header = card._header().split("</header>")[0];
    assert.match(header, new RegExp(`<span class="pill"><i class="${indicator}"></i> ${label}</span>`));
    assert.doesNotMatch(header, /data-action="more"|Boiler/);
    assert.match(header, /<button class="pill setup-open" data-action="setup-open">/);
  }
});

test("home scene follows Home Assistant time zone across all day periods", () => {
  const card = makeCard();
  card._hass.config = { time_zone: "UTC" };
  const periods = [
    ["2026-06-26T05:00:00Z", "dawn"],
    ["2026-06-26T07:00:00Z", "morning"],
    ["2026-06-26T11:00:00Z", "lunchtime"],
    ["2026-06-26T14:00:00Z", "afternoon"],
    ["2026-06-26T17:00:00Z", "evening"],
    ["2026-06-26T19:00:00Z", "dusk"],
    ["2026-06-26T21:00:00Z", "night"],
  ];
  for (const [date, expected] of periods) {
    assert.equal(card._homeSceneTime(new Date(date)), expected);
  }
  card._hass.config.time_zone = "America/Los_Angeles";
  assert.equal(card._homeSceneTime(new Date("2026-06-26T12:00:00Z")), "dawn");
});

test("home scene maps Home Assistant weather conditions to visual effects", () => {
  const card = makeCard();
  card._config.weather = "weather.home";
  const conditions = [
    ["sunny", "sunny"],
    ["clear-night", "clear-night"],
    ["partlycloudy", "partly-cloudy"],
    ["cloudy", "cloudy"],
    ["rainy", "rain"],
    ["pouring", "heavy-rain"],
    ["snowy", "snow"],
    ["snowy-rainy", "sleet"],
    ["fog", "fog"],
    ["lightning", "lightning"],
    ["lightning-rainy", "storm"],
    ["hail", "hail"],
    ["windy", "windy"],
    ["windy-variant", "windy"],
    ["exceptional", "exceptional"],
  ];
  for (const [state, expected] of conditions) {
    card._hass.states["weather.home"] = { state, attributes: {} };
    assert.equal(card._homeSceneWeather(), expected);
  }
  card._hass.states["weather.home"] = { state: "unavailable", attributes: {} };
  assert.equal(card._homeSceneWeather(), "none");
  assert.match(card._homeView(), /data-weather="none"/);
  card._hass.states["weather.home"] = { state: "pouring", attributes: {} };
  assert.match(card._homeView(), /data-weather="heavy-rain"/);
  assert.match(card._homeView(), /class="house-condition">[^<]* · heavy rain<\/span>/);
});

test("house rain scatters independently timed droplets across the scene", () => {
  const card = makeCard(), rain = card._homeRainDrops();
  const positions = [...rain.matchAll(/--rain-x:([\d.]+)%/g)].map(([, value]) => value);
  const durations = [...rain.matchAll(/--rain-duration:([\d.]+)s/g)].map(([, value]) => value);
  assert.equal(positions.length, 48);
  assert.ok(new Set(positions).size > 45);
  assert.ok(new Set(durations).size > 35);
  assert.match(Card.styles, /animation:cc-rain-fall var\(--rain-duration\) linear var\(--rain-delay\) infinite/);
  assert.match(Card.styles, /@keyframes cc-rain-fall/);
});

test("home scene clock updates its lighting and weather without rebuilding the card", () => {
  const card = makeCard(), attributes = [{}, {}], caption = { textContent: "" };
  const stage = {
    dataset: {},
    querySelector: () => caption,
    querySelectorAll: () => attributes.map((item) => ({
      setAttribute: (name, value) => { item[name] = value; },
    })),
  };
  card.shadowRoot.querySelector = () => stage;
  card._homeSceneTime = () => "dusk";
  card._homeSceneWeather = () => "rain";
  card._updateHomeScene();
  assert.equal(stage.dataset.timeOfDay, "dusk");
  assert.equal(stage.dataset.weather, "rain");
  assert.equal(caption.textContent, "Dusk · rain");
  assert.deepEqual(attributes.map(({ cx, cy }) => [cx, cy]), [[112, 140], [112, 140]]);
});

test("area radiator and AC cards share readable window status without hiding unavailable readings", () => {
  const card = makeCard();
  const room = {
    radiator: "climate.radiator", ac: "climate.ac", window: "binary_sensor.window",
    running: "sensor.running", override: "input_boolean.override",
  };
  card._hass.states["sensor.running"] = { state: "idle", attributes: {} };
  card._hass.states["input_boolean.override"] = { state: "off", attributes: {} };
  for (const [state, expected] of [["on", "Open"], ["off", "Closed"], ["unknown", "unknown"], ["unavailable", "unavailable"]]) {
    card._hass.states[room.window] = { state, attributes: {} };
    for (const kind of ["heat", "ac"]) {
      const html = card._control(room, kind);
      assert.match(html, new RegExp(`data-action="more" data-id="binary_sensor.window"><span>Window</span><b>${expected}</b>`));
      assert.match(html, kind === "heat" ? /Running state<\/span><b>idle/ : /Manual override<\/span><b>off/);
    }
  }
  assert.doesNotMatch(card._control({ ...room, window: undefined }, "heat"), /<span>Window<\/span>/);
});

test("AC manual override end picker saves and removes a one-off time", async () => {
  const card = makeCard(), calls = [];
  const room = { ac: "climate.ac", override: "input_boolean.override" };
  card._hass.config = { time_zone: "UTC" };
  card._hass.states[room.override] = { state: "on", attributes: {} };
  card._controlOverrides = { [room.ac]: { paused: false, manual: true, timed_available: true, until: null } };
  card._hass.callWS = async (message) => {
    calls.push(message);
    return { until: message.time ? "2026-12-25T06:00:00+00:00" : null };
  };
  assert.match(card._control(room, "ac"), /Manual override stops at/);
  await click(card, { action: "override-end-open", id: room.ac });
  assert.match(card._overrideDialog(), /step="5"/);
  card._change({ target: { dataset: { overrideTime: "" }, value: "06:03" } });
  assert.equal(card._overrideEditor.invalid, true);
  card._change({ target: { dataset: { overrideTime: "" }, value: "06:00" } });
  await click(card, { action: "override-end-save" });
  assert.equal(calls[0].entity_id, room.ac);
  assert.equal(calls[0].time, "06:00");
  assert.equal(card._controlOverrides[room.ac].until, "2026-12-25T06:00:00+00:00");
  await click(card, { action: "override-end-open", id: room.ac });
  await click(card, { action: "override-end-remove" });
  assert.equal(calls[1].time, null);
  assert.equal(card._controlOverrides[room.ac].until, null);
  card._controlOverrides[room.ac].timed_available = false;
  assert.doesNotMatch(card._control(room, "ac"), /Manual override stops at/);
});

test("area setup groups details and discovers AC action choices from HA", async () => {
  const card = makeCard(), saves = [];
  card._hass.areas = {};
  const room = {
    name: "Study", ac: "climate.study", ac_target: "input_number.study",
    sensor: "sensor.study", fan_mode: "auto", swing_horizontal_mode: "old",
  };
  card._hass.states["climate.study"] = { state: "off", attributes: {
    fan_mode: "low", fan_modes: ["auto", "low", "<custom>"],
    swing_modes: ["off", "vertical"], swing_horizontal_modes: ["off", "left"],
  } };
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration/save") {
      saves.push(message);
      return { revision: 2, configuration: message.configuration };
    }
    return { revision: saves.length ? 2 : 1, configuration: {
      rooms: [room], systems: [], occupancy: "input_boolean.home", ac_schedule: "schedule.ac",
    }, exclusions: {}, automations: [], control_status: { enabled: false } };
  };
  await card._openSetup();
  await click(card, { action: "setup-tab", tab: "rooms" });
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /aria-label="General Area details"/);
  assert.match(html, /aria-label="Radiator"/);
  assert.match(html, /aria-label="AC"/);
  assert.match(html, /value="auto" selected/);
  assert.match(html, /value="vertical"/);
  assert.match(html, /value="left"/);
  assert.match(html, /value="old" selected>old \(unavailable\)/);
  assert.match(html, /&lt;custom&gt;/);
  assert.match(html, /Current: low/);
  assert.match(html, /Leave unchanged/);
  card._change({ target: { dataset: { setupScope: "rooms", field: "swing_mode", index: "0" }, value: "vertical" } });
  await card._saveSetup();
  assert.equal(saves[0].configuration.rooms[0].swing_mode, "vertical");
  card._change({ target: { dataset: { setupScope: "rooms", field: "ac", index: "0" }, value: "climate.other" } });
  for (const field of ["fan_mode", "swing_mode", "swing_horizontal_mode"]) {
    assert.equal(card._setup.draft.rooms[0][field], undefined);
  }
  assert.match(card.shadowRoot.innerHTML, /No supported options reported by Home Assistant/);
});

test("preview hides entity IDs in tooltips and colors equipment by snapshot HVAC status", () => {
  const card = makeCard();
  const draft = {
    occupancy: "input_boolean.occupied", boiler: "climate.boiler", systems: [],
    rooms: [
      { name: "Heat", radiator: "climate.heat", ac: "climate.cool" },
      { name: "Rest", radiator: "climate.idle", ac: "climate.missing" },
    ],
  };
  const preview = { actions: [], inputs: {
    "input_boolean.occupied": { state: "on" },
    "climate.heat": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.cool": { state: "cool", attributes: { hvac_action: "cooling" } },
    "climate.idle": { state: "heat", attributes: { hvac_action: "idle" } },
    "climate.boiler": { state: "off", attributes: { hvac_action: "idle" } },
    "climate.missing": null,
  } };
  const markup = card._previewContext(preview, draft);
  assert.match(markup, /title="Entity: input_boolean\.occupied"><b>Occupancy:<\/b> on<\/span>/);
  assert.match(markup, /preview-device--heat"><strong>Heat · Radiator/);
  assert.match(markup, /Heat · Radiator<\/strong><span class="preview-device-summary"> · No immediate command proposed<\/span><div class="preview-inputs">/);
  assert.match(markup, /preview-device--cool"><strong>Heat · Air conditioner/);
  assert.match(markup, /preview-device--idle"><strong>Rest · Radiator/);
  assert.match(markup, /preview-device--unknown"><strong>Rest · Air conditioner/);
  assert.match(markup, /preview-device--off"><strong>Boiler/);
  assert.equal(card._previewDeviceStatus({ state: "unavailable", attributes: { hvac_action: "heating" } }), "unknown");
  assert.equal(card._previewDeviceStatus({ state: "cool", attributes: {} }), "cool");
});

test("action history distinguishes proposals and live attempts and escapes recorded values", () => {
  const card = makeCard();
  const markup = card._previewActionHistory({
    action_history: [
      { at: "2026-01-05T12:05:00Z", mode: "simulation", status: "proposed", entity_id: "climate.room", operation: "set_hvac_mode", value: "heat" },
      { at: "2026-01-05T12:06:00Z", mode: "live", status: "attempted", entity_id: "climate.room", operation: "set_temperature", value: 20 },
      { at: "2026-01-05T12:07:00Z", mode: "live", status: "failed", entity_id: "<device>", operation: "set_hvac_mode", value: "heat" },
      { at: "2026-01-05T12:08:00Z", mode: "external", status: "review", entity_id: "entity_id: number.room", operation: "number.set_value", value: null },
      { at: "2026-01-05T12:09:00Z", mode: "live", status: "attempted", entity_id: "climate.second", operation: "multisplit_conflict_off", value: "heat" },
      { at: "2026-01-05T12:10:00Z", mode: "external", status: "requested", entity_id: "input_number.room", operation: "set_value", value: 21 },
      { at: "2026-01-05T12:11:00Z", mode: "external", status: "observed", entity_id: "climate.room", operation: "set_temperature", value: 20 },
      { at: "2026-01-05T12:12:00Z", mode: "state", status: "changed", entity_id: "input_boolean.occupied", operation: "Occupancy", value: "on -> off" },
    ],
  });
  assert.match(markup, /Simulated · Proposed/);
  assert.match(markup, /Live · Attempted/);
  assert.match(markup, /Live · Failed/);
  assert.match(markup, /Outside · Review/);
  assert.match(markup, /number\.set_value · entity_id: number\.room/);
  assert.match(markup, /climate\.second · Multisplit conflict: turn off · Group mode: heat/);
  assert.match(markup, /Outside · Requested/);
  assert.match(markup, /Outside · Observed/);
  assert.match(markup, /State · Observed/);
  assert.match(markup, /input_boolean\.occupied · Occupancy · on -&gt; off/);
  assert.match(markup, /input_number\.room · set_value · 21/);
  assert.match(markup, /&lt;device&gt;/);
  assert.match(markup, /role="region" aria-label="Controller action history"/);
  assert.match(card._previewActionHistory({ action_history: [] }), /No actions recorded/);
  assert.match(card._previewActionHistory({}), /Update the companion integration/);
  assert.match(card._previewActionHistory({ action_history: [], action_history_error: "<storage error>" }), /&lt;storage error&gt;/);
});

test("preview displays and refreshes history without running live preview", async () => {
  const card = makeCard(), calls = [];
  let history = [{
    at: "2026-01-05T12:12:00Z", mode: "state", status: "changed",
    entity_id: "input_boolean.occupied", operation: "Occupancy", value: "on -> off",
  }];
  card._hass.callWS = async (message) => {
    calls.push(message.type);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { rooms: [], systems: [] }, exclusions: {},
      control_status: { enabled: false }, automations: [],
    };
    if (message.type === "climate_control_center/action_history") {
      if (!history) throw new Error("offline");
      return { action_history: history, action_history_error: null };
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  assert.match(card.shadowRoot.innerHTML, /input_boolean\.occupied · Occupancy · on -&gt; off/);
  assert.match(card.shadowRoot.innerHTML, /Live preview off/);
  assert.equal(card._setup.preview, null);
  assert.equal(calls.includes("climate_control_center/preview"), false);
  history = null;
  await click(card, { action: "setup-refresh-action-history" });
  assert.match(card.shadowRoot.innerHTML, /History refresh failed: offline · Showing last successful history/);
  assert.match(card.shadowRoot.innerHTML, /input_boolean\.occupied/);
  await click(card, { action: "setup-close" });
});

test("recent history filters combine displayed type and outcome and survive refresh", async () => {
  const card = makeCard(), calls = [];
  const entries = [
    { mode: "state", status: "changed", entity_id: "state.entry", operation: "state" },
    { mode: "external", status: "observed", entity_id: "outside.entry", operation: "state" },
    { mode: "live", status: "attempted", entity_id: "live.entry", operation: "state" },
    { mode: "live", status: "failed", entity_id: "failed.entry", operation: "state" },
  ];
  card._hass.callWS = async (message) => {
    calls.push(message.type);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { rooms: [], systems: [] }, exclusions: {},
      control_status: { enabled: false }, automations: [],
    };
    if (message.type === "climate_control_center/action_history") return { action_history: entries };
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  assert.match(card.shadowRoot.innerHTML, /data-history-filter="mode"/);
  assert.match(card.shadowRoot.innerHTML, /data-history-filter="status"/);
  assert.match(card.shadowRoot.innerHTML, /state\.entry/);
  assert.match(card.shadowRoot.innerHTML, /live\.entry/);

  const callsBeforeFilter = calls.length;
  card._change({ target: { dataset: { historyFilter: "status" }, value: "observed" } });
  assert.match(card.shadowRoot.innerHTML, /state\.entry/);
  assert.match(card.shadowRoot.innerHTML, /outside\.entry/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /live\.entry/);
  card._change({ target: { dataset: { historyFilter: "mode" }, value: "state" } });
  assert.match(card.shadowRoot.innerHTML, /state\.entry/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /outside\.entry/);
  assert.equal(calls.length, callsBeforeFilter);
  assert.equal(card._setupDirty(), false);
  await click(card, { action: "setup-refresh-action-history" });
  assert.match(card.shadowRoot.innerHTML, /value="state" selected/);
  assert.match(card.shadowRoot.innerHTML, /value="observed" selected/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /outside\.entry/);

  card._change({ target: { dataset: { historyFilter: "mode" }, value: "live" } });
  assert.match(card.shadowRoot.innerHTML, /No actions match the selected filters/);
  card._change({ target: { dataset: { historyFilter: "status" }, value: "attempted" } });
  assert.match(card.shadowRoot.innerHTML, /live\.entry/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /failed\.entry/);
  card._change({ target: { dataset: { historyFilter: "mode" }, value: "" } });
  card._change({ target: { dataset: { historyFilter: "status" }, value: "" } });
  assert.match(card.shadowRoot.innerHTML, /outside\.entry/);
  assert.match(card.shadowRoot.innerHTML, /failed\.entry/);
  await click(card, { action: "setup-close" });
});

test("action history ignores older responses and responses after closing setup", async () => {
  const card = makeCard(), pending = [];
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { rooms: [], systems: [] }, exclusions: {},
      control_status: { enabled: false }, automations: [],
    };
    if (message.type === "climate_control_center/action_history") {
      return new Promise((resolve) => pending.push(resolve));
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  const first = card._refreshActionHistory(), second = card._refreshActionHistory();
  pending[1]({ action_history: [{ entity_id: "new" }] });
  await second;
  pending[0]({ action_history: [{ entity_id: "old" }] });
  await first;
  assert.equal(card._setup.actionHistory.action_history[0].entity_id, "new");
  const last = card._refreshActionHistory();
  await click(card, { action: "setup-close" });
  pending[2]({ action_history: [] });
  await last;
  assert.equal(card._setup, null);
});

test("configured running sensors drive radiator preview, live status and history", async () => {
  const card = makeCard();
  const room = { name: "Study", radiator: "climate.room", running: "sensor.running" };
  card._config.rooms = [room];
  card._hass.states = {
    "climate.room": { state: "heat", attributes: { hvac_action: "heating" } },
    "sensor.running": { state: "idle", attributes: {} },
  };
  const preview = { actions: [], inputs: card._hass.states };
  const draft = { rooms: [room], systems: [] };
  let html = card._previewContext(preview, draft);
  assert.match(html, /preview-device--idle"><strong>Study · Radiator/);
  assert.match(html, /Running state:<\/b> idle/);
  assert.match(card._homeView(), /0 heating · 1 idle · 1 configured/);
  assert.match(card._roomsView(), /♨ idle/);
  card._hass.states["sensor.running"] = { state: "heat", attributes: {} };
  assert.match(card._homeView(), /1 heating · 0 idle · 1 configured/);
  card._hass.states["sensor.running"] = { state: "unavailable", attributes: {} };
  html = card._previewContext(preview, draft);
  assert.match(html, /preview-device--unknown"><strong>Study · Radiator/);
  assert.match(card._homeView(), /0 heating · 0 idle · 1 configured · 1 unknown/);

  const now = Date.now();
  card._historyWindow = { start: now - 3600000, end: now };
  card._history["climate.room"] = [{ state: "heat", attributes: { hvac_action: "heating" }, last_changed: new Date(now - 3600000).toISOString() }];
  card._history["sensor.running"] = [{ state: "idle", attributes: {}, last_changed: new Date(now - 3600000).toISOString() }];
  assert.match(card._activity(room.radiator, "Radiator", room.running), /segment idle/);
  assert.doesNotMatch(card._activity(room.radiator, "Radiator", room.running), /segment hot/);
  let url;
  card._hass.callApi = async (_method, path) => { url = path; return []; };
  await card._refreshHistory();
  assert.ok(new URLSearchParams(url.split("?")[1]).get("filter_entity_id").split(",").includes(room.running));
});

test("preview schedule outlook reports conditional effects, not guaranteed commands", () => {
  const card = makeCard();
  const now = Date.parse("2026-01-05T12:05:00Z");
  card._hass.config = { time_zone: "UTC" };
  card._config.heating_schedule = "schedule.heat";
  card._config.ac_schedule = "schedule.ac";
  card._hass.states["schedule.heat"] = { state: "on", attributes: { next_event: "2026-01-05T13:00:00+00:00" } };
  card._hass.states["schedule.ac"] = { state: "off", attributes: { next_event: "2026-01-05T14:00:00Z" } };
  card._schedules.heating = { monday: [{ from: "12:00:00", to: "13:00:00" }] };
  card._schedules.ac = { monday: [{ from: "14:00:00", to: "15:00:00" }] };
  const draft = { heating_schedule: "schedule.heat", ac_schedule: "schedule.ac", boiler: "climate.boiler", rooms: [{ radiator: "climate.r", ac: "climate.a" }] };
  let outlook = card._previewScheduleOutlook(draft, now);
  assert.match(outlook, /Heating:<\/b> Next schedule boundary in 55 min/);
  assert.match(outlook, /radiators and boiler may turn off/);
  assert.match(outlook, /AC units may turn on/);
  assert.match(outlook, /Boosts, occupancy, pauses, overrides, demand and safety checks/);
  card._schedules.heating.monday.push({ from: "13:00:00", to: "14:00:00" });
  outlook = card._previewScheduleOutlook(draft, now);
  assert.match(outlook, /schedule is expected to remain on at this boundary/);
  card._schedules.heating.monday[0].to = "12:00:00";
  outlook = card._previewScheduleOutlook(draft, now);
  assert.match(outlook, /Schedule details are unavailable or inconsistent/);
  assert.doesNotMatch(outlook, /radiators and boiler may turn off/);
  card._hass.states["schedule.ac"].attributes.next_event = "2026-01-05T11:00:00Z";
  assert.match(card._previewScheduleOutlook(draft, now), /boundary has passed/);
  card._hass.states["schedule.ac"].attributes.next_event = "not-a-date";
  assert.match(card._previewScheduleOutlook(draft, now), /invalid schedule boundary/);
  card._hass.config.time_zone = "America/New_York";
  card._hass.states["schedule.heat"].attributes.next_event = "2026-01-05T13:00:00Z";
  card._schedules.heating = { monday: [{ from: "07:00:00", to: "08:00:00" }] };
  assert.match(card._previewScheduleOutlook(draft, now), /radiators and boiler may turn off/);
  const midnight = { monday: [{ from: "00:00:00", to: "23:59:59.999999" }], tuesday: [] };
  assert.equal(card._scheduleActiveAt(midnight, Date.parse("2026-01-05T23:59:59Z"), "UTC"), true);
  assert.equal(card._scheduleActiveAt(midnight, Date.parse("2026-01-06T00:00:00Z"), "UTC"), false);
});

test("schedule state changes invalidate cached details before showing an outlook", () => {
  const card = makeCard();
  card._config.heating_schedule = "schedule.heat";
  card._hass.states["schedule.heat"] = { state: "on", attributes: {} };
  card._schedules.heating = { monday: [] };
  card.hass = { ...card._hass, states: { ...card._hass.states, "schedule.heat": { state: "off", attributes: {} } } };
  assert.equal(card._schedules.heating, undefined);
});

test("setup pickers filter thousands of entities and preserve unavailable selections", async () => {
  const card = makeCard();
  for (let i = 0; i < 2000; i++) {
    card._hass.states[`climate.device_${i}`] = { state: "off", attributes: { friendly_name: `Room ${i}` } };
  }
  card._hass.callWS = async () => ({
    revision: 1, configuration: { rooms: [{ name: "Study", radiator: "climate.missing", heat_target: "input_number.target" }], systems: [] },
    exclusions: {}, control_status: { enabled: false }, automations: [],
  });
  await click(card, { action: "setup-open" });
  let result = card._pickerOptions("entity", "climate", "climate.missing", "");
  assert.match(result.hint, /Showing 80 of 2000/);
  assert.match(result.options, /climate.missing · unavailable/);
  result = card._pickerOptions("entity", "climate", "climate.missing", "DEVICE_1999");
  assert.match(result.options, /Room 1999 · climate.device_1999/);
  result = card._pickerOptions("entity", "climate", "", "room 1234");
  assert.match(result.options, /climate.device_1234/);
  card._change({ target: { dataset: { setupScope: "rooms", field: "radiator", index: "0" }, value: "" } });
  assert.equal(card._setup.draft.rooms[0].radiator, undefined);
  assert.equal(card._setup.draft.rooms[0].heat_target, undefined);
});

test("live preview coalesces updates, ignores invalidated results and reports failures", async () => {
  const card = makeCard(), pending = [], services = [];
  const configuration = { occupancy: "input_boolean.occupied", rooms: [{ name: "Study", radiator: "climate.room" }], systems: [] };
  card._hass.states = { "input_boolean.occupied": { state: "on", attributes: {} }, "climate.room": { state: "off", attributes: {} } };
  card._hass.callService = async (...args) => services.push(args);
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration, exclusions: {}, control_status: { enabled: false }, automations: [],
    };
    if (message.type === "climate_control_center/preview") return new Promise((resolve, reject) => pending.push({ resolve, reject }));
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  await click(card, { action: "setup-live-preview" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 1);
  card.hass = { ...card._hass, states: { ...card._hass.states, "input_boolean.occupied": { state: "off", attributes: {} } } };
  card.hass = { ...card._hass, states: { ...card._hass.states, "climate.room": { state: "heat", attributes: {} } } };
  pending[0].resolve({ revision: 1, actions: [], issues: [], inputs: { "climate.room": null }, captured_at: "2026-01-01T00:00:00Z", control_status: { enabled: false } });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 2);
  assert.match(card.shadowRoot.innerHTML, /No immediate command proposed/);
  assert.match(card.shadowRoot.innerHTML, /missing/);
  pending[1].reject(new Error("Connection lost"));
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.match(card.shadowRoot.innerHTML, /Preview failed: Connection lost/);
  assert.match(card.shadowRoot.innerHTML, /Stale snapshot/);
  card._queuePreview(0);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 3);
  card._setupInput({ target: { tagName: "INPUT", dataset: { setupScope: "rooms", field: "name", index: "0" }, value: "Edited" } });
  pending[2].resolve({ revision: 1, actions: [{ entity_id: "climate.stale", operation: "turn_on" }], issues: [] });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.doesNotMatch(card.shadowRoot.innerHTML, /climate.stale/);
  assert.equal(card._setupDirty(), true);
  await click(card, { action: "setup-close" });
  assert.equal(card._setup, null);
  assert.equal(services.length, 0);
});

test("live preview resumes after saving and stops on disconnect", async () => {
  const card = makeCard(), pending = [];
  let revision = 1, saved = { rooms: [{ name: "Study", radiator: "climate.room" }], systems: [] };
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision, configuration: saved, exclusions: {}, control_status: { enabled: false }, automations: [],
    };
    if (message.type === "climate_control_center/configuration/save") {
      saved = JSON.parse(JSON.stringify(message.configuration));
      return { revision: ++revision, configuration: saved };
    }
    if (message.type === "climate_control_center/preview") return new Promise((resolve) => pending.push(resolve));
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-live-preview" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 1);
  card._setupInput({ target: { tagName: "INPUT", dataset: { setupScope: "rooms", field: "name", index: "0" }, value: "New name" } });
  pending[0]({ revision: 1, actions: [], issues: [] });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 1);
  await click(card, { action: "setup-save" });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(pending.length, 2);
  card.disconnectedCallback();
  pending[1]({ revision: 2, actions: [{ entity_id: "climate.stale", operation: "turn_on" }], issues: [] });
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(card._setup.livePreview, false);
  assert.equal(card._setup.preview, null);
});

test("target buttons use the helper's step and never exceed its bounds", async () => {
  const card = makeCard();
  const calls = [];
  card._hass.states["input_number.test"] = { state: "20", attributes: { step: 0.5, min: 18, max: 20.5 } };
  card._hass.callService = async (...args) => calls.push(args);
  await click(card, { action: "adjust", id: "input_number.test", delta: "1" });
  assert.deepEqual(calls[0].slice(0, 2), ["input_number", "set_value"]);
  assert.equal(calls[0][2].value, 20.5);
  card._hass.states["input_number.test"].state = "20.5";
  await click(card, { action: "adjust", id: "input_number.test", delta: "1" });
  assert.equal(calls.length, 1);
  assert.match(card._error, /outside/);
});

test("boost starts or cancels the existing timer", async () => {
  const card = makeCard();
  const calls = [];
  card._hass.states["timer.boost"] = { state: "idle", attributes: {} };
  card._hass.callService = async (...args) => calls.push(args);
  await click(card, { action: "boost", id: "timer.boost" });
  card._hass.states["timer.boost"].state = "active";
  await click(card, { action: "boost", id: "timer.boost" });
  assert.equal(calls[0][1], "start");
  assert.equal(calls[1][1], "cancel");
});

test("manual controls use the integration when available and never retry failed commands directly", async () => {
  const card = makeCard();
  const messages = [], direct = [];
  card._hass.states["number.target"] = { state: "20", attributes: { step: 0.5, min: 18, max: 24 } };
  card._hass.states["timer.boost"] = { state: "idle", attributes: {} };
  card._hass.callService = async (...args) => direct.push(args);
  card._hass.callWS = async (message) => { messages.push(message); return { completed: true }; };
  await click(card, { action: "adjust", id: "number.target", delta: "1" });
  await click(card, { action: "boost", id: "timer.boost" });
  assert.equal(messages[0].entity_id, "number.target");
  assert.equal(messages[0].operation, "set_value");
  assert.equal(messages[0].value, 20.5);
  assert.equal(messages[1].operation, "start");
  assert.equal(messages[1].value, null);
  assert.equal(direct.length, 0);
  card._hass.callWS = async () => { throw Object.assign(new Error("Access denied"), { code: "unauthorized" }); };
  await click(card, { action: "boost", id: "timer.boost" });
  assert.match(card._error, /Access denied/);
  assert.equal(direct.length, 0);
  card._hass.callWS = async () => ({});
  await click(card, { action: "boost", id: "timer.boost" });
  assert.match(card._error, /did not confirm/);
  assert.equal(direct.length, 0);
});

test("standalone number helpers use their own service domain", async () => {
  const card = makeCard(), calls = [];
  card._hass.states["number.target"] = { state: "20", attributes: { step: 1, min: 18, max: 24 } };
  card._hass.callService = async (...args) => calls.push(args);
  await click(card, { action: "adjust", id: "number.target", delta: "1" });
  assert.equal(calls[0][0], "number");
  assert.equal(calls[0][2].value, 21);
});

test("setup saves the shared configuration for the dashboard and preview", async () => {
  const card = makeCard();
  const originalRooms = card._config.rooms;
  let saved = { rooms: [], systems: [] }, revision = 0;
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      configuration: saved, revision, control_status: { enabled: false, recovery_required: false }, automations: [], handover: { active: false },
    };
    if (message.type === "climate_control_center/configuration/save") {
      saved = JSON.parse(JSON.stringify(message.configuration));
      return { configuration: saved, revision: ++revision };
    }
    if (message.type === "climate_control_center/preview") return {
      revision, actions: [{ entity_id: "climate.test", operation: "set_hvac_mode", value: "heat" }],
      issues: ["Example warning"], limitations: ["Preview only"],
      control_status: { enabled: false, recovery_required: false },
    };
  };
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /Preview only/);
  assert.match(card.shadowRoot.innerHTML, /Simulation mode/);
  assert.match(card.shadowRoot.innerHTML, /Target, boost and schedule controls elsewhere on the card still change Home Assistant/);
  await click(card, { action: "setup-import" });
  assert.equal(card._setup.draft.rooms.length, originalRooms.length);
  await click(card, { action: "setup-save" });
  assert.equal(card._setup.revision, 1);
  assert.notEqual(card._config.rooms, originalRooms);
  assert.equal(card._config.rooms.length, originalRooms.length);
  await click(card, { action: "setup-tab", tab: "preview" });
  await click(card, { action: "setup-preview" });
  assert.match(card.shadowRoot.innerHTML, /climate\.test/);
  assert.match(card.shadowRoot.innerHTML, /Example warning/);
  assert.match(card.shadowRoot.innerHTML, /existing automations/i);
});

test("shared setup detects YAD embedding for this card instance", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    configuration: { rooms: [], systems: [] }, revision: 1,
  });
  const standardParent = { localName: "hui-card", parentNode: null };
  card.parentNode = standardParent;
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /YAD embedding not detected for this card/);
  assert.ok(card.shadowRoot.innerHTML.indexOf("Shared entities") < card.shadowRoot.innerHTML.indexOf("YAD embedding"));

  const widget = { localName: "yad-widget-card", parentNode: null };
  card.parentNode = { localName: "div", parentNode: { host: widget } };
  card.connectedCallback();
  assert.match(card.shadowRoot.innerHTML, /YAD embedding detected for this card/);
  assert.equal(card._setupDirty(), false);

  card.parentNode = standardParent;
  card.connectedCallback();
  assert.match(card.shadowRoot.innerHTML, /YAD embedding not detected for this card/);
});

test("sections use the full available width and retain YAD widget sizing", () => {
  const card = makeCard();
  assert.equal(Card.getConfigForm().schema.length, 0);
  assert.equal(card.getGridOptions().columns, "full");
  assert.equal(card.getGridOptions().rows, 11);
  assert.equal(card.getGridOptions().min_rows, 11);
  assert.match(card.shadowRoot.innerHTML, /<ha-card class="standard-dashboard">/);

  const widget = { localName: "yad-widget-card", parentNode: null };
  card.parentNode = { localName: "div", parentNode: { host: widget } };
  assert.deepEqual({ ...card.getGridOptions() }, {
    columns: 12, min_columns: 6, rows: 10, min_rows: 6,
  });
  card.connectedCallback();
  assert.match(card.shadowRoot.innerHTML, /<ha-card>/);
  card.parentNode = null;
  card.connectedCallback();
  assert.equal(card.getGridOptions().columns, "full");
  assert.match(card.shadowRoot.innerHTML, /<ha-card class="standard-dashboard">/);
});

test("standard dashboards use Home Assistant theme variables without changing YAD styling", () => {
  const card = makeCard();
  const standardStyle = Card.styles.match(/ha-card\.standard-dashboard\{([^}]+)\}/)[1];
  assert.match(standardStyle, /--h-surface:var\(--ha-card-background,var\(--card-background-color/);
  assert.match(standardStyle, /--h-surface-2:var\(--secondary-background-color/);
  assert.match(standardStyle, /--h-text:var\(--primary-text-color/);
  assert.match(standardStyle, /--h-muted:var\(--secondary-text-color/);
  assert.match(standardStyle, /color:var\(--h-text\)/);
  card.parentNode = { host: { localName: "yad-widget-card" } };
  card.connectedCallback();
  assert.match(card.shadowRoot.innerHTML, /<ha-card>/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /<ha-card class="standard-dashboard">/);
});

test("new installations can find helper guidance and enable control without old automations", async () => {
  const card = makeCard(), calls = [];
  let enabled = false;
  const configuration = {
    occupancy: "input_boolean.home", heating_schedule: "schedule.heat",
    rooms: [{ name: "Study", radiator: "climate.study", heat_target: "input_number.study" }], systems: [],
  };
  card._hass.callWS = async (message) => {
    calls.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration, exclusions: {}, automations: [],
      automation_selection: { revision: 0, automations: [] },
      control_status: { enabled }, handover: { active: enabled, legacy: [] },
    };
    if (message.type === "climate_control_center/control/takeover") {
      enabled = true;
      return { control_status: { enabled } };
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /Helper setup guide/);
  assert.match(card.shadowRoot.innerHTML, /Copy dashboard setup is optional/);
  await click(card, { action: "setup-tab", tab: "control" });
  assert.match(card.shadowRoot.innerHTML, /leave the selection empty/i);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-action="control-takeover" disabled/);
  await click(card, { action: "control-takeover" });
  const takeover = calls.find((message) => message.type === "climate_control_center/control/takeover");
  assert.equal(takeover.automations.length, 0);
  assert.equal(card._setup.controlStatus.enabled, true);
  assert.match(card.shadowRoot.innerHTML, /Controller active/);
  assert.match(card.shadowRoot.innerHTML, /Do not run competing automations/);
});

test("setup preserves unsaved edits on conflict and clears removed multisplit assignments", async () => {
  const card = makeCard();
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: {
        rooms: [{ name: "Room", ac: "climate.ac", ac_system: "system_1" }],
        systems: [{ id: "system_1", name: "System 1" }],
      },
    };
    throw new Error("Climate configuration changed; reload before editing");
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-remove-system", index: "0" });
  assert.equal(card._setup.draft.rooms[0].ac_system, undefined);
  await click(card, { action: "setup-save" });
  assert.match(card.shadowRoot.innerHTML, /changed; reload/);
  assert.equal(card._setup.draft.systems.length, 0);
  assert.equal(card._setupDirty(), true);
});

test("setup reports a missing integration instead of changing the dashboard", async () => {
  const card = makeCard();
  const originalRooms = card._config.rooms;
  card._hass.callWS = async () => { throw new Error("Unknown command"); };
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /Unknown command/);
  assert.match(card.shadowRoot.innerHTML, /Install the companion integration/);
  assert.equal(card._config.rooms, originalRooms);
});

test("shared dashboard configuration updates devices, handles permission changes, and ignores stale responses", async () => {
  const card = makeCard();
  let result = {
    configured: true, revision: 3,
    configuration: { occupancy: "", heating_schedule: "", ac_schedule: "", boiler: "", outdoor: "", weather: "",
      systems: [], rooms: [{ name: "Study", radiator: "climate.study" }] },
  };
  card._hass.callWS = async () => result;
  await card._refreshSharedConfiguration();
  assert.equal(card._config.rooms[0].name, "Study");
  assert.equal(card._config.boiler, "");
  result = { ...result, configuration: { ...result.configuration, rooms: [] } };
  await card._refreshSharedConfiguration();
  assert.equal(card._config.rooms.length, 0);
  result = { ...result, revision: 2, configuration: { ...result.configuration, rooms: [{ name: "Old" }] } };
  await card._refreshSharedConfiguration();
  assert.equal(card._config.rooms.length, 0);
});

test("setup reports a handover requiring review without enabling control", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] },
    control_status: { enabled: false, recovery_required: true, last_error: "<device error>" },
  });

  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /previous handover requires review/i);
  assert.match(card.shadowRoot.innerHTML, /control has not resumed/i);
  assert.match(card.shadowRoot.innerHTML, /&lt;device error&gt;/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /<device error>/);
});

test("setup does not describe active or unknown control as simulation", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] },
    control_status: { enabled: true, recovery_required: false },
  });
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /Controller active/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Keep your existing automations enabled/);
  card._hass.callWS = async () => ({ revision: 1, configuration: { systems: [], rooms: [] } });
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /Controller status unavailable/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Simulation mode/);
});

test("setup shows an outside-command pause and controller issues on the preview tab", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] },
    control_status: {
      enabled: true, external_review_required: true,
      issues: ["An external control command requires review; equipment control is paused", "<sensor> unavailable"],
      external_commands: [{ at: "2026-01-05T12:05:00Z", service: "number.set_value", targets: "entity_id: <number.room>" }],
    },
  });
  await click(card, { action: "setup-open" });
  card._setup.tab = "preview";
  card._render();
  assert.match(card.shadowRoot.innerHTML, /Controller paused/);
  assert.match(card.shadowRoot.innerHTML, /automatic equipment control is paused/);
  assert.match(card.shadowRoot.innerHTML, /Open the Control tab to review it/);
  assert.match(card.shadowRoot.innerHTML, /number\.set_value/);
  assert.match(card.shadowRoot.innerHTML, /entity_id: &lt;number\.room&gt;/);
  assert.match(card.shadowRoot.innerHTML, /originating automation is not identified/);
  assert.match(card.shadowRoot.innerHTML, /&lt;sensor&gt; unavailable/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /<sensor> unavailable/);
});

test("pending outside targets are shown without claiming global pause", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] },
    handover: { active: true, legacy: [] },
    control_status: {
      enabled: true, external_review_required: false,
      pending_targets: { "input_number.room": { value: 20, at: "2026-01-05T12:05:00Z", source: "climate.room" } },
      pending_modes: { "climate.room": { mode: "off", at: "2026-01-05T12:05:00Z", schedule: "schedule.heat" } },
    },
  });
  await click(card, { action: "setup-open" });
  assert.match(card.shadowRoot.innerHTML, /climate\.room → input_number\.room: 20/);
  assert.match(card.shadowRoot.innerHTML, /Outside mode changes await a matching report or review/);
  assert.match(card.shadowRoot.innerHTML, /climate\.room: off/);
  assert.match(card.shadowRoot.innerHTML, /affected equipment is held/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /automatic equipment control is paused/);
  card._setup.tab = "control";
  card._render();
  assert.match(card.shadowRoot.innerHTML, /Review outside command/);
});

test("in-card target review shows requested and reported values and confirms either choice", async () => {
  const oldConfirm = context.confirm;
  context.confirm = () => { throw new Error("Outside review must not use a browser prompt"); };
  try {
    for (const resolution of ["retry", "reported"]) {
      const card = makeCard(), calls = [];
      const pending = { value: 17, at: "2026-01-05T12:05:00Z", source: "climate.room" };
      let status = { enabled: true, external_review_required: false, pending_modes: {}, pending_targets: { "input_number.room": pending } };
      card._hass.states["climate.room"] = { state: "heat", attributes: { temperature: 21 } };
      card._hass.callWS = async (message) => {
        calls.push(message);
        if (message.type === "climate_control_center/configuration") return {
          revision: 1, configuration: { systems: [], rooms: [] }, control_status: status,
          handover: { active: true, legacy: [] }, exclusions: {}, automations: [],
        };
        if (message.type === "climate_control_center/control/resolve_target") {
          status = { ...status, pending_targets: {} };
          return { control_status: status };
        }
        throw new Error(`Unexpected ${message.type}`);
      };
      await click(card, { action: "setup-open" });
      card._setup.tab = "control";
      await click(card, { action: "control-review" });
      assert.match(card.shadowRoot.innerHTML, /Requested: <strong>17<\/strong> · Reported: <strong>21<\/strong>/);
      assert.match(card.shadowRoot.innerHTML, /Retry requested target/);
      assert.match(card.shadowRoot.innerHTML, /Use reported target/);
      await click(card, { action: "control-review-choice", id: "input_number.room", kind: resolution });
      assert.match(card.shadowRoot.innerHTML, /Confirm target choice/);
      await click(card, { action: "control-review-cancel" });
      assert.equal(calls.some((call) => call.type.endsWith("/resolve_target")), false);
      await click(card, { action: "control-review-choice", id: "input_number.room", kind: resolution });
      await click(card, { action: "control-review-resolve" });
      const request = calls.find((call) => call.type.endsWith("/resolve_target"));
      assert.equal(request.confirmed, true);
      assert.equal(request.entity_id, "input_number.room");
      assert.deepEqual({ ...request.expected }, pending);
      assert.equal(request.reported, 21);
      assert.equal(request.resolution, resolution);
      assert.match(card.shadowRoot.innerHTML, /No outside commands are awaiting review/);
    }
  } finally {
    context.confirm = oldConfirm;
  }
});

test("in-card review disables target choices when reported value is unavailable", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: true, legacy: [] },
    control_status: { enabled: true, pending_targets: { "input_number.room": { value: 17, at: "now", source: "climate.room" } } },
  });
  await click(card, { action: "setup-open" });
  card._setup.tab = "control";
  await click(card, { action: "control-review" });
  assert.match(card.shadowRoot.innerHTML, /Reported: <strong>Unavailable<\/strong>/);
  assert.match(card.shadowRoot.innerHTML, /data-kind="retry" disabled/);
  assert.match(card.shadowRoot.innerHTML, /data-kind="reported" disabled/);
});

test("failed target choices refresh the review when a helper command pauses control", async () => {
  for (const resolution of ["retry", "reported"]) {
    const card = makeCard(), calls = [];
    const pending = { value: 17, at: "now", source: "climate.room" };
    let status = { enabled: true, pending_modes: {}, pending_targets: { "input_number.room": pending } };
    card._hass.states["climate.room"] = { state: "heat", attributes: { temperature: 16.5 } };
    card._hass.callWS = async (message) => {
      calls.push(message);
      if (message.type === "climate_control_center/configuration") return {
        revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: true, legacy: [] },
        control_status: status, exclusions: {}, automations: [],
      };
      if (message.type === "climate_control_center/control/resolve_target") {
        if (status.external_review_required) throw new Error("Review outside commands before resolving targets");
        status = { ...status, pending_targets: {} };
        return { control_status: status };
      }
      if (message.type === "climate_control_center/control/review_command") {
        assert.equal(message.review_kind, "external");
        assert.equal(message.expected_commands[0].service, "input_number.decrement");
        status = { ...status, external_review_required: false, external_commands: [] };
        return { control_status: status };
      }
      throw new Error(`Unexpected ${message.type}`);
    };
    await click(card, { action: "setup-open" });
    card._setup.tab = "control";
    await click(card, { action: "control-review" });
    await click(card, { action: "control-review-choice", id: "input_number.room", kind: resolution });
    status = { ...status, external_review_required: true,
      external_commands: [{ at: "later", service: "input_number.decrement", targets: "entity_id: input_number.room" }] };
    await click(card, { action: "control-review-resolve" });
    const panel = card.shadowRoot.innerHTML.split('<section class="control-review"')[1];
    assert.match(panel, /Review outside commands before resolving targets/);
    assert.match(panel, /input_number\.decrement/);
    assert.match(panel, /data-kind="retry" disabled/);
    assert.match(panel, /data-kind="reported" disabled/);
    assert.doesNotMatch(panel, /Confirm target choice/);
    await click(card, { action: "control-review-confirm" });
    await click(card, { action: "control-review-choice", id: "input_number.room", kind: resolution });
    await click(card, { action: "control-review-resolve" });
    assert.equal(calls.filter((call) => call.type.endsWith("/resolve_target")).length, 2);
    assert.match(card.shadowRoot.innerHTML, /No outside commands are awaiting review/);
  }
});

test("failed target choices remove a review that was already resolved", async () => {
  const card = makeCard();
  let status = { enabled: true, pending_targets: { "input_number.room": { value: 17, at: "now" } } };
  card._hass.states["input_number.room"] = { state: "17", attributes: {} };
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: true, legacy: [] },
      control_status: status,
    };
    status = { enabled: true, pending_targets: {} };
    throw new Error("There are no target changes ready for review");
  };
  await click(card, { action: "setup-open" });
  card._setup.tab = "control";
  await click(card, { action: "control-review" });
  await click(card, { action: "control-review-choice", id: "input_number.room", kind: "reported" });
  await click(card, { action: "control-review-resolve" });
  assert.match(card.shadowRoot.innerHTML, /No outside commands are awaiting review/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Confirm target choice|data-kind="reported"/);
  assert.match(card.shadowRoot.innerHTML, /There are no target changes ready for review/);
});

test("in-card review confirms the displayed outside-command snapshot first", async () => {
  const card = makeCard(), calls = [];
  let status = {
    enabled: true, external_review_required: true,
    external_commands: [{ at: "now", service: "climate.set_hvac_mode", targets: "entity_id: climate.room" }],
    pending_modes: {}, pending_targets: { "input_number.room": { value: 17, at: "now", source: "climate.room" } },
  };
  card._hass.states["climate.room"] = { state: "heat", attributes: { temperature: 21 } };
  card._hass.callWS = async (message) => {
    calls.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: true, legacy: [] },
      control_status: status, exclusions: {}, automations: [],
    };
    if (message.type === "climate_control_center/control/review_command") {
      status = { ...status, external_review_required: false, external_commands: [] };
      return { control_status: status };
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  card._setup.tab = "control";
  await click(card, { action: "control-review" });
  assert.match(card.shadowRoot.innerHTML, /data-kind="retry" disabled/);
  await click(card, { action: "control-review-confirm" });
  const request = calls.find((call) => call.type.endsWith("/review_command"));
  assert.equal(request.review_kind, "external");
  assert.equal(request.expected_commands[0].service, "climate.set_hvac_mode");
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-kind="retry" disabled/);
});

test("setup status does not repeat the same interrupted recovery alert", async () => {
  const card = makeCard();
  const recovery = "climate.room: recovery was interrupted; review before resuming";
  card._hass.callWS = async () => ({
    revision: 1,
    configuration: { systems: [], rooms: [] },
    handover: { active: true, legacy: [] },
    control_status: {
      enabled: true,
      recovery_required: false,
      recovery_holds: ["climate.room"],
      last_error: recovery,
      issues: [recovery],
    },
  });

  await click(card, { action: "setup-open" });
  const occurrences = card.shadowRoot.innerHTML.match(new RegExp(recovery.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g")) || [];
  assert.equal(occurrences.length, 1);
});

test("interrupted radiator recovery can be reviewed and released without stopping control", async () => {
  const card = makeCard(), messages = [];
  const id = "climate.room", updated = "2027-01-01T15:10:32.000789+00:00";
  let holds = [id];
  card._hass.states[id] = { state: "off", last_updated: "2027-01-01T15:10:32.000Z", attributes: { temperature: 7 } };
  card._hass.callWS = async (message) => {
    messages.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, exclusions: {},
      control_status: { enabled: true, recovery_required: false, recovery_holds: holds },
      handover: { active: true, legacy: [], revision: 1 }, automations: [],
      automation_selection: { revision: 0, automations: [] },
    };
    if (message.type === "climate_control_center/control/recovery_snapshot") {
      return { entity_id: id, state: "off", last_updated: updated, temperature: 8 };
    }
    if (message.type === "climate_control_center/control/release_recovery") {
      holds = [];
      return { control_status: { enabled: true, recovery_holds: [] } };
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  const previousConfirm = context.confirm;
  let confirmation = "";
  context.confirm = (message) => { confirmation = message; return true; };
  try {
    await click(card, { action: "setup-open" });
    await click(card, { action: "setup-tab", tab: "control" });
    assert.match(card.shadowRoot.innerHTML, /Review and release radiator/);
    assert.match(card.shadowRoot.innerHTML, /Reported mode: off · Reported target: 7/);
    await click(card, { action: "control-release-recovery", id });
    const request = messages.find((message) => message.type.endsWith("/release_recovery"));
    assert.equal(request.confirmed, true);
    assert.equal(request.entity_id, id);
    assert.equal(request.expected_state, "off");
    assert.equal(request.expected_updated, updated);
    assert.match(confirmation, /Reported target: 8/);
    assert.match(confirmation, /may operate it immediately/);
    assert.doesNotMatch(card.shadowRoot.innerHTML, /Review and release radiator/);
    assert.equal(messages.some((message) => message.type.endsWith("/stop")), false);
  } finally {
    context.confirm = previousConfirm;
  }
});

test("a failed radiator snapshot never releases the hold", async () => {
  const card = makeCard(), messages = [], id = "climate.room";
  card._hass.states[id] = { state: "off", last_updated: "2027-01-01T15:10:32.000Z", attributes: {} };
  card._hass.callWS = async (message) => {
    messages.push(message.type);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] },
      control_status: { enabled: true, recovery_holds: [id] },
      handover: { active: true, pending_recovery: id },
    };
    if (message.type.endsWith("/recovery_snapshot")) throw new Error("Radiator unavailable");
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "control" });
  await click(card, { action: "control-release-recovery", id });
  assert.match(card.shadowRoot.innerHTML, /Radiator unavailable/);
  assert.equal(messages.some((type) => type.endsWith("/release_recovery")), false);
});

test("a stopped handover offers radiator review before resuming", async () => {
  const card = makeCard(), id = "climate.room";
  let pending = true;
  card._hass.states[id] = {
    state: "off", last_updated: "2027-01-01T15:10:32Z", attributes: { temperature: 7 },
  };
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, exclusions: {},
      control_status: { enabled: false, recovery_required: true, recovery_holds: [] },
      handover: { active: true, legacy: [], revision: 1, ...(pending ? { pending_recovery: id } : {}) },
      automations: [], automation_selection: { revision: 0, automations: [] },
    };
    if (message.type === "climate_control_center/control/recovery_snapshot") {
      return { entity_id: id, state: "off", last_updated: "2027-01-01T15:10:32.123456+00:00", temperature: 7 };
    }
    if (message.type === "climate_control_center/control/release_recovery") {
      pending = false;
      return { control_status: { enabled: false, recovery_required: true, recovery_holds: [] } };
    }
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "control" });
  assert.match(card.shadowRoot.innerHTML, /Review and release radiator/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-action="control-resume"/);
  await click(card, { action: "control-release-recovery", id });
  assert.match(card.shadowRoot.innerHTML, /data-action="control-resume"/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Review and release radiator/);
});

test("handover selects only explicitly checked automations and reports restoration", async () => {
  const card = makeCard(), messages = [];
  const legacy = ["automation.heat", "automation.ac", "automation.boiler", "automation.other"];
  const selected = [legacy[0], legacy[3]];
  for (const id of legacy) card._hass.states[id] = { state: "off", attributes: {} };
  let enabled = false;
  let automationSelection = { revision: 0, automations: [] };
  card._hass.callWS = async (message) => {
    messages.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, exclusions: {},
      control_status: { enabled, recovery_required: false, recovery_holds: [] },
      handover: enabled ? { active: true, legacy: selected, revision: 1, original_automation_states: { [legacy[0]]: "on", [legacy[3]]: "off" } } : { active: false },
      automation_selection: automationSelection,
      automations: legacy.map((id) => ({ entity_id: id, name: id, state: "on", candidate: id !== legacy[3], devices: [], name_match: id !== legacy[3] })),
    };
    if (message.type === "climate_control_center/automation_selection/save") {
      automationSelection = { revision: message.revision + 1, automations: Array.from(message.automations) };
      return automationSelection;
    }
    if (message.type === "climate_control_center/control/takeover") {
      assert.equal(message.confirmed, true);
      assert.deepEqual(Array.from(message.automations), selected);
      assert.deepEqual(Array.from(message.reviewed, (item) => item.entity_id), legacy);
      enabled = true;
      return { control_status: { enabled: true } };
    }
    if (message.type === "climate_control_center/control/stop") {
      assert.equal(message.confirmed, true);
      assert.equal(message.restore_automations, true);
      enabled = false;
      return { control_status: { enabled: false }, manual_automations: [] };
    }
    throw new Error("Unexpected command");
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "control" });
  assert.match(card.shadowRoot.innerHTML, /Matches an original automation name/);
  assert.equal(card._setup.selectedAutomations.length, 0);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-control-automation="[^"]+" checked/);
  const checkboxes = card.shadowRoot.innerHTML.match(/<input type="checkbox" data-control-automation="[^"]+"[^>]*>/g);
  assert.equal(checkboxes.length, legacy.length);
  assert.ok(checkboxes.every((input) => !input.includes("disabled")));
  for (const id of selected) card._change({ target: { dataset: { controlAutomation: id }, checked: true } });
  assert.match(card.shadowRoot.innerHTML, /data-control-automation="automation\.heat" checked/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-control-automation="automation\.ac" checked/);
  assert.match(card.shadowRoot.innerHTML, /data-action="control-takeover" disabled/);
  await click(card, { action: "control-save-selection" });
  await click(card, { action: "control-takeover" });
  assert.match(card.shadowRoot.innerHTML, /Controller active/);
  card._setup.draft.test = "unsaved";
  await click(card, { action: "control-stop" });
  assert.equal(enabled, false);
  assert.deepEqual(Array.from(card._setup.selectedAutomations), selected);
  assert.match(card.shadowRoot.innerHTML, /Recorded automation states were restored/i);
  assert.equal(messages.filter((message) => message.type === "climate_control_center/control/stop").length, 1);
});

test("handover shows live enabled, disabled and unavailable automation indicators", async () => {
  const card = makeCard();
  card._hass.states = {
    "automation.on": { state: "on" },
    "automation.off": { state: "off" },
    "automation.unknown": { state: "unavailable" },
  };
  card._hass.callWS = async () => ({
    revision: 1, configuration: { systems: [], rooms: [] }, exclusions: {},
    control_status: { enabled: false }, handover: { active: false },
    automation_selection: { revision: 0, automations: [] },
    automations: ["on", "off", "unknown"].map((id) => ({
      entity_id: `automation.${id}`, name: id, candidate: true, state: id,
    })),
  });
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "control" });
  assert.match(card.shadowRoot.innerHTML, /automation-status--on"><span aria-hidden="true">●<\/span> Enabled/);
  assert.match(card.shadowRoot.innerHTML, /automation-status--off"><span aria-hidden="true">○<\/span> Disabled/);
  assert.match(card.shadowRoot.innerHTML, /automation-status--unknown"><span aria-hidden="true">\?<\/span> Unavailable/);
  card.hass = { ...card._hass, states: { ...card._hass.states, "automation.on": { state: "off" } } };
  assert.equal((card.shadowRoot.innerHTML.match(/automation-status--off"/g) || []).length, 2);
});

test("saving setup preserves explicit choices without selecting newly discovered automations", async () => {
  const card = makeCard();
  let revision = 1;
  let automationSelection = { revision: 0, automations: [] };
  const configuration = { systems: [], rooms: [] };
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration/save") {
      return { revision: ++revision, configuration };
    }
    if (message.type === "climate_control_center/automation_selection/save") {
      automationSelection = { revision: message.revision + 1, automations: Array.from(message.automations) };
      return automationSelection;
    }
    if (message.type === "climate_control_center/configuration") return {
      revision, configuration, exclusions: {}, control_status: { enabled: false }, handover: { active: false },
      automation_selection: automationSelection,
      automations: (revision === 1 ? ["automation.selected", "automation.removed"] : ["automation.selected", "automation.new"])
        .map((entity_id) => ({ entity_id, name: entity_id, state: "on", candidate: true })),
    };
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  for (const id of ["automation.selected", "automation.removed"]) {
    card._change({ target: { dataset: { controlAutomation: id }, checked: true } });
  }
  await click(card, { action: "control-save-selection" });
  await click(card, { action: "setup-save" });
  await click(card, { action: "setup-tab", tab: "control" });
  assert.deepEqual(Array.from(card._setup.selectedAutomations), ["automation.selected", "automation.removed"]);
  assert.match(card.shadowRoot.innerHTML, /Previously selected automations are missing/);
  assert.match(card.shadowRoot.innerHTML, /data-action="control-takeover" disabled/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-control-automation="automation\.new" checked/);
  await click(card, { action: "setup-close" });
  await click(card, { action: "setup-open" });
  assert.deepEqual(Array.from(card._setup.selectedAutomations), ["automation.selected", "automation.removed"]);
  card._change({ target: { dataset: { controlAutomation: "automation.removed" }, checked: false } });
  await click(card, { action: "control-save-selection" });
  await click(card, { action: "setup-close" });
  await click(card, { action: "setup-open" });
  assert.deepEqual(Array.from(card._setup.selectedAutomations), ["automation.selected"]);
});

test("failed automation choice saves remain unsaved and cannot start takeover", async () => {
  const card = makeCard(), calls = [];
  card._hass.callWS = async (message) => {
    calls.push(message.type);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, configuration: { systems: [], rooms: [] }, exclusions: {},
      control_status: { enabled: false }, handover: { active: false },
      automation_selection: { revision: 0, automations: [] },
      automations: [{ entity_id: "automation.heat", name: "Heat", state: "on", candidate: true }],
    };
    if (message.type === "climate_control_center/automation_selection/save") throw new Error("Save failed");
    throw new Error(`Unexpected ${message.type}`);
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "control" });
  card._change({ target: { dataset: { controlAutomation: "automation.heat" }, checked: true } });
  await click(card, { action: "control-save-selection" });
  assert.match(card.shadowRoot.innerHTML, /Save failed/);
  assert.match(card.shadowRoot.innerHTML, /data-action="control-takeover" disabled/);
  await click(card, { action: "control-takeover" });
  assert.ok(!calls.includes("climate_control_center/control/takeover"));
});

test("active schedule pause uses the live endpoint and clearly describes its behavior", async () => {
  const card = makeCard(), messages = [];
  card._hass.callWS = async (message) => {
    messages.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, exclusions: {}, handover: { active: true, legacy: ["automation.a", "automation.b", "automation.c"] },
      configuration: { systems: [], rooms: [{ name: "Room", radiator: "climate.rad", heat_target: "input_number.target" }] },
      control_status: { enabled: true, recovery_required: false },
    };
    if (message.type === "climate_control_center/control/pause") return {
      exclusion: { resume_at: null }, control_status: { enabled: true, recovery_required: false },
    };
    throw new Error("Unexpected command");
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  assert.match(card.shadowRoot.innerHTML, /data-action="setup-toggle-pauses" aria-expanded="false"/);
  assert.match(card.shadowRoot.innerHTML, /id="setup-schedule-pauses" hidden/);
  await click(card, { action: "setup-toggle-pauses" });
  assert.match(card.shadowRoot.innerHTML, /data-action="setup-toggle-pauses" aria-expanded="true"/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /id="setup-schedule-pauses" hidden/);
  assert.match(card.shadowRoot.innerHTML, /without turning the device off/);
  assert.match(card.shadowRoot.innerHTML, /Boosts still work/);
  await click(card, { action: "setup-exclusion", id: "climate.rad" });
  assert.equal(messages.at(-1).type, "climate_control_center/control/pause");
  assert.equal(messages.at(-1).paused, true);
  assert.match(card.shadowRoot.innerHTML, /Resume schedule/);
  assert.match(card.shadowRoot.innerHTML, /data-action="setup-toggle-pauses" aria-expanded="true"/);
  await click(card, { action: "setup-toggle-pauses" });
  assert.match(card.shadowRoot.innerHTML, /id="setup-schedule-pauses" hidden/);
});

test("removing a device also removes its dependent helper selections", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({ revision: 1, configuration: {
    systems: [], rooms: [{ name: "Room", radiator: "climate.rad", heat_target: "input_number.target", heat_boost: "timer.boost", running: "sensor.running" }],
  } });
  await click(card, { action: "setup-open" });
  card._change({ target: { dataset: { setupScope: "rooms", field: "radiator", index: "0" }, value: "" } });
  const room = card._setup.draft.rooms[0];
  assert.equal(room.radiator, undefined);
  assert.equal(room.heat_target, undefined);
  assert.equal(room.heat_boost, undefined);
  assert.equal(room.running, undefined);
});

test("removing AC preserves the window sensor for a remaining radiator", async () => {
  const card = makeCard();
  card._hass.callWS = async () => ({ revision: 1, configuration: {
    systems: [], rooms: [{ name: "Room", radiator: "climate.rad", heat_target: "input_number.target",
      ac: "climate.ac", ac_target: "input_number.ac", window: "binary_sensor.window" }],
  } });
  await click(card, { action: "setup-open" });
  card._change({ target: { dataset: { setupScope: "rooms", field: "ac", index: "0" }, value: "" } });
  assert.equal(card._setup.draft.rooms[0].window, "binary_sensor.window");
  assert.equal(card._setup.draft.rooms[0].ac_target, undefined);
});

test("simulated pauses are explicitly preview-only and do not call device services", async () => {
  const card = makeCard();
  const calls = [];
  card._hass.callService = async (...args) => calls.push(args);
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, exclusions: {}, control_status: { enabled: false, recovery_required: false },
      configuration: { systems: [], rooms: [{ name: "Room", radiator: "climate.rad", heat_target: "input_number.target" }] },
    };
    if (message.type === "climate_control_center/exclusion/set") {
      assert.equal(message.entity_id, "climate.rad");
      return { exclusion: message.excluded ? { resume_at: null } : null, control_enabled: false };
    }
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  assert.match(card.shadowRoot.innerHTML, /do not change devices or automations/);
  await click(card, { action: "setup-exclusion", id: "climate.rad" });
  assert.match(card.shadowRoot.innerHTML, /requires review/);
  await click(card, { action: "setup-exclusion", id: "climate.rad" });
  assert.equal(card._setup.exclusions["climate.rad"], undefined);
  assert.equal(calls.length, 0);
});

test("clearing all simulated pauses leaves manual controls and equipment untouched", async () => {
  const card = makeCard();
  const services = [], messages = [];
  card._hass.callService = async (...args) => services.push(args);
  card._hass.callWS = async (message) => {
    messages.push(message);
    if (message.type === "climate_control_center/configuration") return {
      revision: 1, exclusions: { "climate.rad": { resume_at: null } },
      control_status: { enabled: false, recovery_required: false },
      configuration: { systems: [], rooms: [{ name: "Room", radiator: "climate.rad" }] },
    };
    if (message.type === "climate_control_center/exclusion/clear") return { exclusions: {} };
  };
  await click(card, { action: "setup-open" });
  await click(card, { action: "setup-tab", tab: "preview" });
  assert.match(card.shadowRoot.innerHTML, /Clear simulations/);
  await click(card, { action: "setup-clear-exclusions" });
  assert.equal(messages.at(-1).type, "climate_control_center/exclusion/clear");
  assert.equal(card._setup.exclusions["climate.rad"], undefined);
  assert.match(card.shadowRoot.innerHTML, /No equipment was changed/);
  assert.equal(services.length, 0);
});

test("schedule saves preserve custom block data and reject stale edits", async () => {
  const card = makeCard();
  const original = { id: "heating", name: "Heating", monday: [{ from: "06:00:00", to: "24:00:00", data: { preset: "warm" } }] };
  let current = JSON.parse(JSON.stringify(original));
  const calls = [];
  card._hass.callWS = async (message) => {
    calls.push(message);
    if (message.type === "config/entity_registry/get") return { unique_id: "heating" };
    if (message.type === "schedule/list") return [current];
  };
  card._tab = "schedules";
  await card._loadSchedule();
  assert.match(card.shadowRoot.innerHTML, /24:00/);
  await card._saveSchedule();
  const update = calls.find((call) => call.type === "schedule/update");
  assert.equal(update.monday[0].to, "24:00:00");
  assert.equal(update.monday[0].data.preset, "warm");

  await card._loadSchedule();
  current = { ...current, name: "Changed elsewhere" };
  await assert.rejects(() => card._saveSchedule(), /changed elsewhere/);
  assert.equal(calls.filter((call) => call.type === "schedule/update").length, 1);
});

test("invalid or overlapping schedule blocks cannot be saved", async () => {
  const card = makeCard();
  card._schedule = { id: "test", name: "Test", monday: [
    { from: "06:00:00", to: "10:00:00" },
    { from: "09:00:00", to: "11:00:00" },
  ] };
  await assert.rejects(() => card._saveSchedule(), /cannot overlap/);
});

test("schedule sliders and touch buttons edit times without losing block data", async () => {
  const card = makeCard();
  card._tab = "schedules";
  card._schedule = { id: "test", name: "Test", monday: [
    { from: "06:12:34", to: "23:59:59", data: { preset: "warm" } },
  ] };
  const original = JSON.parse(JSON.stringify(card._schedule)), messages = [];
  card._scheduleSnapshot = JSON.stringify(original);
  card._hass.callWS = async (message) => {
    messages.push(message);
    if (message.type === "schedule/list") return [original];
    return {};
  };
  await click(card, { action: "schedule-day", day: "monday" });
  card._render();
  assert.match(card.shadowRoot.innerHTML, /type="range" min="0" max="1435" step="5" value="370"/);
  assert.match(card.shadowRoot.innerHTML, /aria-valuetext="06:10"/);
  assert.match(card.shadowRoot.innerHTML, /value="06:12"/);
  assert.match(card.shadowRoot.innerHTML, /aria-label="monday period 1 start 5 minutes earlier"/);
  assert.equal(card._schedule.monday[0].from, "06:12:34");
  let accessible, rendered = false;
  const text = {};
  const slider = {
    dataset: { scheduleSlider: "", day: "monday", index: "0", field: "from" },
    value: "405", setAttribute: (_key, value) => { accessible = value; },
    closest: () => ({ querySelector: () => text }),
  };
  card._render = () => { rendered = true; };
  card._setupInput({ target: slider });
  assert.equal(rendered, false);
  assert.equal(card._schedule.monday[0].from, "06:45:00");
  assert.equal(text.value, "06:45");
  assert.equal(accessible, "06:45");
  card._change({ target: slider });
  let sliderLabel;
  const typedSlider = { max: "1435", setAttribute: (_key, value) => { sliderLabel = value; } };
  card._change({ target: {
    dataset: { day: "monday", index: "0", field: "from" }, value: "06:47",
    closest: () => ({ querySelector: () => typedSlider }),
  } });
  assert.equal(card._schedule.monday[0].from, "06:47:00");
  assert.equal(typedSlider.value, "405");
  assert.equal(sliderLabel, "06:45");
  card._setupInput({ target: slider });
  await click(card, { action: "schedule-adjust", day: "monday", index: "0", field: "from", delta: "-5" });
  assert.equal(card._schedule.monday[0].from, "06:40:00");
  card._schedule.monday[0].from = "00:02:00";
  await click(card, { action: "schedule-adjust", day: "monday", index: "0", field: "from", delta: "-5" });
  assert.equal(card._schedule.monday[0].from, "00:00:00");
  await click(card, { action: "schedule-adjust", day: "monday", index: "0", field: "to", delta: "5" });
  assert.equal(card._schedule.monday[0].to, "24:00:00");
  assert.equal(card._schedule.monday[0].data.preset, "warm");
  await card._saveSchedule();
  const saved = messages.find((message) => message.type === "schedule/update");
  assert.equal(saved.monday[0].from, "00:00:00");
  assert.equal(saved.monday[0].to, "24:00:00");
  assert.equal(saved.monday[0].data.preset, "warm");
});

test("schedule accordion opens one day at a time without discarding changes", async () => {
  const card = makeCard();
  card._tab = "schedules";
  card._schedule = { monday: [{ from: "06:12:34", to: "09:00:00", data: { preset: "warm" } }], tuesday: [] };
  card._render();
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-schedule-slider/);
  await click(card, { action: "schedule-day", day: "monday" });
  assert.match(card.shadowRoot.innerHTML, /data-day="monday" aria-expanded="true"/);
  assert.match(card.shadowRoot.innerHTML, /data-schedule-slider data-day="monday"/);
  assert.equal(card._schedule.monday[0].from, "06:12:34");
  await click(card, { action: "schedule-adjust", day: "monday", index: "0", field: "from", delta: "5" });
  await click(card, { action: "schedule-day", day: "tuesday" });
  assert.match(card.shadowRoot.innerHTML, /data-day="monday" aria-expanded="false"/);
  assert.match(card.shadowRoot.innerHTML, /data-day="tuesday" aria-expanded="true"/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-schedule-slider data-day="monday"/);
  assert.equal(card._schedule.monday[0].from, "06:17:00");
  assert.equal(card._schedule.monday[0].data.preset, "warm");
  await click(card, { action: "add-block", day: "tuesday" });
  assert.match(card.shadowRoot.innerHTML, /data-schedule-slider data-day="tuesday"/);
  await click(card, { action: "schedule-day", day: "tuesday" });
  assert.doesNotMatch(card.shadowRoot.innerHTML, /aria-expanded="true"/);
  assert.equal(card._schedule.tuesday[0].from, "09:00:00");
});

test("schedule cancel discards the draft without calling Home Assistant", async () => {
  const card = makeCard(), calls = [];
  card._tab = "schedules";
  card._hass.callWS = async (message) => { calls.push(message); };
  card._schedule = { id: "test", monday: [{ from: "06:00:00", to: "09:00:00" }] };
  card._scheduleSnapshot = JSON.stringify(card._schedule);
  card._schedule.monday[0].from = "07:00:00";
  card._scheduleDay = "monday";
  card._error = "Invalid schedule";
  card._render();
  assert.match(card.shadowRoot.innerHTML, /data-action="cancel-schedule"[^>]*>Cancel changes<\/button><button class="primary" data-action="save-schedule"/);
  await click(card, { action: "cancel-schedule" });
  assert.equal(card._schedule, null);
  assert.equal(card._scheduleDay, null);
  assert.equal(card._error, "");
  assert.equal(card._tab, "schedules");
  assert.deepEqual(calls, []);
  assert.match(card.shadowRoot.innerHTML, /data-action="load-schedule"/);
});

test("leaving a dirty schedule uses an in-card confirmation and keeps or discards edits", async () => {
  const oldConfirm = context.confirm;
  context.confirm = () => { throw new Error("Schedule navigation must not use a browser prompt"); };
  try {
    for (const destination of [
      { action: "tab", tab: "home" },
      { action: "schedule-kind", kind: "ac" },
      { action: "setup-open" },
    ]) {
      const card = makeCard();
      card._tab = "schedules";
      card._schedule = { id: "test", monday: [{ from: "06:00:00", to: "09:00:00" }] };
      card._scheduleSnapshot = JSON.stringify(card._schedule);
      card._schedule.monday[0].from = "07:00:00";
      let opened = false;
      card._openSetup = async () => { opened = true; };
      await click(card, { action: "tab", tab: "schedules" });
      await click(card, { action: "schedule-kind", kind: "heating" });
      assert.equal(card._schedule.monday[0].from, "07:00:00");
      await click(card, destination);
      assert.match(card.shadowRoot.innerHTML, /role="dialog" aria-modal="true"[^>]*aria-labelledby="schedule-confirm-title"/);
      assert.equal(card._tab, "schedules");
      assert.equal(card._scheduleKind, "heating");
      assert.equal(opened, false);
      await click(card, { action: "schedule-keep-editing" });
      assert.equal(card._schedule.monday[0].from, "07:00:00");
      assert.equal(card._scheduleExit, null);
      await click(card, destination);
      await click(card, { action: "schedule-discard-leave" });
      assert.equal(card._schedule, null);
      if (destination.action === "tab") assert.equal(card._tab, "home");
      if (destination.action === "schedule-kind") assert.equal(card._scheduleKind, "ac");
      if (destination.action === "setup-open") assert.equal(opened, true);
    }
    const unchanged = makeCard();
    unchanged._tab = "schedules";
    unchanged._schedule = { id: "test", monday: [] };
    unchanged._scheduleSnapshot = JSON.stringify(unchanged._schedule);
    await click(unchanged, { action: "tab", tab: "home" });
    assert.equal(unchanged._tab, "home");
    assert.equal(unchanged._scheduleExit, null);
  } finally {
    context.confirm = oldConfirm;
  }
});

test("weekly current-time marker uses Home Assistant's time zone and updates without rerendering edits", () => {
  const card = makeCard();
  const RealDate = Date;
  let time = RealDate.parse("2026-01-03T23:30:00Z");
  context.Date = class extends RealDate {
    static now() { return time; }
  };
  card._hass.config = { time_zone: "Europe/London" };
  try {
    assert.match(card._scheduleView(), /week-now-marker" style="left:97\.91666666666666%"/);
    assert.match(card._scheduleView(), /Now · Sat 23:30/);
    assert.match(card._scheduleView(), /data-weekday="saturday" aria-current="date"/);
    assert.equal((card._scheduleView().match(/aria-current="date"/g) || []).length, 1);
    const marker = { style: {} }, label = { textContent: "" };
    const days = ["saturday", "sunday"].map((weekday) => ({
      dataset: { weekday }, attributes: {},
      setAttribute(name, value) { this.attributes[name] = value; },
    }));
    card.shadowRoot.querySelector = (selector) => selector === ".week-now-marker" ? marker : label;
    card.shadowRoot.querySelectorAll = () => days;
    card._schedule = { monday: [{ from: "06:00:00", to: "07:00:00" }] };
    card._render = () => { throw new Error("Editing should not be rerendered"); };
    time = RealDate.parse("2026-01-04T00:00:00Z");
    card._updateScheduleNow();
    assert.equal(marker.style.left, "0%");
    assert.equal(label.textContent, "Now · Sun 00:00");
    assert.equal(days[0].attributes["aria-current"], "false");
    assert.equal(days[1].attributes["aria-current"], "date");
    assert.equal(card._schedule.monday[0].from, "06:00:00");
    card._hass.config.time_zone = "America/New_York";
    card._updateScheduleNow();
    assert.equal(marker.style.left, `${19 / 24 * 100}%`);
    assert.equal(label.textContent, "Now · Sat 19:00");
    assert.equal(days[0].attributes["aria-current"], "date");
    assert.equal(days[1].attributes["aria-current"], "false");
  } finally {
    delete context.Date;
  }
});

test("activity uses attribute-update timestamps and marks unavailable states as unknown", () => {
  const card = makeCard();
  const now = Date.now();
  card._historyWindow = { start: now - 12 * 3600000, end: now };
  card._history["climate.test"] = [
    { state: "heat", last_changed: new Date(now - 7200000).toISOString(), last_updated: new Date(now - 7200000).toISOString(), attributes: { hvac_action: "heating" } },
    { state: "heat", last_changed: new Date(now - 7200000).toISOString(), last_updated: new Date(now - 3600000).toISOString(), attributes: { hvac_action: "idle" } },
    { state: "unavailable", last_updated: new Date(now - 1800000).toISOString(), attributes: { hvac_action: "heating" } },
  ];
  const html = card._activity("climate.test", "Test");
  assert.match(html, /segment hot/);
  assert.match(html, /segment idle/);
  assert.match(html, /segment unknown/);
});

test("history automatically requests a 12-hour window for all equipment and helpers", async () => {
  const card = makeCard();
  let url;
  card._hass.callApi = async (_method, path) => {
    url = path;
    return [[{ entity_id: "climate.b1_radiator", state: "heat", attributes: {}, last_updated: new Date().toISOString() }]];
  };
  await card._refreshHistory();
  const query = new URLSearchParams(url.split("?")[1]);
  const ids = query.get("filter_entity_id").split(",");
  assert.ok(ids.includes("climate.utility_boiler_boiler_control"));
  assert.ok(ids.includes("climate.aircon_loft"));
  assert.ok(ids.includes("input_number.home_climate_target_temp_b1"));
  assert.equal(card._historyWindow.end - card._historyWindow.start, 12 * 3600000);
  assert.equal(card._history["climate.b1_radiator"].length, 1);
});

test("temperature chart shows target and room data without bridging missing readings", () => {
  const card = makeCard();
  const now = Date.now();
  card._historyWindow = { start: now - 12 * 3600000, end: now };
  card._history["sensor.test"] = [
    { state: "19", last_updated: new Date(now - 10 * 3600000).toISOString() },
    { state: "unavailable", last_updated: new Date(now - 8 * 3600000).toISOString() },
    { state: "21", last_updated: new Date(now - 6 * 3600000).toISOString() },
  ];
  card._history["input_number.test"] = [{ state: "22", last_updated: new Date(now - 12 * 3600000).toISOString() }];
  const html = card._chart({ sensor: "sensor.test", heat_target: "input_number.test" });
  const roomPath = html.match(/class="room-line" d="([^"]+)"/)[1];
  assert.equal((roomPath.match(/M/g) || []).length, 2);
  assert.match(html, /Heat target/);
  assert.doesNotMatch(html, /NaN/);
});

test("temperature chart connects readings, retains target steps and labels Home Assistant time", () => {
  const card = makeCard();
  const start = Date.parse("2026-01-01T00:00:00Z");
  card._hass.config = { time_zone: "Europe/London" };
  card._historyWindow = { start, end: start + 12 * 3600000 };
  card._history["sensor.test"] = [
    { state: "19", last_updated: new Date(start).toISOString() },
    { state: "21", last_updated: new Date(start + 3600000).toISOString() },
  ];
  card._history["input_number.test"] = [
    { state: "20", last_updated: new Date(start).toISOString() },
    { state: "22", last_updated: new Date(start + 3600000).toISOString() },
  ];
  const html = card._chart({ sensor: "sensor.test", heat_target: "input_number.test" });
  assert.match(html.match(/class="room-line" d="([^"]+)"/)[1], /C/);
  assert.match(html.match(/class="heat-line" d="([^"]+)"/)[1], /H.*V/);
  assert.match(html, /aria-label="Times in Europe\/London"><span>00:00<\/span><span>03:00<\/span><span>06:00<\/span><span>09:00<\/span><span>12:00<\/span>/);
});

test("recent comfort shades observed area extremes and shows current target guides", () => {
  const card = makeCard();
  const start = Date.parse("2026-01-01T00:00:00Z");
  card._historyWindow = { start, end: start + 12 * 3600000 };
  const point = (state, hour) => ({ state, last_updated: new Date(start + hour * 3600000).toISOString() });
  card._history["sensor.test"] = [point("9", -4), point("18", -1), point("21", 6), point("unavailable", 8), point("19", 10)];
  card._history["input_number.heat"] = [point("20", 0)];
  card._hass.states = {
    "input_number.heat": { state: "24", attributes: {} },
    "input_number.ac": { state: "22", attributes: {} },
  };
  const room = { sensor: "sensor.test", heat_target: "input_number.heat", ac_target: "input_number.ac" };
  const html = card._chart(room, { comfort: true });
  assert.match(html, /12h low 18\.0°/);
  assert.match(html, /12h high 21\.0°/);
  assert.match(html, /class="comfort-range"/);
  assert.match(html, /Heat now 24\.0°/);
  assert.match(html, /AC now 22\.0°/);
  assert.match(html, /current-target-guide current-heat-target/);
  assert.match(html, /current-target-guide current-ac-target/);
  assert.match(html, /class="heat-line" d=/);
  assert.match(html, /not past settings/);
  const history = card._chart(room);
  assert.doesNotMatch(history, /comfort-range|current-target-guide/);
  card._historyWindow = null;
  assert.match(card._chart(room, { comfort: true }), /Heat now 24\.0°/);
});

test("home and areas tiles show the same equipment icons, names and temperatures", async () => {
  const card = makeCard();
  card._config.rooms = [
    { name: "Bedroom <1>", radiator: "climate.radiator", running: "sensor.running", ac: "climate.ac", sensor: "sensor.room", heat_boost: "timer.heat" },
    { name: "Radiator only", radiator: "climate.off" },
    { name: "AC only", ac: "climate.unavailable" },
    { name: "Missing running state", radiator: "climate.radiator", running: "sensor.missing" },
    { name: "Heating", radiator: "climate.heating" },
  ];
  card._hass.states = {
    "climate.radiator": { state: "heat", attributes: { hvac_action: "heating" } },
    "sensor.running": { state: "idle", attributes: {} },
    "climate.ac": { state: "cool", attributes: { hvac_action: "cooling" } },
    "climate.off": { state: "off", attributes: { hvac_action: "heating" } },
    "climate.unavailable": { state: "unavailable", attributes: { hvac_action: "cooling" } },
    "climate.heating": { state: "heat", attributes: { hvac_action: "heating" } },
    "sensor.room": { state: "21.1", attributes: {} },
    "timer.heat": { state: "active", attributes: {} },
  };
  const tiles = [...card._homeView().matchAll(/<button class="home-area [\s\S]*?<\/button>/g)].map((match) => match[0]);
  assert.equal(tiles.length, 5);
  assert.match(tiles[0], /class="home-area-heading"><span class="home-area-name"><b>Bedroom &lt;1&gt;<\/b><small>Radiator · AC<\/small><\/span><strong>21\.1°<\/strong>/);
  assert.match(tiles[0], /home-equipment--idle" role="img" aria-label="Radiator: Idle ·/);
  assert.match(tiles[0], /home-equipment--cool" role="img" aria-label="Air conditioner: Cooling ·/);
  assert.match(tiles[1], /home-equipment--off" role="img" aria-label="Radiator: Off ·/);
  assert.doesNotMatch(tiles[1], /aria-label="Air conditioner:/);
  assert.match(tiles[2], /home-equipment--unknown" role="img" aria-label="Air conditioner: Unknown ·/);
  assert.doesNotMatch(tiles[2], /aria-label="Radiator:/);
  assert.match(tiles[3], /home-equipment--unknown" role="img" aria-label="Radiator: Unknown ·/);
  assert.match(tiles[4], /home-equipment--heat" role="img" aria-label="Radiator: Heating ·/);
  for (const tile of tiles) {
    assert.doesNotMatch(tile, /home-arrow|↗/);
    assert.match(tile, /data-action="open-room"/);
    assert.match(tile, /<svg [^>]*aria-hidden="true"/);
  }
  const rooms = [...card._roomsView().matchAll(/<button class="home-area room [\s\S]*?<\/button>/g)].map((match) => match[0]);
  assert.equal(rooms.length, tiles.length);
  for (let index = 0; index < rooms.length; index++) {
    const shared = /<span class="home-area-heading">[\s\S]*?<\/strong><\/span>/;
    assert.equal(rooms[index].match(shared)[0], tiles[index].match(shared)[0]);
    assert.equal(rooms[index].match(/home-equipment--\w+/g)?.join(), tiles[index].match(/home-equipment--\w+/g)?.join());
    assert.match(rooms[index], new RegExp(`data-action="room" data-index="${index}" aria-pressed="${index === 0}"`));
  }
  assert.match(rooms[0], /Boost/);
  assert.match(rooms[0], /class="home-area room selected /);
  await click(card, { action: "room", index: "2" });
  assert.equal(card._room, 2);
  assert.match(card._roomsView(), /data-action="room" data-index="2" aria-pressed="true"/);
});

test("home equipment LEDs distinguish scheduled control, overrides, boosts and live pauses per device", () => {
  const card = makeCard();
  const room = {
    name: "Study", radiator: "climate.rad", ac: "climate.ac",
    heat_boost: "timer.heat", ac_boost: "timer.ac", override: "input_boolean.override",
  };
  card._config.rooms = [room];
  for (const [id, state] of [
    ["climate.rad", "heat"], ["climate.ac", "heat"], ["timer.heat", "idle"],
    ["timer.ac", "idle"], ["input_boolean.override", "off"],
    [card._config.heating_schedule, "on"], [card._config.ac_schedule, "off"],
  ]) card._hass.states[id] = { state, attributes: {} };
  card._controlOverrides = {
    "climate.rad": { manual: false, paused: false }, "climate.ac": { manual: false, paused: false },
  };
  for (const kind of ["radiator", "ac"]) {
    assert.match(card._homeEquipment(room, kind, true), /home-control-led--scheduled/);
    assert.match(card._homeEquipment(room, kind, true), /Scheduled control/);
  }
  card._hass.states["input_boolean.override"].state = "on";
  assert.match(card._homeEquipment(room, "ac", true), /Manual override/);
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--manual/);
  assert.match(card._homeEquipment(room, "radiator", true), /home-control-led--scheduled/);
  card._hass.states["input_boolean.override"].state = "off";
  card._hass.states["timer.heat"].state = "active";
  assert.match(card._homeEquipment(room, "radiator", true), /home-control-led--manual/);
  assert.match(card._homeEquipment(room, "radiator", true), /Boost active/);
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--scheduled/);
  card._hass.states["timer.heat"].state = "idle";
  card._controlOverrides["climate.rad"].paused = true;
  assert.match(card._homeEquipment(room, "radiator", true), /Schedule paused/);
  assert.match(card._homeEquipment(room, "radiator", true), /home-control-led--manual/);
  card._controlOverrides["climate.ac"].manual = true;
  assert.match(card._homeEquipment(room, "ac", true), /Manual mode/);
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--manual/);
  const homeIcons = card._areaTile(room, 0).match(/<span class="home-equipment [\s\S]*?<\/svg><\/span>/g);
  const areaIcons = card._areaTile(room, 0, true).match(/<span class="home-equipment [\s\S]*?<\/svg><\/span>/g);
  assert.deepEqual(areaIcons, homeIcons);
  assert.match(card._roomsView(), /home-control-led--manual/);
  card._controlOverrides["climate.rad"].paused = false;
  card._controlOverrides["climate.ac"].manual = false;
  delete card._controlOverrides["climate.ac"];
  const area = card._roomsView();
  assert.match(area, /Radiator: Heating · Scheduled control/);
  assert.match(area, /home-control-led--scheduled/);
  assert.match(area, /Air conditioner: Heating · Control status unavailable; check the companion integration/);
  assert.match(area, /home-control-led--unknown/);
});

test("home control LEDs do not claim scheduled control when status or helpers are unavailable", () => {
  const card = makeCard();
  const room = { ac: "climate.ac", override: "input_boolean.override" };
  card._hass.states["climate.ac"] = { state: "heat", attributes: {} };
  card._hass.states["input_boolean.override"] = { state: "off", attributes: {} };
  card._hass.states[card._config.ac_schedule] = { state: "on", attributes: {} };
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--unknown/);
  assert.match(card._homeEquipment(room, "ac", true), /check the companion integration/);
  card._controlOverrides = { "climate.ac": { paused: false, manual: false } };
  card._hass.states["input_boolean.override"].state = "unavailable";
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--unknown/);
  card._hass.states["input_boolean.override"].state = "off";
  delete card._hass.states[card._config.ac_schedule];
  assert.match(card._homeEquipment(room, "ac", true), /home-control-led--unknown/);
});

test("dashboard control flags refresh without resetting configuration and discard failures or stale flags", async () => {
  const card = makeCard();
  let result = {
    configured: true, revision: 3,
    configuration: { occupancy: "", heating_schedule: "", ac_schedule: "", boiler: "", outdoor: "", weather: "",
      systems: [], rooms: [{ name: "Study", radiator: "climate.study" }] },
    control_overrides: { "climate.study": { paused: false, manual: false } },
  };
  card._hass.callWS = async () => result;
  await card._refreshSharedConfiguration();
  const config = card._config;
  result = { ...result, control_overrides: { "climate.study": { paused: true, manual: false } } };
  await card._refreshSharedConfiguration();
  assert.equal(card._config, config);
  assert.equal(card._controlOverrides["climate.study"].paused, true);
  result = { ...result, revision: 2, control_overrides: {} };
  await card._refreshSharedConfiguration();
  assert.equal(card._controlOverrides["climate.study"].paused, true);
  card._hass.callWS = async () => { throw new Error("offline"); };
  await card._refreshSharedConfiguration();
  assert.equal(card._controlOverrides, null);
  assert.match(card._error, /offline/);
});

test("outside review alert appears only when required and opens the review", async () => {
  const card = makeCard();
  let required = false;
  card._hass.callWS = async (message) => message.type === "climate_control_center/dashboard_configuration"
    ? { configured: true, revision: 1, control_overrides: {}, review_required: required,
      configuration: { systems: [], rooms: [] } }
    : { revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: true, legacy: [] },
      control_status: { enabled: true, external_review_required: true, pending_targets: {} } };
  await card._refreshSharedConfiguration();
  card._render();
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-action="review-open"/);
  required = true;
  await card._refreshSharedConfiguration();
  assert.match(card.shadowRoot.innerHTML, /data-action="review-open"/);
  await click(card, { action: "review-open" });
  assert.equal(card._setup.tab, "control");
  assert.match(card.shadowRoot.innerHTML, /<section class="control-review"/);
});

test("notification devices can be added and removed from the control tab", async () => {
  const card = makeCard(), saves = [];
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/notifications/save") {
      saves.push(message.targets);
      return { revision: message.revision + 1, targets: message.targets };
    }
    return { revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: false, legacy: [] },
      control_status: { enabled: false },
      notifications: { revision: 0, targets: ["notify.gone"], available: [{ id: "notify.phone", name: "Phone" }] } };
  };
  await click(card, { action: "setup-open" });
  card._setup.tab = "control";
  card._render();
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.indexOf("setup-toggle-notifications") < html.indexOf("Equipment control"));
  assert.match(html, /notify\.gone · Unavailable/);
  card.shadowRoot.querySelector = () => ({ value: "notify.phone" });
  await click(card, { action: "notification-add" });
  await click(card, { action: "notification-remove", id: "notify.gone" });
  assert.deepEqual(JSON.parse(JSON.stringify(saves)), [["notify.gone", "notify.phone"], ["notify.phone"]]);
});

test("notification category selections save immediately and failures leave saved settings unchanged", async () => {
  const card = makeCard(), saves = [];
  let fail = false;
  card._hass.callWS = async (message) => {
    if (message.type === "climate_control_center/notifications/save") {
      saves.push(JSON.parse(JSON.stringify(message)));
      if (fail) throw new Error("Save failed");
      return { revision: message.revision + 1, targets: message.targets, categories: message.categories };
    }
    return {
      revision: 1, configuration: { systems: [], rooms: [] }, handover: { active: false, legacy: [] },
      control_status: { enabled: false },
      notifications: { revision: 0, targets: ["notify.phone"], categories: ["outside_review"], available: [] },
    };
  };
  await click(card, { action: "setup-open" });
  card._setup.tab = "control";
  card._render();
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="outside_review" checked/);
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="radiator_recovery"\s+>/);
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="ac_unavailable"\s+>/);
  card._change({ target: { dataset: { notificationCategory: "radiator_recovery" }, checked: true } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(saves[0].categories, ["outside_review", "radiator_recovery"]);
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="radiator_recovery" checked/);
  card._change({ target: { dataset: { notificationCategory: "ac_unavailable" }, checked: true } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(saves[1].categories, ["outside_review", "radiator_recovery", "ac_unavailable"]);
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="ac_unavailable" checked/);
  fail = true;
  card._change({ target: { dataset: { notificationCategory: "outside_review" }, checked: false } });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.match(card.shadowRoot.innerHTML, /Save failed/);
  assert.match(card.shadowRoot.innerHTML, /data-notification-category="outside_review" checked/);
});

test("the dashboard clock also refreshes live control indicators", () => {
  const card = makeCard(), timers = [];
  const originalInterval = context.setInterval;
  let refreshes = 0, sceneUpdates = 0;
  context.setInterval = (callback, interval) => { timers.push({ callback, interval }); return timers.length; };
  card.isConnected = true;
  card._resolveAreaPictures = () => {};
  card._refreshSchedules = () => {};
  card._refreshHistory = () => {};
  card._refreshSharedConfiguration = () => { refreshes++; };
  card._updateHomeScene = () => { sceneUpdates++; };
  try {
    card._startData();
    const before = refreshes;
    timers.find((timer) => timer.interval === 30000).callback();
    assert.equal(refreshes, before + 1);
    assert.equal(sceneUpdates, 1);
  } finally {
    context.setInterval = originalInterval;
    card.disconnectedCallback();
  }
});

test("home area pictures match Home Assistant areas and refresh on registry changes", () => {
  const card = makeCard();
  card._config.rooms = [
    { name: "Study" },
    { name: "Guest", area_id: "bedroom" },
    { name: "No photo" },
  ];
  card._hass.areas = {
    study: { area_id: "study", name: "study", picture: "/local/study.jpg" },
    bedroom: { area_id: "bedroom", name: "Bedroom", picture: "/local/bedroom.jpg" },
  };
  card._hass.hassUrl = (path) => `https://ha.example${path}`;
  const html = card._homeView();
  assert.match(html, /src="https:\/\/ha\.example\/local\/study\.jpg"/);
  assert.match(html, /src="https:\/\/ha\.example\/local\/bedroom\.jpg"/);
  assert.equal((html.match(/class="area-picture"/g) || []).length, 2);
  assert.equal((card._roomsView().match(/class="area-picture"/g) || []).length, 2);

  const renders = [];
  card._render = () => renders.push(true);
  card._areaRegistryKey = JSON.stringify(Object.values(card._hass.areas).map((area) => [area.area_id, area.name, area.picture]));
  card.hass = { ...card._hass, areas: { ...card._hass.areas, study: { ...card._hass.areas.study, picture: "/local/new.jpg" } } };
  assert.equal(renders.length, 1);
});

test("media-source area pictures resolve once and show resolution failures", async () => {
  const card = makeCard();
  const picture = "media-source://image_upload/study";
  card._config.rooms = [{ name: "Study" }];
  card._hass.areas = { study: { area_id: "study", name: "Study", picture } };
  const calls = [];
  card._hass.callWS = async (message) => { calls.push(message); return { url: "/api/image/serve/study" }; };
  card._resolveAreaPictures();
  card._resolveAreaPictures();
  await new Promise(setImmediate);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].type, "media_source/resolve_media");
  assert.equal(card._areaPicture(card._config.rooms[0]).url, "/api/image/serve/study");
  let renders = 0;
  card.isConnected = true;
  card._tab = "rooms";
  card._render = () => renders++;
  await card._loadAreaPicture(picture);
  assert.equal(renders, 1);
  card._hass.callWS = async () => { throw new Error("Permission denied"); };
  await card._loadAreaPicture(picture);
  assert.match(card._homeView(), /Image unavailable/);
  assert.match(card._homeView(), /Permission denied/);
  assert.match(card._roomsView(), /Image unavailable/);
});

test("chart colour follows enabled devices and the highest enabled target over time", () => {
  const card = makeCard();
  const start = Date.parse("2026-01-01T00:00:00Z");
  card._historyWindow = { start, end: start + 12 * 3600000 };
  const point = (state, hour) => ({ state, attributes: { hvac_action: "idle" }, last_updated: new Date(start + hour * 3600000).toISOString() });
  card._history["sensor.test"] = [point("20", 0)];
  card._history["input_number.heat"] = [point("21", 0), point("22.5", 7), point("unavailable", 11)];
  card._history["input_number.ac"] = [point("22", 0)];
  card._history["climate.heat"] = [point("heat", 0), point("off", 4), point("heat", 10)];
  card._history["climate.ac"] = [point("off", 0), point("cool", 2), point("off", 6), point("cool", 8)];
  const room = { sensor: "sensor.test", radiator: "climate.heat", heat_target: "input_number.heat", ac: "climate.ac", ac_target: "input_number.ac" };
  const html = card._chart(room);
  const stops = [...html.matchAll(/<stop offset="([\d.]+)%" stop-color="([^"]+)"/g)]
    .map((match) => ({ offset: Number(match[1]), color: match[2] }));
  const colorAt = (hour) => stops.filter((stop) => Math.abs(stop.offset - hour / 12 * 100) < 0.00001).at(-1).color;
  assert.equal(colorAt(0), "rgb(192,99,68)");
  assert.equal(colorAt(2), "rgb(201,128,88)");
  assert.equal(colorAt(4), "rgb(201,128,88)");
  assert.equal(colorAt(6), "#9d9690");
  assert.equal(colorAt(8), "rgb(201,128,88)");
  assert.equal(colorAt(10), "rgb(205,143,97)");
  assert.equal(colorAt(11), "#9d9690");
  assert.match(html, /class="heat-line" d=/);
  assert.match(html, /class="ac-line" d=/);
  assert.equal((html.match(/style="top:\d+%"/g) || []).length, 5);
  assert.match(html, /enabled target \(highest if both\)/);

  const acOnly = card._chart({ sensor: "sensor.test", ac: "climate.ac", ac_target: "input_number.ac" });
  assert.match(acOnly, /stop-color="rgb\(201,128,88\)"/);
  const missingMode = card._chart({ ...room, radiator: "climate.missing" });
  assert.doesNotMatch(missingMode, /stop-color="rgb\(/);
  card._history["input_number.heat"] = [point("unavailable", 0)];
  const missingInactiveTarget = card._chart(room);
  assert.match(missingInactiveTarget, /stop-color="rgb\(201,128,88\)"/);
});

test("house flows distinguish active, idle and unknown using paired temperature targets", () => {
  const card = makeCard();
  card._config.rooms = [{ name: "Study", radiator: "climate.heat", heat_target: "input_number.heat", ac: "climate.ac", ac_target: "input_number.ac", sensor: "sensor.study" }];
  card._hass.states = {
    "climate.heat": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.ac": { state: "cool", attributes: { hvac_action: "idle" } },
    "climate.utility_boiler_boiler_control": { state: "heat", attributes: {} },
    "input_number.heat": { state: "20", attributes: {} },
    "input_number.ac": { state: "23", attributes: {} },
    "sensor.study": { state: "20", attributes: {} },
  };
  const html = card._homeView();
  assert.match(html, /class="flow-line active" style="--flow-color:rgb\(184,70,49\)"/);
  assert.match(html, /class="flow-line idle" style="--flow-color:#9d9690"/);
  assert.match(html, /class="flow-line unknown" style="--flow-color:#9d9690"/);
  assert.match(html, /0 active · 1 idle · 1 configured/);
  assert.match(html, /Avg 20\.0° \/ target 20\.0° · 1 area/);
  card._hass.states["climate.ac"].attributes.hvac_action = "off";
  assert.match(card._homeView(), /0 active · 0 idle · 1 configured/);
  card._hass.states["climate.ac"].attributes.hvac_action = "idle";
  card._hass.states["input_number.heat"].state = "unavailable";
  assert.match(card._homeView(), /class="flow-line active" style="--flow-color:#9d9690"/);
});

test("house flow boxes count reported heating actions without counting idle, cooling or duplicate units", () => {
  const card = makeCard();
  card._config.rooms = [
    { name: "One", radiator: "climate.heat", ac: "climate.ac_heat" },
    { name: "Two", radiator: "climate.heat", ac: "climate.ac_cool" },
    { name: "Three", radiator: "climate.idle", ac: "climate.unknown" },
  ];
  card._hass.states = {
    "climate.heat": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.idle": { state: "heat", attributes: { hvac_action: "idle" } },
    "climate.ac_heat": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.ac_cool": { state: "cool", attributes: { hvac_action: "cooling" } },
    "climate.unknown": { state: "unavailable", attributes: { hvac_action: "heating" } },
  };
  let html = card._homeView();
  assert.equal((html.match(/class="flow-count"/g) || []).length, 3);
  assert.match(html, /class="flow-count-value">1 heating now/);
  assert.match(html, /class="flow-count-value">1\+ heating now/);
  assert.match(html, /2 active · 0 idle · 3 configured · 1 unknown · 1 heating now/);
  card._hass.states["climate.heat"].attributes.hvac_action = "idle";
  card._hass.states["climate.ac_heat"].attributes.hvac_action = "idle";
  html = card._homeView();
  assert.equal((html.match(/class="flow-count"/g) || []).length, 3);
  assert.match(html, /class="flow-count-value">0 heating now/);
  assert.match(html, /AIR CONDITIONING[\s\S]*?class="flow-count-value">Unknown/);
  card._hass.states["climate.ac_cool"].attributes.hvac_action = "idle";
  assert.equal((card._homeView().match(/class="flow-count"/g) || []).length, 3);
});

test("active house flow bubbles use equipment icons including the boiler", () => {
  const card = makeCard();
  card._config.rooms = [{ name: "Study", radiator: "climate.rad", ac: "climate.ac" }];
  card._config.boiler = "climate.boiler";
  card._hass.states = {
    "climate.rad": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.ac": { state: "cool", attributes: { hvac_action: "cooling" } },
    "climate.boiler": { state: "heat", attributes: { hvac_action: "heating" } },
  };
  const html = card._homeView();
  const bubbles = [...html.matchAll(/<g class="flow-count">([\s\S]*?)<\/g><text[\s\S]*?<\/g>/g)].map((match) => match[0]);
  assert.equal(bubbles.length, 3);
  for (const [index, kind] of ["radiator", "ac", "boiler"].entries()) {
    assert.ok(bubbles[index].includes(card._equipmentIconShape(kind)));
  }
  assert.match(bubbles[1], /0 heating now/);
  assert.match(bubbles[2], /BOILER[\s\S]*Heating now/);
  card._hass.states["climate.boiler"].attributes.hvac_action = "idle";
  const idle = card._homeView();
  assert.equal((idle.match(/class="flow-count"/g) || []).length, 3);
  assert.match(idle, /BOILER[\s\S]*class="flow-count-value">Idle/);
  card._hass.states["climate.boiler"] = { state: "off", attributes: {} };
  assert.match(card._homeView(), /BOILER[\s\S]*class="flow-count-value">Off/);
  card._hass.states["climate.boiler"] = { state: "unavailable", attributes: {} };
  assert.match(card._homeView(), /BOILER[\s\S]*class="flow-count-value">Unknown/);
  card._config.rooms = [];
  card._config.boiler = "";
  const missing = card._homeView();
  assert.equal((missing.match(/class="flow-count-value">Not configured/g) || []).length, 3);
});

test("home overview reports unavailable equipment and opens the selected area", async () => {
  const card = makeCard();
  card._config.rooms = [
    { name: "Study", radiator: "climate.heat", sensor: "sensor.study" },
    { name: "Bedroom", radiator: "climate.unknown", ac: "climate.ac", sensor: "sensor.bedroom" },
  ];
  card._hass.states = {
    "climate.heat": { state: "heat", attributes: { hvac_action: "heating" } },
    "climate.unknown": { state: "unavailable", attributes: { hvac_action: "heating" } },
    "climate.ac": { state: "cool", attributes: { hvac_action: "cooling" } },
    "sensor.study": { state: "20", attributes: {} },
    "sensor.bedroom": { state: "unavailable", attributes: {} },
  };
  assert.equal(card._tab, "home");
  const html = card._homeView();
  assert.match(html, /1 heating · 0 idle · 2 configured · 1 unknown/);
  assert.match(html, /1 active · 0 idle · 1 configured/);
  assert.match(html, /20\.0°/);
  assert.match(html, /1 of 2 areas reporting/);
  await click(card, { action: "open-room", index: "1" });
  assert.equal(card._room, 1);
  assert.equal(card._tab, "rooms");
});

test("schedule outlook handles midnight in the Home Assistant time zone", () => {
  const card = makeCard();
  const RealDate = Date;
  context.Date = class extends RealDate {
    static now() { return RealDate.parse("2026-01-03T23:30:00Z"); }
  };
  card._hass.config = { time_zone: "UTC" };
  card._schedules.heating = {
    saturday: [{ from: "23:00:00", to: "24:00:00" }],
    sunday: [{ from: "00:00:00", to: "03:00:00" }],
  };
  try {
    const markup = card._scheduleOutlook("heating");
    const width = Number(markup.match(/width:([\d.]+)%/)[1]);
    assert.ok(Math.abs(width - 210 / 720 * 100) < 0.0001);
  } finally {
    delete context.Date;
  }
});

test("schedule outlook includes both occurrences of a repeated DST hour", () => {
  const card = makeCard();
  const RealDate = Date;
  context.Date = class extends RealDate {
    static now() { return RealDate.parse("2026-11-01T05:00:00Z"); }
  };
  card._hass.config = { time_zone: "America/New_York" };
  card._schedules.heating = { sunday: [{ from: "01:15:00", to: "01:30:00" }] };
  try {
    const markup = card._scheduleOutlook("heating");
    assert.equal((markup.match(/class="hot"/g) || []).length, 2);
  } finally {
    delete context.Date;
  }
});

test("schedule fetch reports one failure without hiding the other schedule", async () => {
  const card = makeCard();
  card._hass.callWS = async (message) => {
    if (message.target.entity_id === card._config.ac_schedule) throw new Error("Permission denied");
    return { response: { [message.target.entity_id]: { monday: [{ from: "06:00:00", to: "08:00:00" }] } } };
  };
  await card._refreshSchedules();
  assert.equal(card._schedules.heating.monday.length, 1);
  assert.match(card._scheduleErrors.ac, /Permission denied/);
  assert.match(card._weekOverview(), /Unavailable/);
});

test("unrelated Home Assistant updates do not rebuild the card", () => {
  const card = makeCard();
  const renders = [];
  card._render = (...args) => renders.push(args);
  const original = card._hass;
  card.hass = { ...original, states: { ...original.states, "sensor.unrelated": { state: "1" } } };
  assert.equal(renders.length, 0);

  card.hass = { ...card._hass, states: { ...card._hass.states, "sensor.b1_sensor_temperature": { state: "21" } } };
  assert.equal(renders.length, 1);
});

test("entity changes during schedule editing do not discard edits", () => {
  const card = makeCard();
  const renders = [];
  card._render = (...args) => renders.push(args);
  card._schedule = { monday: [{ from: "06:00:00", to: "07:00:00" }] };
  card.hass = { ...card._hass, states: { "sensor.b1_sensor_temperature": { state: "21" } } };
  assert.equal(renders.length, 0);
  assert.equal(card._schedule.monday[0].from, "06:00:00");
  assert.equal(card._hass.states["sensor.b1_sensor_temperature"].state, "21");
});

test("interaction redraws preserve the existing card element", async () => {
  const card = makeCard();
  const element = (name) => ({
    nodeType: 1, nodeName: name, attributes: [], childNodes: [],
    getAttribute() { return null; }, hasAttribute() { return false; },
  });
  const style = element("STYLE");
  const shell = element("HA-CARD");
  card.shadowRoot.childNodes = [style, shell];
  Object.defineProperty(card.shadowRoot, "innerHTML", {
    set() { throw new Error("The card should not be rebuilt during an interaction"); },
  });
  context.document = {
    createElement() {
      return { content: { childNodes: [element("STYLE"), element("HA-CARD")] } };
    },
  };
  try {
    await click(card, { action: "room", index: "1" });
    assert.equal(card._room, 1);
    assert.equal(card.shadowRoot.childNodes[1], shell);
  } finally {
    delete context.document;
  }
});

test("areas show connected entities without a collapsed disclosure", () => {
  const card = makeCard();
  const html = card._roomsView();
  assert.match(html, /<section class="details">/);
  assert.match(html, /data-id="sensor\.b1_sensor_temperature"/);
  assert.doesNotMatch(html, /<details/);
  assert.doesNotMatch(html, /YOUR AREA/);
});

test("preheating and defrosting AC units count as heating, not unknown", () => {
  const card = makeCard();
  const [first, second] = card._config.rooms.map((room) => room.ac);
  card._hass.states[first] = { state: "heat", attributes: { hvac_action: "preheating" } };
  card._hass.states[second] = { state: "heat", attributes: { hvac_action: "defrosting" } };

  const summary = card._equipmentSummary([first, second], ["heating"]);
  assert.equal(summary.active, 2);
  assert.equal(summary.unknown, 0);
  assert.equal(card._previewDeviceStatus(card._hass.states[first]), "heat");
});

test("history uses room names without repeating the space label", () => {
  const card = makeCard();
  const html = card._historyView();
  assert.match(html, /<h3>Bedroom 1<\/h3>/);
  assert.doesNotMatch(html, /YOUR SPACE/);
});

test("Agile mode greys out the AC schedule and shows the generated schedule read-only", () => {
  const card = makeCard();
  const today = new Date().toLocaleDateString("en-US", { weekday: "long", timeZone: "UTC" }).toLowerCase();
  card._hass.config = { time_zone: "UTC" };
  card._hass.states[card._config.ac_schedule] = { state: "off", attributes: {} };
  card._schedules = { heating: {}, ac: { [today]: [{ from: "00:00:00", to: "24:00:00" }] } };
  card._agile = { configured: true, enabled: true, days: [{ weekday: today,
    schedule: [{ from: "00:00:00", to: "24:00:00" }], fallback: [] }] };
  card._scheduleKind = "ac";

  const html = card._scheduleView();
  assert.match(html, /week-line--disabled" title="Replaced by the Agile AC schedule"><span>AC</);
  assert.match(html, /<span>Agile<\/span>/);
  assert.match(html, /data-action="load-schedule" disabled/);
  assert.equal(card._acScheduleState(), "on");

  card._agile.days[0] = { weekday: today, schedule: [], fallback: [{ from: "00:00:00", to: "24:00:00" }] };
  assert.equal(card._acScheduleState(), "off");
  assert.deepEqual(JSON.parse(JSON.stringify(card._effectiveAcSchedule()[today])), [{ from: "00:00:00", to: "24:00:00" }]);
  assert.match(card._scheduleView(), /No rates · Non Agile/);

  card._agile.enabled = false;
  assert.doesNotMatch(card._scheduleView(), /<span>Agile<\/span>/);
  card._agile.show_comparison = true;
  const compared = card._scheduleView();
  assert.match(compared, /week-line--disabled" title="Comparison only[^"]*"><span>Agile</);
  assert.doesNotMatch(compared, /Replaced by the Agile AC schedule|data-action="load-schedule" disabled/);
});

test("must-have and must-not-have stripes carry overnight times into the next day", () => {
  const card = makeCard();
  card._agile = { configured: true, enabled: true, days: [],
    must_have: [{ days: ["sunday"], from: "23:00", to: "01:00" }],
    must_not_have: [{ days: ["monday"], from: "21:00", to: "00:00" }] };
  const blocks = (list, day) => JSON.parse(JSON.stringify(card._agileRuleBlocks(list, day)));

  assert.deepEqual(blocks("must_have", "sunday"), [{ from: "23:00", to: "24:00" }]);
  assert.deepEqual(blocks("must_have", "monday"), [{ from: "00:00", to: "01:00" }]);
  assert.deepEqual(blocks("must_not_have", "monday"), [{ from: "21:00", to: "24:00" }]);
  assert.deepEqual(blocks("must_not_have", "tuesday"), []);
  assert.match(card._agileWeekLine("monday"), /week-must".*week-must-not"/);
});

test("Agile price and time changes save themselves without saving other edits", async () => {
  const card = makeCard();
  const saved = { rooms: [], systems: [], agile: { schedule: "schedule.agile", current_rates: "event.a", next_rates: "event.b", max_price: 25, must_have: [], must_not_have: [] } };
  const sent = [];
  card._hass.callWS = async (message) => {
    if (message.type !== "climate_control_center/configuration/save") return { configured: true, enabled: false };
    sent.push(message.configuration);
    return { configuration: JSON.parse(JSON.stringify(message.configuration)), revision: 2 };
  };
  const setup = card._setup = { tab: "agile", revision: 1, draft: JSON.parse(JSON.stringify(saved)), snapshot: JSON.stringify(saved), searchQueries: {}, previewGeneration: 0 };

  setup.draft.agile.max_price = 20;
  setup.timePicker = "must_have:0:from";
  await card._applyAgileSettings(setup);
  assert.equal(sent.length, 0);

  setup.timePicker = "";
  setup.draft.boiler = "climate.boiler";
  await card._applyAgileSettings(setup);
  assert.equal(sent[0].agile.max_price, 20);
  assert.equal("boiler" in sent[0], false);
  assert.equal(setup.draft.boiler, "climate.boiler");
  assert.equal(setup.revision, 2);
  assert.equal(card._setupDirty(), true);
  assert.equal(card._pendingAgile(), null);
});

test("Agile setup edits windows, prunes empty settings and gates generation on saving", async () => {
  const card = makeCard();
  card._setup = { tab: "agile", draft: { rooms: [], systems: [] }, searchQueries: {}, previewGeneration: 0 };
  card._setup.snapshot = JSON.stringify(card._setup.draft);

  await click(card, { action: "agile-add-window", list: "must_have" });
  card._change({ target: { dataset: { agileList: "must_have", agileField: "day", index: "0" }, value: "monday", checked: false } });
  const [entry] = card._setup.draft.agile.must_have;
  const pick = (field, part, value) => click(card, { action: "agile-time-set", list: "must_have", index: "0", field, part, value });
  await click(card, { action: "agile-time-open", list: "must_have", index: "0", field: "to" });
  assert.match(card._agileSetupView(), /data-part="hour" data-value="24"/);
  await pick("to", "hour", "24");
  assert.equal(entry.days.includes("monday"), false);
  assert.equal(entry.to, "24:00");
  await pick("from", "hour", "21");
  await pick("from", "minute", "30");
  await pick("to", "hour", "06");
  assert.deepEqual([entry.from, entry.to], ["21:30", "06:00"]);
  assert.match(card._agileSetupView(), /Runs overnight/);
  await click(card, { action: "agile-price-step", delta: "5" });
  await click(card, { action: "agile-price-step", delta: "-1" });
  assert.equal(card._setup.draft.agile.max_price, 4);
  delete card._setup.draft.agile.max_price;

  card._agile = { configured: true, enabled: false, max_price: 15, days: [] };
  assert.match(card._agileSetupView(), /data-action="agile-generate" disabled/);
  await click(card, { action: "agile-remove-window", list: "must_have", index: "0" });
  assert.equal("agile" in card._setup.draft, false);
  assert.match(card._agileSetupView(), /data-action="agile-generate" >/);
});
