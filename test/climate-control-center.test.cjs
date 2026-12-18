const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

let Card;
class HTMLElement {
  attachShadow() {
    this.shadowRoot = { innerHTML: "", addEventListener() {}, querySelectorAll() { return []; } };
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
};
vm.runInNewContext(fs.readFileSync(require("node:path").join(__dirname, "..", "climate-control-center.js"), "utf8"), context);

function makeCard() {
  const card = new Card();
  card.setConfig({});
  card.hass = { states: {}, callService: async () => {}, callWS: async () => {} };
  return card;
}

function click(card, dataset) {
  return card._click({ target: { closest: () => ({ dataset, disabled: false }) } });
}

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

test("history uses attribute-update timestamps, not only state changes", () => {
  const card = makeCard();
  const now = Date.now();
  card._history = [
    { state: "heat", last_changed: new Date(now - 7200000).toISOString(), last_updated: new Date(now - 7200000).toISOString(), attributes: { hvac_action: "heating" } },
    { state: "heat", last_changed: new Date(now - 7200000).toISOString(), last_updated: new Date(now - 3600000).toISOString(), attributes: { hvac_action: "idle" } },
  ];
  const html = card._historyMarkup();
  assert.match(html, /segment hot/);
  assert.match(html, /segment idle/);
});
