const CLIMATE_CENTER_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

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

class ClimateControlCenter extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = "rooms";
    this._kind = "heat";
    this._room = 0;
    this._history = null;
    this._historyRequest = 0;
    this._schedule = null;
    this._scheduleSnapshot = null;
    this._scheduleKind = "heating";
    this._error = "";
    this._loading = false;
    this._busy = false;
    this.shadowRoot.addEventListener("click", (event) => this._click(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
  }

  setConfig(config) {
    this._config = { ...CLIMATE_CENTER_DEFAULTS, ...config };
    if (!Array.isArray(this._config.rooms)) throw new Error("rooms must be a list");
    this._room = Math.min(this._room, Math.max(0, this._config.rooms.length - 1));
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._schedule && !this._busy) this._render();
  }

  getCardSize() { return 12; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: 10, min_rows: 6 }; }
  static getStubConfig() { return {}; }

  _state(id) { return id && this._hass?.states?.[id]; }
  _value(id) { return this._state(id)?.state ?? "unavailable"; }
  _available(id) { return !!this._state(id) && !["unknown", "unavailable"].includes(this._value(id)); }
  _name(id) { return this._state(id)?.attributes?.friendly_name || id; }
  _temperature(value) {
    const number = Number(value);
    return value !== undefined && value !== null && value !== "" && Number.isFinite(number) ? `${number.toFixed(1)}°` : "—";
  }

  _roomTemperature(room) {
    if (room.sensor) return this._temperature(this._value(room.sensor));
    return this._temperature(this._state(room.radiator)?.attributes?.current_temperature);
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

  _roomsView() {
    const rooms = this._config.rooms;
    const room = rooms[this._room];
    if (!room) return `<div class="empty">No rooms configured.</div>`;
    return `<div class="workspace"><aside><div class="section-title">Your spaces <span>${rooms.length}</span></div><div class="room-list">${rooms.map((item, index) => `<button class="room ${index === this._room ? "selected" : ""}" data-action="room" data-index="${index}"><span class="room-icon">${item.ac && item.radiator ? "◈" : item.ac ? "❄" : "♨"}</span><span class="room-label"><b>${ccEscape(item.name)}</b><small>${item.radiator ? "Heating" : ""}${item.radiator && item.ac ? " + " : ""}${item.ac ? "AC" : ""}</small></span><strong>${ccEscape(this._roomTemperature(item))}</strong></button>`).join("")}</div></aside>
      <main><div class="section-top"><div><div class="eyebrow">YOUR SPACE</div><h2>${ccEscape(room.name)}</h2><p>Live conditions and comfort controls</p></div><div class="room-temp">${ccEscape(this._roomTemperature(room))}<small>ROOM TEMPERATURE</small></div></div>
      <div class="device-grid">${this._control(room, "heat")}${this._control(room, "ac")}</div>
      <div class="details"><div class="section-title">Connected entities <span>Tap for details</span></div>${this._entityButton(room.sensor, "Room sensor")}${this._entityButton(this._config.boiler, "Boiler")}${this._config.systems.map((id) => this._entityButton(id)).join("")}${this._entityButton(this._config.outdoor, "Outdoor sensor")}${this._entityButton(this._config.weather, "Weather fallback")}</div></main></div>`;
  }

  _scheduleView() {
    const id = this._scheduleKind === "heating" ? this._config.heating_schedule : this._config.ac_schedule;
    const schedule = this._schedule;
    return `<div class="panel"><div class="section-top"><div><div class="eyebrow">WEEKLY ROUTINE</div><h2>Schedules</h2><p>Separate windows for heating and air conditioning.</p></div></div>
      <div class="segmented"><button data-action="schedule-kind" data-kind="heating" class="${this._scheduleKind === "heating" ? "selected" : ""}">♨ Heating</button><button data-action="schedule-kind" data-kind="ac" class="${this._scheduleKind === "ac" ? "selected" : ""}">❄ Air conditioning</button></div>
      <div class="schedule-head"><div><b>${ccEscape(this._name(id))}</b><p>${ccEscape(this._value(id))} now · Times use Home Assistant's time zone</p></div>${schedule ? `<button class="primary" data-action="save-schedule" ${this._busy ? "disabled" : ""}>Save changes</button>` : `<button class="primary" data-action="load-schedule" ${this._loading ? "disabled" : ""}>${this._loading ? "Loading…" : "Edit schedule"}</button>`}</div>
      ${schedule ? `<div class="days">${CLIMATE_CENTER_DAYS.map((day) => `<div class="day"><div><b>${ccEscape(day.slice(0, 3))}</b><button data-action="add-block" data-day="${day}" aria-label="Add ${day} time block">+</button></div><div class="blocks">${(schedule[day] || []).map((block, index) => `<div class="block"><input aria-label="${day} start" type="text" inputmode="numeric" placeholder="HH:MM" data-day="${day}" data-index="${index}" data-field="from" value="${ccEscape(block.from.slice(0, 5))}"><span>to</span><input aria-label="${day} end" type="text" inputmode="numeric" placeholder="HH:MM" data-day="${day}" data-index="${index}" data-field="to" value="${ccEscape(block.to.slice(0, 5))}"><button data-action="delete-block" data-day="${day}" data-index="${index}" aria-label="Remove time block">×</button></div>`).join("") || `<small>No active periods</small>`}</div></div>`).join("")}</div><p class="note">Use 24-hour times, e.g. 06:30 to 24:00. Changes apply only after saving. Existing block data is preserved.</p>` : `<div class="empty"><b>Two schedules, one clear view.</b><p>Edit a UI-managed Home Assistant schedule here. YAML-defined schedules must be edited in YAML.</p></div>`}
      </div>`;
  }

  _historyView() {
    const room = this._config.rooms[this._room];
    const id = this._kind === "heat" ? room?.radiator : room?.ac;
    return `<div class="panel"><div class="section-top"><div><div class="eyebrow">THE BIGGER PICTURE</div><h2>Performance history</h2><p>Recorded activity, not an estimate of energy use.</p></div><button class="primary" data-action="load-history" ${this._loading ? "disabled" : ""}>${this._loading ? "Loading…" : "Refresh"}</button></div>
      <div class="history-select"><label>Space<select data-change="history-room">${this._config.rooms.map((item, i) => `<option value="${i}" ${i === this._room ? "selected" : ""}>${ccEscape(item.name)}</option>`).join("")}</select></label><label>Equipment<select data-change="history-kind"><option value="heat" ${this._kind === "heat" ? "selected" : ""}>Radiator</option><option value="ac" ${this._kind === "ac" ? "selected" : ""}>Air conditioning</option><option value="boiler" ${this._kind === "boiler" ? "selected" : ""}>Boiler</option></select></label></div>
      ${this._history ? this._historyMarkup() : `<div class="empty"><b>See how your home responds.</b><p>${id || this._kind === "boiler" ? "Load the last 24 hours of recorded activity." : "This room has no equipment of this type."}</p></div>`}</div>`;
  }

  _historyMarkup() {
    if (!this._history.length) return `<div class="empty">No recorded history for this period. Check Recorder settings.</div>`;
    const start = Date.now() - 86400000;
    const end = start + 86400000;
    const segments = this._history.map((item, index) => {
      const from = Math.max(start, new Date(item.last_updated || item.last_changed).getTime());
      const until = Math.min(end, index + 1 < this._history.length ? new Date(this._history[index + 1].last_updated || this._history[index + 1].last_changed).getTime() : end);
      if (!Number.isFinite(from) || until <= from) return "";
      const action = item.attributes?.hvac_action || item.state;
      const color = action === "heating" ? "hot" : action === "cooling" ? "cold" : ["unknown", "unavailable"].includes(action) ? "unknown" : "idle";
      return `<span class="segment ${color}" style="left:${(from - start) / 864000}%;width:${(until - from) / 864000}%" title="${ccEscape(action)}"></span>`;
    }).join("");
    return `<div class="history-card"><div class="eyebrow">LAST 24 HOURS</div><h3>Equipment activity</h3><div class="timeline">${segments}</div><div class="time-labels"><span>24 hours ago</span><span>12 hours ago</span><span>Now</span></div><div class="legend"><span><i class="hot"></i>Heating</span><span><i class="cold"></i>Cooling</span><span><i class="idle"></i>Other / idle</span><span><i class="unknown"></i>Unavailable</span></div><p class="note">Blank areas mean no recorded state. Hover or tap a segment for its state. Climate action depends on what the device reports.</p></div>`;
  }

  _render() {
    if (!this._config || !this._hass) return;
    const scrollPositions = [...this.shadowRoot.querySelectorAll(".content, .room-list, main, .panel")].map((element) => [element.scrollTop, element.scrollLeft]);
    this.shadowRoot.innerHTML = `<style>${ClimateControlCenter.styles}</style><ha-card><div class="shell">${this._header()}<nav>${[["rooms", "Spaces"], ["schedules", "Schedules"], ["history", "History"]].map(([key, label]) => `<button data-action="tab" data-tab="${key}" class="${this._tab === key ? "active" : ""}">${label}</button>`).join("")}</nav>${this._error ? `<div class="error" role="alert">${ccEscape(this._error)} <button data-action="dismiss" aria-label="Dismiss error">×</button></div>` : ""}<div class="content">${this._tab === "rooms" ? this._roomsView() : this._tab === "schedules" ? this._scheduleView() : this._historyView()}</div></div></ha-card>`;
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
      } else if (action === "room") {
        this._room = Number(index);
        this._render();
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
      } else if (action === "load-history") {
        await this._loadHistory();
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
    } else if (input.dataset.change === "history-room" || input.dataset.change === "history-kind") {
      if (input.dataset.change === "history-room") this._room = Number(input.value);
      else this._kind = input.value;
      this._historyRequest++;
      this._loading = false;
      this._history = null;
      this._render();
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
  }

  async _loadHistory() {
    const room = this._config.rooms[this._room];
    const id = this._kind === "boiler" ? this._config.boiler : room?.[this._kind === "heat" ? "radiator" : "ac"];
    if (!id) throw new Error("This room has no equipment of that type.");
    const request = ++this._historyRequest;
    this._loading = true;
    this._error = "";
    this._history = null;
    this._render();
    try {
      const start = new Date(Date.now() - 86400000).toISOString();
      const result = await this._hass.callApi("GET", `history/period/${encodeURIComponent(start)}?filter_entity_id=${encodeURIComponent(id)}&significant_changes_only=0`);
      if (request === this._historyRequest) this._history = result[0] || [];
    } finally {
      if (request === this._historyRequest) {
        this._loading = false;
        this._render();
      }
    }
  }
}

