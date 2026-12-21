/*
 * EMS flow card — a picture of what the Energy Management System is doing.
 *
 * Served and loaded by the integration itself (see card.py): there is no
 * dashboard resource to add and no build step, this file is the source.
 *
 *   type: custom:ems-flow-card
 *   entry_id: <optional, the first EMS entry when omitted>
 *   title: <optional>
 *   show_quarter: true
 *
 * Left: where the power comes from (sun, grid, home battery). Right: where
 * it goes (the rest of the house, then the managed appliances in priority
 * order). A line is as thick as the power on it and its dots run the way the
 * power flows; a battery that charges and a grid that is fed run the other
 * way. Each appliance is coloured by what EMS decided for it and says why.
 *
 * The card asks the backend which entities belong to the entry
 * (energy_management_system/layout) and reads their states from `hass`.
 */
(() => {
  const DOMAIN = "energy_management_system";
  const QUARTER_SECONDS = 900;
  const LAYOUT_REFRESH_MS = 60000;
  const CLOCK_MS = 5000;
  // Vertical room per node (px), and the columns (% of the width).
  const ROW = 116;
  const PAD = 6;
  // Under the lowest nodes: room for their name and two lines of text.
  const BELOW = 34;
  const X_LEFT = 15;
  const X_HUB = 50;
  const X_RIGHT = 85;
  // Under this (W) a line counts as carrying nothing.
  const IDLE_W = 15;
  // The thickest line stands for at least this much (W), so a quiet house
  // does not draw 40 W as a fat line.
  const SCALE_FLOOR_W = 1000;

  const TEXT = {
    en: {
      loading: "Loading…",
      no_entry: "No Energy Management System entry found.",
      old_backend: "The integration does not answer the card. Restart Home Assistant after updating.",
      solar: "Sun",
      grid: "Grid",
      importing: "importing",
      exporting: "exporting",
      house: "House",
      house_sub: "everything else",
      battery: "Battery",
      charging: "charging",
      discharging: "discharging",
      spare: "spare",
      active: "active",
      auto_off: "auto switching off",
      warming_up: "waiting for the sensors",
      measurement_lost: "meter lost",
      unavailable: "unavailable",
      quarter: "Quarter hour",
      high: "High",
      month_peak: "Month peak",
      left: "left",
      label_entry: "EMS entry",
      label_title: "Title",
      label_quarter: "Show the quarter-hour demand",
    },
    nl: {
      loading: "Laden…",
      no_entry: "Geen Energy Management System gevonden.",
      old_backend: "De integratie antwoordt de kaart niet. Herstart Home Assistant na het updaten.",
      solar: "Zon",
      grid: "Net",
      importing: "afname",
      exporting: "injectie",
      house: "Huis",
      house_sub: "al het andere",
      battery: "Batterij",
      charging: "laadt",
      discharging: "ontlaadt",
      spare: "vrij",
      active: "actief",
      auto_off: "automatisch schakelen uit",
      warming_up: "wacht op de sensoren",
      measurement_lost: "meter weg",
      unavailable: "niet beschikbaar",
      quarter: "Kwartier",
      high: "Hoog",
      month_peak: "Maandpiek",
      left: "resterend",
      label_entry: "EMS",
      label_title: "Titel",
      label_quarter: "Kwartiervermogen tonen",
    },
  };

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));

  const num = (stateObj) => {
    if (!stateObj) return null;
    const value = parseFloat(stateObj.state);
    return Number.isFinite(value) ? value : null;
  };

  /** A power sensor's reading in watts, whatever unit it reports in. */
  const watts = (stateObj) => {
    const value = num(stateObj);
    if (value === null) return null;
    const unit = String(stateObj.attributes.unit_of_measurement || "W").toLowerCase();
    if (unit === "kw") return value * 1000;
    if (unit === "mw") return value * 1000000;
    return value;
  };

  /** Which colour family a reason belongs to (as on the EMS card). */
  const tone = (reason, on) => {
    if (!reason) return "idle";
    if (reason.startsWith("critical_")) return "crit";
    if (reason.startsWith("peak_") || reason === "measurement_lost") return "peak";
    if (reason === "start_delayed" || reason === "stop_delayed" || reason === "warming_up") return "wait";
    if (reason === "unmanaged" || reason === "auto_switching_off") return "idle";
    return on ? "on" : "off";
  };

  const STYLE = `
    :host {
      display: block;
      --ems-solar: var(--energy-solar-color, #ff9800);
      --ems-grid: var(--energy-grid-consumption-color, #488fc2);
      --ems-export: var(--energy-grid-return-color, #8353d1);
      --ems-batt-out: var(--energy-battery-out-color, #4db6ac);
      --ems-batt-in: var(--energy-battery-in-color, #f06292);
      --ems-house: var(--secondary-text-color, #727272);
      --ems-on: var(--success-color, #43a047);
      --ems-peak: var(--warning-color, #ffa600);
      --ems-crit: var(--error-color, #db4437);
      --ems-wait: var(--info-color, #039be5);
      --ems-idle: var(--disabled-text-color, #9e9e9e);
    }
    ha-card { padding: 16px; }
    .head { display: flex; align-items: baseline; gap: 12px; margin-bottom: 4px; }
    .title { font-size: 1.25rem; font-weight: 500; flex: 1 1 auto; min-width: 0; }
    .empty { color: var(--secondary-text-color); font-size: 0.9rem; }
    .stage { position: relative; width: 100%; }
    svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
    path { fill: none; vector-effect: non-scaling-stroke; stroke: var(--c, var(--ems-idle)); }
    .base { opacity: 0.3; stroke-linecap: round; transition: stroke-width 0.6s; }
    .dots {
      stroke-linecap: round; stroke-dasharray: 0.1 16;
      animation: ems-flow 1.4s linear infinite;
    }
    .dots.rev { animation-direction: reverse; }
    .flow.idle .base { opacity: 0.18; }
    .flow.idle .dots { display: none; }
    @keyframes ems-flow { to { stroke-dashoffset: -16.1; } }
    @media (prefers-reduced-motion: reduce) { .dots { animation: none; } }

    .node {
      position: absolute; width: 30%; transform: translate(-50%, 0);
      display: flex; flex-direction: column; align-items: center; text-align: center;
      cursor: pointer;
    }
    .node.plain { cursor: default; }
    .disc {
      width: 64px; height: 64px; border-radius: 50%; box-sizing: border-box;
      border: 2px solid var(--c, var(--ems-idle));
      background: var(--ha-card-background, var(--card-background-color, #fff));
      display: flex; flex-direction: column; align-items: center; justify-content: center;
      transition: border-color 0.4s;
    }
    .disc ha-icon { --mdc-icon-size: 22px; color: var(--c, var(--ems-idle)); }
    .val { font-size: 0.72rem; font-weight: 500; line-height: 1.1; white-space: nowrap; }
    .hub .disc { width: 72px; height: 72px; border-width: 3px; }
    .name {
      margin-top: 3px; font-size: 0.82rem; font-weight: 500; max-width: 100%;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .sub {
      font-size: 0.72rem; line-height: 1.2; color: var(--secondary-text-color); max-width: 100%;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
    }
    .solar { --c: var(--ems-solar); }
    .grid { --c: var(--ems-grid); }
    .grid.export { --c: var(--ems-export); }
    .battery { --c: var(--ems-batt-out); }
    .battery.in { --c: var(--ems-batt-in); }
    .house { --c: var(--ems-house); }
    .hub { --c: var(--primary-color); }
    .t-on { --c: var(--ems-on); }
    .t-peak { --c: var(--ems-peak); }
    .t-crit { --c: var(--ems-crit); }
    .t-wait { --c: var(--ems-wait); }
    .t-off, .t-idle { --c: var(--ems-idle); }
    .quiet { --c: var(--ems-idle); }

    .quarter { margin-top: 12px; }
    .qlabel {
      display: flex; justify-content: space-between; gap: 8px;
      font-size: 0.8rem; color: var(--secondary-text-color); margin-bottom: 5px;
    }
    .qlabel b { color: var(--primary-text-color); font-weight: 500; }
    .qlabel span:last-child { white-space: nowrap; flex: 0 0 auto; }
    .track { position: relative; height: 10px; border-radius: 5px; background: var(--divider-color); }
    .fill { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 5px; background: var(--primary-color); transition: width 0.6s; }
    .fill.bad { background: var(--ems-crit); }
    .mark { position: absolute; top: -3px; bottom: -3px; width: 2px; background: var(--ems-peak); }
    .mark.peak { background: var(--ems-crit); }
  `;

  class EmsFlowCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._layout = null;
      this._error = null;
      this._frame = null;     // which nodes the picture was built for
      this._els = {};         // key -> the elements of a node or a line
      this._shown = {};       // what was last written, to leave the rest alone
      this._layoutAt = 0;
      this._busy = false;
      this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
    }

    static getStubConfig() {
      return {};
    }

    static getConfigForm() {
      const label = (schema, hass) => {
        const t = TEXT[(hass && hass.locale && hass.locale.language) || "en"] || TEXT.en;
        return { entry_id: t.label_entry, title: t.label_title, show_quarter: t.label_quarter }[schema.name];
      };
      return {
        schema: [
          { name: "entry_id", selector: { config_entry: { integration: DOMAIN } } },
          { name: "title", selector: { text: {} } },
          { name: "show_quarter", selector: { boolean: {} } },
        ],
        computeLabel: label,
      };
    }

    setConfig(config) {
      this._config = { show_quarter: true, ...(config || {}) };
      this._layout = null;
      this._layoutAt = 0;
      this._frame = null;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      this._refresh();
      this._render();
    }

    connectedCallback() {
      // The time left in the quarter moves without any state change.
      this._clock = setInterval(() => {
        this._refresh();
        this._render();
      }, CLOCK_MS);
    }

    disconnectedCallback() {
      clearInterval(this._clock);
    }

    getCardSize() {
      const entry = this._entry;
      const rows = entry ? Math.max(3, entry.appliances.length + 1) : 3;
      return 1 + rows * 2 + (this._config.show_quarter ? 1 : 0);
    }

    getGridOptions() {
      return { columns: 12, min_columns: 6 };
    }

    // ---- data ---------------------------------------------------------------

    get _t() {
      const lang = (this._hass && this._hass.locale && this._hass.locale.language) || "en";
      return TEXT[lang] || TEXT[lang.split("-")[0]] || TEXT.en;
    }

    get _entry() {
      if (!this._layout) return null;
      const wanted = this._config.entry_id;
      return (
        this._layout.find((entry) => entry.entry_id === wanted) ||
        (wanted ? null : this._layout[0]) ||
        null
      );
    }

    _state(entityId) {
      return entityId && this._hass ? this._hass.states[entityId] : undefined;
    }

    _refresh() {
      if (!this._hass || this._busy) return;
      if (Date.now() - this._layoutAt > LAYOUT_REFRESH_MS) this._loadLayout();
    }

    async _loadLayout() {
      this._busy = true;
      this._layoutAt = Date.now();
      try {
        const result = await this._hass.callWS({ type: DOMAIN + "/layout" });
        this._layout = result.entries || [];
        this._error = null;
      } catch (err) {
        if (!this._layout) this._error = "old_backend";
      }
      this._busy = false;
      this._render();
    }

    _onClick(event) {
      const target = event.target.closest("[data-entity]");
      if (!target || !target.dataset.entity) return;
      this.dispatchEvent(new CustomEvent("hass-more-info", {
        bubbles: true,
        composed: true,
        detail: { entityId: target.dataset.entity },
      }));
    }

    // ---- formatting ---------------------------------------------------------

    _number(value, digits) {
      const lang = (this._hass && this._hass.locale && this._hass.locale.language) || "en";
      try {
        return Number(value).toLocaleString(lang, {
          minimumFractionDigits: digits,
          maximumFractionDigits: digits,
        });
      } catch (err) {
        return Number(value).toFixed(digits);
      }
    }

    _power(value) {
      if (value === null || value === undefined || !Number.isFinite(value)) return "–";
      const size = Math.abs(value);
      if (size < 1000) return `${this._number(Math.round(size / 10) * 10, 0)} W`;
      return `${this._number(size / 1000, size < 10000 ? 2 : 1)} kW`;
    }

    _display(stateObj) {
      if (!stateObj) return "";
      if (this._hass.formatEntityState) return this._hass.formatEntityState(stateObj);
      return stateObj.state;
    }

    _duration(seconds) {
      const total = Math.max(0, Math.round(seconds));
      return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
    }

    // ---- what is going on ---------------------------------------------------

    // The battery's power (W, + charging): what EMS set while it drives it,
    // what the battery measures otherwise.
    _batteryPower(status) {
      if (!status || status.state === "unavailable" || status.state === "unknown") return null;
      const attrs = status.attributes || {};
      if (attrs.charge_power !== null && attrs.charge_power !== undefined) {
        return Number(attrs.charge_power) - Number(attrs.discharge_power || 0);
      }
      const power = Number(attrs.power);
      return Number.isFinite(power) ? power : null;
    }

    // Every node of the picture with what it shows now. `flow` is the power
    // on its line (W) and `rev` whether it runs against the line's own
    // direction (sources run to EMS, the rest away from it).
    _model(entry) {
      const t = this._t;
      const e = entry.entities;
      const sources = entry.sources || {};
      const left = [];
      const right = [];

      const solar = sources.solar ? watts(this._state(sources.solar)) : null;
      if (sources.solar) {
        left.push({
          key: "solar", cls: "solar", icon: "mdi:solar-power-variant", entity: sources.solar,
          name: t.solar, value: solar, sub: "", flow: solar === null ? 0 : Math.max(0, solar), rev: false,
        });
      }

      const grid = sources.grid ? watts(this._state(sources.grid)) : null;
      if (sources.grid) {
        const exporting = grid !== null && grid < -IDLE_W;
        left.push({
          key: "grid", cls: "grid" + (exporting ? " export" : ""), icon: "mdi:transmission-tower",
          entity: sources.grid, name: t.grid, value: grid,
          sub: grid === null || Math.abs(grid) < IDLE_W ? "" : exporting ? t.exporting : t.importing,
          flow: grid === null ? 0 : Math.abs(grid), rev: exporting,
        });
      }

      let battPower = null;
      if (entry.battery) {
        const be = entry.battery.entities;
        const status = this._state(be.status);
        battPower = this._batteryPower(status);
        const attrs = (status && status.attributes) || {};
        const soc = num(this._state(be.soc)) ?? (Number.isFinite(Number(attrs.state_of_charge)) && attrs.state_of_charge !== null ? Number(attrs.state_of_charge) : null);
        const charging = battPower !== null && battPower > IDLE_W;
        const parts = [];
        if (soc !== null) parts.push(`${this._number(soc, 0)} %`);
        const known = status && status.state !== "unavailable" && status.state !== "unknown";
        parts.push(known ? this._display(status) : t.unavailable);
        left.push({
          key: "battery", cls: "battery" + (charging ? " in" : ""),
          icon: soc === null ? "mdi:home-battery" : soc >= 90 ? "mdi:battery" : soc < 10 ? "mdi:battery-outline"
            : `mdi:battery-${Math.round(soc / 10) * 10}`,
          entity: be.status, name: entry.battery.name || t.battery, value: battPower,
          sub: parts.join(" · "), flow: battPower === null ? 0 : Math.abs(battPower), rev: charging,
        });
      }

      const voltage = num(this._state(sources.voltage)) || Number(entry.voltage) || 230;
      let managed = 0;
      const apps = entry.appliances.map((app) => {
        const ae = app.entities;
        const status = this._state(ae.status);
        const attrs = (status && status.attributes) || {};
        const known = status && status.state !== "unavailable" && status.state !== "unknown";
        let power = ae.power ? watts(this._state(ae.power)) : null;
        if (power === null && attrs.on && Number.isFinite(Number(attrs.draw_amps)) && attrs.draw_amps !== null) {
          power = Number(attrs.draw_amps) * voltage;
        }
        if (power === null && known && !attrs.on) power = 0;
        // An appliance EMS leaves alone is house load to EMS; here it still
        // gets its own line, so it must come off the house too.
        if (power !== null) managed += Math.max(0, power);
        const source = this._state(ae.switch);
        const icon = (source && source.attributes.icon) || (ae.soc ? "mdi:ev-station" : "mdi:power-plug");
        let sub = known ? this._display(status) : t.unavailable;
        if (attrs.car) sub = `${attrs.car} · ${sub}`;
        return {
          key: "app-" + app.id, cls: "t-" + tone(known ? status.state : null, attrs.on), icon,
          entity: ae.status, name: app.name, value: power, sub,
          flow: power === null ? 0 : Math.max(0, power), rev: false,
        };
      });

      // What is left for the rest of the house: what comes in less what the
      // battery takes and the appliances draw.
      let house = null;
      if (solar !== null && grid !== null) {
        house = Math.max(0, solar + grid - (battPower || 0) - managed);
      }
      right.push({
        key: "house", cls: "house", icon: "mdi:home", entity: "", name: t.house,
        value: house, sub: t.house_sub, flow: house === null ? 0 : house, rev: false,
      });
      right.push(...apps);

      // EMS itself, in the middle.
      const status = this._state(e.status);
      const attrs = (status && status.attributes) || {};
      const spare = watts(this._state(e.spare_power));
      let hubSub = "";
      if (attrs.auto_switching === false) hubSub = t.auto_off;
      else if (attrs.warming_up) hubSub = t.warming_up;
      else if (attrs.measurement_lost) hubSub = t.measurement_lost;
      else if (spare !== null) hubSub = `${this._power(spare)} ${t.spare}`;
      const active = Array.isArray(attrs.active_appliances) ? attrs.active_appliances.length : null;
      const hub = {
        key: "hub", cls: "hub" + (attrs.auto_switching === false ? " quiet" : ""),
        icon: "mdi:lightning-bolt-circle", entity: e.status || "", name: "EMS",
        text: active === null ? "" : `${active} ${t.active}`, sub: hubSub,
      };
      return { left, right, hub };
    }

    // ---- rendering ----------------------------------------------------------

    // The picture is built once per set of nodes; after that only texts,
    // classes and widths are written, and only where they changed. Building
    // it again on every update would restart the moving dots each time.
    _render() {
      const t = this._t;
      const message = (text) => {
        if (this._frame === "message:" + text) return;
        this._frame = "message:" + text;
        this.shadowRoot.innerHTML =
          `<style>${STYLE}</style><ha-card><div class="empty">${esc(text)}</div></ha-card>`;
      };
      if (!this._hass) return message(t.loading);
      if (this._error) return message(t[this._error]);
      if (!this._layout) return message(t.loading);
      const entry = this._entry;
      if (!entry) return message(t.no_entry);

      const model = this._model(entry);
      const quarter = this._config.show_quarter ? this._quarter(entry) : null;
      const frame = [
        entry.entry_id, model.left.map((n) => n.key).join(","),
        model.right.map((n) => n.key).join(","), quarter ? "q" : "",
      ].join("|");
      if (frame !== this._frame) {
        this._frame = frame;
        this._build(model, !!quarter);
      }
      this._update(entry, model, quarter);
    }

    _positions(model) {
      const rows = Math.max(model.left.length, model.right.length, 2);
      const inner = rows * ROW;
      const place = (nodes, x) => nodes.map((node, index) => ({
        key: node.key, x, y: PAD + (index + 0.5) * inner / nodes.length,
      }));
      return {
        height: inner + 2 * PAD + BELOW,
        left: place(model.left, X_LEFT),
        right: place(model.right, X_RIGHT),
        hub: { key: "hub", x: X_HUB, y: PAD + inner / 2 },
      };
    }

    _build(model, withQuarter) {
      const pos = this._positions(model);
      // A line from a to b that leaves and arrives level.
      const curve = (a, b) => {
        const bend = (b.x - a.x) * 0.55;
        return `M ${a.x} ${a.y} C ${a.x + bend} ${a.y}, ${b.x - bend} ${b.y}, ${b.x} ${b.y}`;
      };
      const line = (key, d) => `<g class="flow idle" data-flow="${esc(key)}">
          <path class="base" d="${d}"></path><path class="dots" d="${d}"></path></g>`;
      const lines =
        pos.left.map((p) => line(p.key, curve(p, pos.hub))).join("") +
        pos.right.map((p) => line(p.key, curve(pos.hub, p))).join("");
      // The disc is centred on the line's end: 32 px above the point.
      const node = (p, extra) => `<div class="node ${extra || ""}" data-node="${esc(p.key)}"
          style="left:${p.x}%;top:${p.y - (extra === "hub" ? 36 : 32)}px">
          <div class="disc"><ha-icon></ha-icon><span class="val"></span></div>
          <div class="name"></div><div class="sub"></div></div>`;
      const nodes =
        pos.left.map((p) => node(p)).join("") + node(pos.hub, "hub") +
        pos.right.map((p) => node(p)).join("");
      const quarter = withQuarter
        ? `<div class="quarter"><div class="qlabel"><span data-q="text"></span><span data-q="left"></span></div>
            <div class="track"><div class="fill"></div><div class="mark" data-q="high"></div>
            <div class="mark peak" data-q="peak"></div></div></div>`
        : "";
      this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
        <div class="head"><div class="title"></div></div>
        <div class="stage" style="height:${pos.height}px">
          <svg viewBox="0 0 100 ${pos.height}" preserveAspectRatio="none">${lines}</svg>
          ${nodes}
        </div>${quarter}</ha-card>`;

      this._els = {};
      this._shown = {};
      this.shadowRoot.querySelectorAll("[data-node]").forEach((el) => {
        this._els["node:" + el.dataset.node] = {
          root: el, icon: el.querySelector("ha-icon"), val: el.querySelector(".val"),
          name: el.querySelector(".name"), sub: el.querySelector(".sub"),
        };
      });
      this.shadowRoot.querySelectorAll("[data-flow]").forEach((el) => {
        this._els["flow:" + el.dataset.flow] = {
          root: el, base: el.querySelector(".base"), dots: el.querySelector(".dots"),
        };
      });
    }

    // Write `value` with `write` only when it differs from what is shown.
    _set(key, value, write) {
      if (this._shown[key] === value) return;
      this._shown[key] = value;
      write(value);
    }

    _update(entry, model, quarter) {
      const title = this.shadowRoot.querySelector(".title");
      this._set("title", this._config.title || entry.title || "", (v) => { title.textContent = v; });

      const all = [...model.left, ...model.right];
      const scale = Math.max(SCALE_FLOOR_W, ...all.map((n) => n.flow || 0));
      for (const n of all) {
        const node = this._els["node:" + n.key];
        const flow = this._els["flow:" + n.key];
        if (!node || !flow) continue;
        const idle = !(n.flow >= IDLE_W);
        // A node with nothing on its line is drawn grey, except an appliance:
        // its colour says what EMS decided, also while it is off.
        const quiet = idle && !n.key.startsWith("app-") ? " quiet" : "";
        this._set(n.key + ":cls", `node ${n.cls}${quiet}${n.entity ? "" : " plain"}`, (v) => { node.root.className = v; });
        this._set(n.key + ":entity", n.entity || "", (v) => { node.root.dataset.entity = v; });
        this._set(n.key + ":icon", n.icon, (v) => { node.icon.setAttribute("icon", v); });
        this._set(n.key + ":val", this._power(n.value), (v) => { node.val.textContent = v; });
        this._set(n.key + ":name", n.name || "", (v) => { node.name.textContent = v; node.name.title = v; });
        this._set(n.key + ":sub", n.sub || "", (v) => { node.sub.textContent = v; node.sub.title = v; });

        const share = idle ? 0 : Math.min(1, n.flow / scale);
        this._set(n.key + ":fcls", `flow ${n.cls}${idle ? " idle" : ""}`, (v) => { flow.root.setAttribute("class", v); });
        this._set(n.key + ":rev", !!n.rev, (v) => { flow.dots.classList.toggle("rev", v); });
        // In steps, so a reading that wobbles does not redraw the line.
        const width = idle ? 1.5 : 2 + Math.round(share * 16) / 2;
        this._set(n.key + ":w", width, (v) => {
          flow.base.style.strokeWidth = v + "px";
          flow.dots.style.strokeWidth = Math.max(3, v * 0.7) + "px";
        });
        // More power runs faster; in steps, since a new duration restarts
        // the animation.
        const speed = (1.8 - Math.round(share * 4) / 4 * 1.1).toFixed(2);
        this._set(n.key + ":speed", speed, (v) => { flow.dots.style.animationDuration = v + "s"; });
      }

      const hub = this._els["node:hub"];
      if (hub) {
        const h = model.hub;
        this._set("hub:cls", `node hub ${h.cls}${h.entity ? "" : " plain"}`, (v) => { hub.root.className = v; });
        this._set("hub:entity", h.entity, (v) => { hub.root.dataset.entity = v; });
        this._set("hub:icon", h.icon, (v) => { hub.icon.setAttribute("icon", v); });
        this._set("hub:val", h.text, (v) => { hub.val.textContent = v; });
        this._set("hub:name", h.name, (v) => { hub.name.textContent = v; });
        this._set("hub:sub", h.sub, (v) => { hub.sub.textContent = v; hub.sub.title = v; });
      }

      if (quarter) this._updateQuarter(quarter);
    }

    // ---- the quarter hour ---------------------------------------------------

    _quarter(entry) {
      const e = entry.entities;
      const estimate = num(this._state(e.estimate));
      const high = num(this._state(e.high_limit));
      if (estimate === null || high === null) return null;
      return { estimate, high, monthMax: num(this._state(e.month_max)) };
    }

    _updateQuarter(q) {
      const t = this._t;
      const root = this.shadowRoot.querySelector(".quarter");
      if (!root) return;
      const scale = Math.max(q.estimate, q.high, q.monthMax || 0) * 1.1 || 1;
      const pct = (value) => (Math.max(0, Math.min(1, value / scale)) * 100).toFixed(1) + "%";
      const kw = (value) => `<b>${this._number(value, 2)} kW</b>`;
      let text = `${esc(t.quarter)} ${kw(q.estimate)} · ${esc(t.high)} ${kw(q.high)}`;
      if (q.monthMax !== null) text += ` · ${esc(t.month_peak)} ${kw(q.monthMax)}`;
      this._set("q:text", text, (v) => { root.querySelector('[data-q="text"]').innerHTML = v; });
      const left = QUARTER_SECONDS - (Math.floor(Date.now() / 1000) % QUARTER_SECONDS);
      this._set("q:left", `${this._duration(left)} ${t.left}`, (v) => {
        root.querySelector('[data-q="left"]').textContent = v;
      });
      const fill = root.querySelector(".fill");
      this._set("q:fill", pct(q.estimate), (v) => { fill.style.width = v; });
      this._set("q:bad", q.estimate >= q.high, (v) => { fill.classList.toggle("bad", v); });
      this._set("q:high", pct(q.high), (v) => { root.querySelector('[data-q="high"]').style.left = v; });
      const peak = root.querySelector('[data-q="peak"]');
      this._set("q:peak", q.monthMax === null ? "" : pct(q.monthMax), (v) => {
        peak.style.display = v ? "" : "none";
        if (v) peak.style.left = v;
      });
    }
  }

  if (!customElements.get("ems-flow-card")) {
    customElements.define("ems-flow-card", EmsFlowCard);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === "ems-flow-card")) {
    window.customCards.push({
      type: "ems-flow-card",
      name: "EMS flow",
      description: "Energy Management System as a picture: where the power comes from, where it goes, and what EMS decided for each appliance.",
      preview: false,
      documentationURL: "https://github.com/bwynants/hass-ems",
    });
  }
})();