ClimateControlCenter.styles = `
  :host{container-type:inline-size}
  :host{display:block;height:100%;min-height:0;color:var(--h-text,var(--primary-text-color,#2f2a25));font-family:var(--h-font,system-ui,sans-serif)}*{box-sizing:border-box}ha-card{height:100%;min-height:650px;background:var(--h-surface,var(--ha-card-background,#fffcf7));color:inherit;overflow:hidden}.shell{height:100%;min-height:650px;display:flex;flex-direction:column;padding:clamp(18px,2.4vw,36px);gap:18px}button,input,select{font:inherit}button{cursor:pointer;color:inherit}button:disabled{opacity:.45;cursor:not-allowed}button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--h-accent,#d4774f);outline-offset:2px}h1,h2,h3,p{margin:0}h1{font-size:clamp(28px,3vw,44px);letter-spacing:-.05em;line-height:1.1}h1 span{color:var(--h-accent,#d4774f)}h2{font-size:28px;letter-spacing:-.04em}p{color:var(--h-muted,#8c8278);font-size:14px;line-height:1.5}header{display:flex;justify-content:space-between;align-items:center;gap:16px}header p{margin-top:5px}.eyebrow{font-size:10px;font-weight:800;letter-spacing:.14em;color:var(--h-muted,#8c8278)}.brand{color:var(--h-accent,#d4774f);margin-bottom:8px}.header-pills{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}.pill{border:1px solid var(--h-border,#e9e1d8);border-radius:99px;background:transparent;padding:9px 13px;font-size:12px;font-weight:700}.pill i,.summary i,.status i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#c9c1b8;margin-right:6px}.pill i.on,.summary i.on{background:var(--h-sage,#6f9273)}.summary{display:grid;grid-template-columns:repeat(4,1fr);background:var(--h-surface-2,#f4eee8);border-radius:16px;padding:15px 20px;gap:12px}.summary div{border-right:1px solid var(--h-border,#ded8d0);display:grid;gap:5px}.summary div:last-child{border:0}.summary span{font-size:10px;letter-spacing:.1em;color:var(--h-muted,#8c8278);font-weight:800}.summary b{font-size:15px;text-transform:capitalize}nav{display:flex;border-bottom:1px solid var(--h-border,#e9e1d8);gap:28px}nav button{background:none;border:0;border-bottom:2px solid transparent;padding:8px 0 12px;color:var(--h-muted,#8c8278);font-weight:700}nav button.active{border-color:var(--h-accent,#d4774f);color:var(--h-text,#2f2a25)}.content{flex:1;min-height:0;overflow:auto}.workspace{height:100%;min-height:0;display:grid;grid-template-columns:minmax(210px, .7fr) minmax(0,2fr);gap:28px}.workspace aside{min-height:0;display:flex;flex-direction:column}.section-title{font-size:14px;font-weight:800;display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}.section-title span{font-size:11px;color:var(--h-muted,#8c8278);font-weight:600}.room-list{overflow:auto;min-height:0}.room{width:100%;display:flex;align-items:center;text-align:left;gap:11px;padding:10px;border:0;background:transparent;border-radius:13px}.room.selected{background:var(--h-accent-soft,#f9e9df)}.room-icon{display:grid;place-items:center;width:34px;height:34px;border-radius:10px;background:var(--h-surface-2,#f4eee8);color:var(--h-accent,#d4774f);flex:none}.room-label{flex:1;display:grid;gap:3px;min-width:0}.room-label b{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.room-label small{font-size:11px;color:var(--h-muted,#8c8278)}.room strong{font-size:14px}main{overflow:auto;min-width:0}.section-top{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:20px}.section-top h2{margin:6px 0}.room-temp{font-size:34px;font-weight:800;letter-spacing:-.06em;text-align:right}.room-temp small{display:block;font-size:9px;letter-spacing:.08em;color:var(--h-muted,#8c8278)}.device-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.device{border:1px solid var(--h-border,#e9e1d8);border-radius:20px;padding:20px;background:var(--h-surface-2,#f8f4ef)}.device-top,.target{display:flex;justify-content:space-between;align-items:center}.status{font-size:13px;font-weight:700;margin-top:8px;text-transform:capitalize}.heat .status i{background:var(--h-accent,#d4774f)}.cool .status i{background:var(--h-sky,#5f8fb4)}.icon-btn{background:transparent;border:0;font-size:23px;color:var(--h-muted,#8c8278)}.target{margin:24px 0}.target>div:first-child{display:grid;gap:4px}.muted{color:var(--h-muted,#8c8278);font-size:12px}.target strong{font-size:35px;letter-spacing:-.06em}.stepper{display:flex;gap:6px}.stepper button,.day button{width:38px;height:38px;border:1px solid var(--h-border,#e9e1d8);background:var(--h-surface,#fff);border-radius:12px;font-size:20px}.boost{width:100%;border:0;border-radius:12px;text-align:left;padding:12px;background:var(--h-accent-soft,#f9e9df);font-weight:800;color:var(--h-accent,#d4774f)}.boost.active{background:var(--h-accent,#d4774f);color:white}.boost span{float:right;font-weight:500;font-size:11px}.details{margin-top:24px}.entity{display:flex;justify-content:space-between;width:100%;gap:8px;border:0;border-bottom:1px solid var(--h-border,#e9e1d8);background:transparent;padding:10px 0;text-align:left;font-size:12px}.entity span{color:var(--h-muted,#8c8278)}.entity b{font-weight:700}.panel{height:100%;overflow:auto}.segmented{display:inline-flex;background:var(--h-surface-2,#f4eee8);padding:4px;border-radius:12px;gap:4px}.segmented button{padding:10px 15px;border:0;border-radius:9px;background:transparent;font-weight:700}.segmented .selected{background:var(--h-surface,#fff);box-shadow:0 2px 6px #0001}.schedule-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:20px 0}.schedule-head b{font-size:16px}.primary{background:var(--h-accent,#d4774f);color:var(--h-on-accent,#fff);border:0;border-radius:12px;padding:11px 16px;font-weight:800;white-space:nowrap}.days{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:10px}.day{background:var(--h-surface-2,#f4eee8);border-radius:14px;padding:12px}.day>div:first-child{display:flex;justify-content:space-between;align-items:center;text-transform:capitalize;margin-bottom:8px}.day button{width:30px;height:30px}.blocks small,.note{color:var(--h-muted,#8c8278);font-size:11px}.block{display:flex;align-items:center;gap:4px;margin:4px 0}.block input{width:calc((100% - 48px)/2);min-width:0;border:1px solid var(--h-border,#e9e1d8);border-radius:8px;padding:5px;background:var(--h-surface,#fff);color:inherit;font-size:12px}.block span{font-size:10px}.block button{border:0;background:transparent;width:22px;font-size:18px}.note{margin-top:16px}.empty{min-height:180px;display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;color:var(--h-muted,#8c8278);gap:7px}.history-select{display:flex;gap:12px;flex-wrap:wrap}.history-select label{display:grid;gap:5px;font-size:11px;color:var(--h-muted,#8c8278);font-weight:700}.history-select select{background:var(--h-surface-2,#f4eee8);color:inherit;border:1px solid var(--h-border,#e9e1d8);border-radius:10px;padding:10px;min-width:180px}.history-card{margin-top:18px;background:var(--h-surface-2,#f4eee8);padding:25px;border-radius:18px}.history-card h3{margin:8px 0 25px}.timeline{height:44px;background:repeating-linear-gradient(45deg,transparent,transparent 4px,#8882 4px,#8882 8px);position:relative;border-radius:9px;overflow:hidden}.segment{position:absolute;height:100%}.hot{background:var(--h-accent,#d4774f)}.cold{background:var(--h-sky,#5f8fb4)}.idle{background:var(--h-sage,#6f9273)}.unknown{background:#aaa}.time-labels,.legend{display:flex;justify-content:space-between;gap:8px;color:var(--h-muted,#8c8278);font-size:11px;margin-top:8px}.legend{justify-content:flex-start;flex-wrap:wrap;gap:16px;margin-top:22px}.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.error{display:flex;justify-content:space-between;background:#a8323220;color:var(--error-color,#a83232);padding:10px 14px;border-radius:10px;font-size:13px}.error button{border:0;background:none;color:inherit;font-size:18px}
  .room-list{display:flex;flex-direction:column;flex:1}.room{flex:1;min-height:54px}.workspace main{display:flex;flex-direction:column}.device-grid{flex:1}.device{display:flex;flex-direction:column}.device .target{margin:auto 0}.device .boost{margin-top:12px}.details{flex:1;display:flex;flex-direction:column}.details .entity{flex:1}
  @container (max-width: 700px){.workspace{grid-template-columns:1fr;overflow:auto}.workspace aside{max-height:210px}.room-list{flex-direction:row;gap:6px;overflow:auto}.room{min-width:150px}.workspace main{overflow:visible}.summary{grid-template-columns:repeat(2,1fr)}.summary div:nth-child(2){border:0}.shell{gap:12px}.header-pills{max-width:40%}}
`;

if (!customElements.get("climate-control-center")) customElements.define("climate-control-center", ClimateControlCenter);
window.customCards = window.customCards || [];
window.customCards.push({ type: "climate-control-center", name: "Climate control center", description: "A climate dashboard for heating, air conditioning and boiler history." });
