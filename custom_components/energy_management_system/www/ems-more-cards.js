/*
 * EMS: six smaller cards, each for one question.
 *
 * Served and loaded by the integration itself (see card.py): there is no
 * dashboard resource to add and no build step, this file is the source.
 *
 *   custom:ems-quarter-card     the running quarter hour against its limits
 *   custom:ems-battery-card     the home battery: level, what it does, what it is worth
 *   custom:ems-timeline-card    what EMS decided, per appliance, over the last hours
 *   custom:ems-month-peak-card  the peak of each day of the month
 *   custom:ems-forecast-card    today's solar forecast against what came
 *   custom:ems-tile-card        one line: the quarter against its limit, the spare power
 *
 * Every card takes `entry_id` (the first EMS entry when omitted) and `title`
 * (an empty one hides it). They ask the backend which entities belong to the
 * entry (energy_management_system/layout) and read their states from `hass`;
 * what needs the past comes from Home Assistant's own history and statistics.
 */
(() => {
  const DOMAIN = "energy_management_system";
  const QUARTER_SECONDS = 900;
  const LAYOUT_REFRESH_MS = 60000;

  // The appliance reasons in which it is switched on (the others are off).
  const ON_REASONS = new Set([
    "forced", "soc_forced", "charge_once", "off_peak_tariff", "solar", "partial_solar",
    "breakeven", "stop_delayed", "peak_limited", "peak_keep", "peak_throttle",
    "peak_shed_deferred", "peak_shed_pending", "critical_throttle", "idle_kept",
  ]);
  // What the battery's reasons look like on a timeline.
  const BATTERY_TONES = {
    charging_solar: "charge", charging_grid: "charge", charging_once: "charge", restoring: "charge",
    restoring_critical: "charge",
    discharging: "discharge", boost: "discharge",
    peak: "peak", peak_wait: "wait", switch_delay: "wait", reserve_wait: "wait",
    unmanaged: "idle", unavailable: "idle", held: "idle", grid_unknown: "idle",
  };

  const TEXT = {
    en: {
      loading: "Loading…",
      no_entry: "No Energy Management System entry found.",
      old_backend: "The integration does not answer the card. Restart Home Assistant after updating.",
      no_demand: "The quarter-hour demand sensors are not configured.",
      no_battery: "No home battery is configured.",
      no_history: "No history yet.",
      no_statistics: "No statistics of the meter's quarter average yet.",
      no_forecast: "No solar forecast recorded for today yet.",
      title_quarter: "Quarter hour",
      title_battery: "Battery",
      title_timeline: "Decisions",
      title_month: "Month peak",
      title_forecast: "Solar forecast",
      so_far: "So far",
      estimate: "Estimate",
      room: "Room",
      left: "left",
      shed: "Shed",
      high: "High",
      critical: "Critical",
      month_peak: "Month peak",
      now: "now",
      min: "min",
      reserve: "reserve",
      floor: "floor",
      stored_cost: "Stored kWh costs",
      price_now: "Grid price now",
      pays: "discharging pays",
      pays_not: "discharging does not pay",
      efficiency: "Round trip",
      learned: "learnt",
      configured: "configured",
      standby: "Lost standing by",
      usable_reserve: "Reserve for a peak",
      expected_sun: "Sun expected",
      for_battery: "For the battery",
      charging: "charging",
      discharging: "discharging",
      tone_on: "on",
      tone_off: "off",
      tone_peak: "held for the peak",
      tone_crit: "critical",
      tone_wait: "waiting",
      tone_idle: "not managed",
      tone_charge: "charging",
      tone_discharge: "discharging",
      hours: "h",
      highest_day: "Highest day",
      today: "today",
      forecast: "Forecast",
      produced: "Produced",
      last_hours: "Last {n} h: {p} % of the forecast",
      share: "EMS counts on {p} % of the forecast",
      share_learned: "learnt from {n} days",
      share_default: "not learnt yet",
      spare: "spare",
      active: "active",
      label_entry: "EMS entry",
      label_title: "Title",
      label_hours: "Hours to show",
    },
    nl: {
      loading: "Laden…",
      no_entry: "Geen Energy Management System gevonden.",
      old_backend: "De integratie antwoordt de kaart niet. Herstart Home Assistant na het updaten.",
      no_demand: "De sensoren voor het kwartiervermogen zijn niet ingesteld.",
      no_battery: "Er is geen thuisbatterij ingesteld.",
      no_history: "Nog geen geschiedenis.",
      no_statistics: "Nog geen statistieken van het kwartiergemiddelde van de meter.",
      no_forecast: "Voor vandaag is nog geen zonneverwachting opgenomen.",
      title_quarter: "Kwartier",
      title_battery: "Batterij",
      title_timeline: "Beslissingen",
      title_month: "Maandpiek",
      title_forecast: "Zonneverwachting",
      so_far: "Tot nu",
      estimate: "Schatting",
      room: "Ruimte",
      left: "resterend",
      shed: "Afschakel",
      high: "Hoog",
      critical: "Kritiek",
      month_peak: "Maandpiek",
      now: "nu",
      min: "min",
      reserve: "reserve",
      floor: "bodem",
      stored_cost: "Opgeslagen kWh kost",
      price_now: "Netprijs nu",
      pays: "ontladen loont",
      pays_not: "ontladen loont niet",
      efficiency: "Rendement",
      learned: "geleerd",
      configured: "ingesteld",
      standby: "Verloren in stilstand",
      usable_reserve: "Reserve voor een piek",
      expected_sun: "Zon verwacht",
      for_battery: "Voor de batterij",
      charging: "laadt",
      discharging: "ontlaadt",
      tone_on: "aan",
      tone_off: "uit",
      tone_peak: "begrensd voor de piek",
      tone_crit: "kritiek",
      tone_wait: "wacht",
      tone_idle: "niet beheerd",
      tone_charge: "laadt",
      tone_discharge: "ontlaadt",
      hours: "u",
      highest_day: "Hoogste dag",
      today: "vandaag",
      forecast: "Verwacht",
      produced: "Opgewekt",
      last_hours: "Laatste {n} u: {p} % van de verwachting",
      share: "EMS rekent op {p} % van de verwachting",
      share_learned: "geleerd uit {n} dagen",
      share_default: "nog niet geleerd",
      spare: "vrij",
      active: "actief",
      label_entry: "EMS",
      label_title: "Titel",
      label_hours: "Aantal uren",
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

  /** kW per unit of a power sensor, whatever unit it reports in. */
  const kwFactor = (stateObj) => {
    const unit = String((stateObj && stateObj.attributes.unit_of_measurement) || "kW").toLowerCase();
    if (unit === "w") return 0.001;
    if (unit === "mw") return 1000;
    return 1;
  };

  const kwOf = (stateObj) => {
    const value = num(stateObj);
    return value === null ? null : value * kwFactor(stateObj);
  };

  const applianceTone = (reason) => {
    if (!reason) return "idle";
    if (reason.startsWith("critical_")) return "crit";
    if (reason.startsWith("peak_") || reason === "measurement_lost") return "peak";
    if (reason === "start_delayed" || reason === "stop_delayed" || reason === "warming_up") return "wait";
    if (reason === "unmanaged" || reason === "auto_switching_off" || reason === "unavailable"
        || reason === "unknown") return "idle";
    return ON_REASONS.has(reason) ? "on" : "off";
  };

  const batteryTone = (reason) => BATTERY_TONES[reason] || "off";

  const STYLE = `
    :host {
      display: block;
      --ems-on: var(--success-color, #43a047);
      --ems-peak: var(--warning-color, #ffa600);
      --ems-crit: var(--error-color, #db4437);
      --ems-wait: var(--info-color, #039be5);
      --ems-idle: var(--disabled-text-color, #bdbdbd);
      --ems-off: var(--divider-color, #e0e0e0);
      --ems-charge: var(--energy-battery-in-color, #f06292);
      --ems-discharge: var(--energy-battery-out-color, #4db6ac);
      --ems-solar: var(--energy-solar-color, #ff9800);
      --ems-line: var(--primary-color, #03a9f4);
    }
    ha-card { padding: 16px; }
    ha-card.tile { padding: 10px 14px; }
    .title { font-size: 1.25rem; font-weight: 500; margin-bottom: 8px; }
    .empty { color: var(--secondary-text-color); font-size: 0.9rem; }
    .facts { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 0.9rem; margin-bottom: 8px; }
    .facts span { color: var(--secondary-text-color); white-space: nowrap; }
    .facts b { color: var(--primary-text-color); font-weight: 500; }
    .bad b, b.bad { color: var(--ems-crit); }
    .warn b, b.warn { color: var(--ems-peak); }
    [data-entity] { cursor: pointer; }
    .plot { position: relative; width: 100%; height: 150px; }
    .plot svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
    .plot path, .plot line, .plot rect { vector-effect: non-scaling-stroke; }
    .axis { display: flex; justify-content: space-between; font-size: 0.75rem;
      color: var(--secondary-text-color); margin-top: 2px; }
    .legend { display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: 0.8rem;
      color: var(--secondary-text-color); margin-top: 6px; }
    .legend i { display: inline-block; width: 12px; height: 3px; margin-right: 4px;
      vertical-align: middle; background: var(--c); }
    .legend i.box { height: 10px; border-radius: 2px; }
    .events { margin-top: 8px; font-size: 0.85rem; }
    .events div { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .events.notes div { white-space: normal; color: var(--secondary-text-color); }
    .events time { color: var(--secondary-text-color); margin-right: 6px; }
    .soc { position: relative; height: 22px; border-radius: 6px; background: var(--ems-off);
      overflow: hidden; margin: 6px 0 2px; }
    .soc .fill { position: absolute; inset: 0 auto 0 0; background: var(--ems-on); }
    .soc .fill.low { background: var(--ems-peak); }
    .soc .mark { position: absolute; top: 0; bottom: 0; width: 2px;
      background: var(--primary-text-color); opacity: 0.55; }
    .soc .pct { position: absolute; inset: 0; display: flex; align-items: center;
      justify-content: center; font-size: 0.85rem; font-weight: 500;
      color: var(--primary-text-color); }
    .status { font-size: 0.95rem; margin-bottom: 2px; }
    .grid { display: grid; grid-template-columns: 1fr auto; gap: 2px 12px; font-size: 0.9rem;
      margin-top: 8px; }
    .grid .k { color: var(--secondary-text-color); }
    .grid .v { text-align: right; font-weight: 500; }
    .grid .v small { font-weight: 400; color: var(--secondary-text-color); }
    .rows { display: grid; grid-template-columns: minmax(60px, max-content) 1fr; gap: 6px 10px;
      align-items: center; }
    .rows .name { font-size: 0.9rem; white-space: nowrap; overflow: hidden;
      text-overflow: ellipsis; max-width: 110px; }
    .bar { position: relative; height: 16px; border-radius: 4px; background: var(--ems-off);
      overflow: hidden; }
    .bar span { position: absolute; top: 0; bottom: 0; background: var(--c); }
    .t-on { --c: var(--ems-on); } .t-off { --c: var(--ems-off); }
    .t-peak { --c: var(--ems-peak); } .t-crit { --c: var(--ems-crit); }
    .t-wait { --c: var(--ems-wait); } .t-idle { --c: var(--ems-idle); }
    .t-charge { --c: var(--ems-charge); } .t-discharge { --c: var(--ems-discharge); }
    .tile-row { display: flex; align-items: center; gap: 10px; }
    .dot { width: 12px; height: 12px; border-radius: 50%; background: var(--ems-on); flex: none; }
    .dot.high { background: var(--ems-peak); } .dot.crit { background: var(--ems-crit); }
    .dot.idle { background: var(--ems-idle); }
    .tile-main { font-size: 1rem; font-weight: 500; white-space: nowrap; }
    .tile-sub { font-size: 0.8rem; color: var(--secondary-text-color); white-space: nowrap;
      overflow: hidden; text-overflow: ellipsis; }
    .tile-bar { flex: 1 1 40px; min-width: 30px; height: 6px; border-radius: 3px;
      background: var(--ems-off); position: relative; overflow: hidden; }
    .tile-bar span { position: absolute; inset: 0 auto 0 0; background: var(--ems-on); }
    .tile-bar span.high { background: var(--ems-peak); } .tile-bar span.crit { background: var(--ems-crit); }
  `;

  class EmsBase extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._layout = null;
      this._error = null;
      this._layoutAt = 0;
      this._busy = false;
      this._cache = {};       // key -> { at, value, pending }
      this._html = null;
      this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
    }

    static getStubConfig() {
      return {};
    }

    /** Extra fields of the card's form, after the entry and the title. */
    static get extraSchema() {
      return [];
    }

    static getConfigForm() {
      const label = (schema, hass) => {
        const t = TEXT[(hass && hass.locale && hass.locale.language) || "en"] || TEXT.en;
        return { entry_id: t.label_entry, title: t.label_title, hours: t.label_hours }[schema.name];
      };
      return {
        schema: [
          { name: "entry_id", selector: { config_entry: { integration: DOMAIN } } },
          { name: "title", selector: { text: {} } },
          ...this.extraSchema,
        ],
        computeLabel: label,
      };
    }

    setConfig(config) {
      this._config = { ...(config || {}) };
      this._html = null;
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      this._refresh();
      this._render();
    }

    connectedCallback() {
      // What depends on the clock (the time left, a history that grows)
      // moves without any state change.
      this._clock = setInterval(() => {
        this._refresh();
        this._render();
      }, this.constructor.TICK_MS || 10000);
    }

    disconnectedCallback() {
      clearInterval(this._clock);
    }

    getCardSize() {
      return this.constructor.SIZE || 3;
    }

    getGridOptions() {
      return this.constructor.GRID || { columns: 12, min_columns: 6 };
    }

    // ---- data ---------------------------------------------------------------

    get _lang() {
      return (this._hass && this._hass.locale && this._hass.locale.language) || "en";
    }

    get _t() {
      const lang = this._lang;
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

    /**
     * What `fetch` last answered for `key`, fetched again once it is older
     * than `ttlMs`. Undefined until the first answer; null when it failed.
     */
    _load(key, ttlMs, fetch, keep = false) {
      const now = Date.now();
      let slot = this._cache[key];
      if (!slot) {
        // One series per card at a time: a new key (a new quarter, a window
        // that moved on) replaces the old one. With `keep` the old answer
        // stays on show until the new one is in.
        const kind = key.split("|")[0];
        const old = Object.entries(this._cache).find(([k]) => k.split("|")[0] === kind);
        this._cache = Object.fromEntries(
          Object.entries(this._cache).filter(([k]) => k.split("|")[0] !== kind)
        );
        slot = this._cache[key] = {
          at: 0, value: keep && old ? old[1].value : undefined, pending: false,
        };
      }
      if (!slot.pending && now - slot.at > ttlMs) {
        slot.pending = true;
        slot.at = now;
        Promise.resolve()
          .then(fetch)
          .then((value) => { slot.value = value; }, () => { if (slot.value === undefined) slot.value = null; })
          .then(() => { slot.pending = false; this._render(); });
      }
      return slot.value;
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
      try {
        return Number(value).toLocaleString(this._lang, {
          minimumFractionDigits: digits,
          maximumFractionDigits: digits,
        });
      } catch (err) {
        return Number(value).toFixed(digits);
      }
    }

    _kw(value) {
      return value === null || value === undefined ? "–" : `${this._number(value, 2)} kW`;
    }

    _clockTime(date) {
      try {
        return date.toLocaleTimeString(this._lang, { hour: "2-digit", minute: "2-digit" });
      } catch (err) {
        return date.toISOString().slice(11, 16);
      }
    }

    _duration(seconds) {
      const s = Math.max(0, Math.round(seconds));
      return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    }

    _display(stateObj) {
      if (!stateObj) return "";
      if (this._hass.formatEntityState) return this._hass.formatEntityState(stateObj);
      return stateObj.state;
    }

    _localized(kind, value) {
      const key = `component.${DOMAIN}.entity.sensor.${kind}.state.${value}`;
      return (this._hass.localize && this._hass.localize(key)) || value;
    }

    // ---- rendering ----------------------------------------------------------

    /** The card's default title; an empty string for none. */
    _title(t) {
      return "";
    }

    /** The inside of the card for an entry, as HTML. */
    _body(entry, t) {
      return "";
    }

    _render() {
      if (!this._hass) return;
      const t = this._t;
      let body;
      if (this._error) body = `<div class="empty">${esc(t[this._error])}</div>`;
      else if (!this._layout) body = `<div class="empty">${esc(t.loading)}</div>`;
      else if (!this._entry) body = `<div class="empty">${esc(t.no_entry)}</div>`;
      else body = this._body(this._entry, t);
      const title = this._config.title !== undefined ? this._config.title : this._title(t);
      const cls = this.constructor.CARD_CLASS || "";
      const html = `<style>${STYLE}</style><ha-card class="${cls}">${
        title ? `<div class="title">${esc(title)}</div>` : ""
      }${body}</ha-card>`;
      if (html === this._html) return;
      this._html = html;
      this.shadowRoot.innerHTML = html;
    }

    _empty(text) {
      return `<div class="empty">${esc(text)}</div>`;
    }
  }

  // ---- the quarter hour -----------------------------------------------------

  class EmsQuarterCard extends EmsBase {
    static get TICK_MS() { return 5000; }
    static get SIZE() { return 5; }

    _title(t) { return t.title_quarter; }

    /** The meter's running average since the quarter began: [[seconds, kW]]. */
    _soFar(source, start) {
      const stateObj = this._state(source);
      const factor = kwFactor(stateObj);
      const history = this._load(`quarter|${source}|${start}`, 60000, async () => {
        const result = await this._hass.callWS({
          type: "history/history_during_period",
          start_time: new Date(start * 1000).toISOString(),
          entity_ids: [source],
          minimal_response: true,
          no_attributes: true,
          significant_changes_only: false,
          include_start_time_state: false,
        });
        return (result[source] || [])
          .map((row) => [Number(row.lu) - start, parseFloat(row.s) * factor])
          .filter(([at, value]) => Number.isFinite(at) && Number.isFinite(value) && at >= 0);
      });
      // What came in since the history was fetched.
      if (this._liveStart !== start) {
        this._liveStart = start;
        this._live = [];
      }
      const value = kwOf(stateObj);
      const at = Date.now() / 1000 - start;
      if (value !== null) {
        const last = this._live[this._live.length - 1];
        if (!last || last[1] !== value) this._live.push([at, value]);
      }
      let points = (history || []).slice();
      const lastAt = points.length ? points[points.length - 1][0] : -1;
      points = points.concat(this._live.filter(([liveAt]) => liveAt > lastAt));
      // The meter's quarter starts some seconds after the clock's: until its
      // average has dropped back, the readings are the previous quarter's.
      let low = 0;
      for (let i = 0; i < points.length && points[i][0] < 90; i += 1) {
        if (points[i][1] <= points[low][1]) low = i;
      }
      points = points.slice(points.length && points[0][0] < 90 ? low : 0);
      return [[0, 0]].concat(points.filter(([pointAt]) => pointAt > 0));
    }

    _body(entry, t) {
      const e = entry.entities;
      const estimate = num(this._state(e.estimate));
      const high = num(this._state(e.high_limit));
      if (estimate === null || high === null) return this._empty(t.no_demand);
      const shed = num(this._state(e.shed_limit));
      const monthMax = num(this._state(e.month_max));
      const room = num(this._state(e.peak_ceiling));
      const now = Date.now() / 1000;
      const start = Math.floor(now / QUARTER_SECONDS) * QUARTER_SECONDS;
      const elapsed = now - start;
      const source = entry.sources && entry.sources.quarter_average;
      const points = source ? this._soFar(source, start) : [[0, 0]];
      const soFar = points[points.length - 1][1];
      const lastAt = Math.min(elapsed, Math.max(points[points.length - 1][0], 0));

      const top = Math.max(estimate, high, monthMax || 0, soFar) * 1.12 || 1;
      const x = (seconds) => (Math.max(0, Math.min(QUARTER_SECONDS, seconds)) / 9).toFixed(2);
      const y = (value) => (100 - Math.max(0, Math.min(top, value)) / top * 100).toFixed(2);
      const hline = (value, colour, dash) => (value === null ? "" :
        `<line x1="0" x2="100" y1="${y(value)}" y2="${y(value)}" stroke="${colour}" stroke-width="1.5"${
          dash ? ' stroke-dasharray="4 3"' : ""}/>`);
      const path = points.map(([at, value], i) => `${i ? "L" : "M"}${x(at)} ${y(value)}`).join(" ");

      // Where EMS stepped in this quarter, from the decision log.
      const activity = this._load(`activity|${entry.entry_id}`, 20000, () =>
        this._hass.callWS({ type: DOMAIN + "/activity", entry_id: entry.entry_id, limit: 100 }));
      const events = ((activity && activity.log) || [])
        .map((row) => ({ ...row, at: Date.parse(row.time) / 1000 - start }))
        .filter((row) => row.at >= 0 && row.reason && (
          row.reason.startsWith("peak_") || row.reason.startsWith("critical_")))
        .sort((a, b) => a.at - b.at);
      const marks = events.map((row) =>
        `<line x1="${x(row.at)}" x2="${x(row.at)}" y1="0" y2="100" stroke="var(--ems-${
          row.reason.startsWith("critical_") ? "crit" : "peak"})" stroke-width="1" opacity="0.6"/>`
      ).join("");

      const over = estimate >= high;
      return `
        <div class="facts">
          <span>${esc(t.so_far)} <b>${this._kw(soFar)}</b></span>
          <span class="${over ? "bad" : ""}" data-entity="${esc(e.estimate)}">${esc(t.estimate)} <b>${this._kw(estimate)}</b></span>
          ${room === null ? "" : `<span data-entity="${esc(e.peak_ceiling)}">${esc(t.room)} <b>${this._kw(room)}</b></span>`}
          <span><b>${this._duration(QUARTER_SECONDS - elapsed)}</b> ${esc(t.left)}</span>
        </div>
        <div class="plot">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none">
            ${hline(monthMax, "var(--ems-crit)", false)}
            ${hline(high, "var(--ems-peak)", false)}
            ${hline(shed, "var(--ems-peak)", true)}
            ${marks}
            <line x1="${x(elapsed)}" x2="${x(elapsed)}" y1="0" y2="100" stroke="var(--secondary-text-color)" stroke-width="1" stroke-dasharray="2 3"/>
            <path d="${path}" fill="none" stroke="var(--ems-line)" stroke-width="2.5"/>
            <line x1="${x(lastAt)}" y1="${y(soFar)}" x2="100" y2="${y(estimate)}" stroke="${
              over ? "var(--ems-crit)" : "var(--ems-line)"}" stroke-width="2" stroke-dasharray="5 4"/>
          </svg>
        </div>
        <div class="axis"><span>0</span><span>5</span><span>10</span><span>15 ${esc(t.min)}</span></div>
        <div class="legend">
          ${shed === null ? "" : `<span style="--c:var(--ems-peak)"><i></i>${esc(t.shed)} ${this._kw(shed)}</span>`}
          <span style="--c:var(--ems-peak)"><i></i>${esc(t.high)} ${this._kw(high)}</span>
          ${monthMax === null ? "" : `<span style="--c:var(--ems-crit)"><i></i>${esc(t.month_peak)} ${this._kw(monthMax)}</span>`}
        </div>
        ${events.length ? `<div class="events">${events.slice(-4).map((row) =>
          `<div><time>${esc(this._clockTime(new Date(Date.parse(row.time))))}</time>${esc(row.appliance)} – ${
            esc(this._localized("appliance_status", row.reason))}</div>`).join("")}</div>` : ""}
      `;
    }
  }

  // ---- the home battery -----------------------------------------------------

  class EmsBatteryCard extends EmsBase {
    static get SIZE() { return 4; }

    _title(t) { return t.title_battery; }

    _body(entry, t) {
      const battery = entry.battery;
      const status = battery && this._state(battery.entities.status);
      if (!battery || !status) return this._empty(t.no_battery);
      const a = status.attributes;
      const soc = Number.isFinite(parseFloat(a.state_of_charge)) ? parseFloat(a.state_of_charge) : null;
      const reserve = Number.isFinite(parseFloat(a.reserve)) ? parseFloat(a.reserve) : null;
      const floor = Number.isFinite(parseFloat(a.floor)) ? parseFloat(a.floor) : null;
      const power = Number.isFinite(parseFloat(a.power)) ? parseFloat(a.power) : 0;
      const pct = (value) => `${Math.max(0, Math.min(100, value)).toFixed(1)}%`;
      const mark = (value, label) => (value === null ? "" :
        `<span class="mark" style="left:${pct(value)}" title="${esc(label)} ${this._number(value, 0)} %"></span>`);
      let flow = "";
      if (power > 0) flow = ` · ${esc(t.charging)} ${this._number(power, 0)} W`;
      else if (power < 0) flow = ` · ${esc(t.discharging)} ${this._number(-power, 0)} W`;

      const rows = [];
      const row = (key, value, note) => rows.push(
        `<div class="k">${esc(key)}</div><div class="v">${value}${note ? ` <small>${esc(note)}</small>` : ""}</div>`);
      const money = (value) => this._number(value, 3);
      const cost = parseFloat(a.stored_cost);
      const price = parseFloat(a.price_now);
      if (Number.isFinite(cost)) row(t.stored_cost, money(cost));
      if (Number.isFinite(price)) {
        const pays = Number.isFinite(cost) ? (price >= cost ? t.pays : t.pays_not) : "";
        row(t.price_now, money(price), pays);
      }
      const efficiency = parseFloat(a.efficiency);
      if (Number.isFinite(efficiency)) {
        const learned = a.efficiency_learned;
        const charged = parseFloat(a.efficiency_charged_kwh);
        const needed = parseFloat(a.efficiency_needed_kwh);
        let note = learned ? t.learned : t.configured;
        if (!learned && Number.isFinite(charged) && Number.isFinite(needed) && needed > 0) {
          note += ` (${this._number(charged, 1)} / ${this._number(needed, 0)} kWh)`;
        }
        row(t.efficiency, `${this._number(efficiency, 0)} %`, note);
      }
      const standby = parseFloat(a.standby_kwh);
      if (Number.isFinite(standby)) row(t.standby, `${this._number(standby, 2)} kWh`);
      const usable = parseFloat(a.usable_reserve_kwh);
      if (Number.isFinite(usable)) row(t.usable_reserve, `${this._number(usable, 2)} kWh`);
      const sun = num(this._state(battery.entities.expected_sun));
      if (sun !== null) row(t.expected_sun, `${this._number(sun, 1)} kWh`);

      return `
        <div class="status" data-entity="${esc(battery.entities.status)}">${esc(this._display(status))}${flow}</div>
        ${soc === null ? "" : `
        <div class="soc" data-entity="${esc(battery.entities.soc || battery.entities.status)}">
          <span class="fill${reserve !== null && soc <= reserve ? " low" : ""}" style="width:${pct(soc)}"></span>
          ${mark(floor, t.floor)}${mark(reserve, t.reserve)}
          <span class="pct">${this._number(soc, 0)} %</span>
        </div>
        <div class="axis"><span>${floor === null ? "" : `${esc(t.floor)} ${this._number(floor, 0)} %`}</span>
          <span>${reserve === null ? "" : `${esc(t.reserve)} ${this._number(reserve, 0)} %`}</span><span>100 %</span></div>`}
        ${rows.length ? `<div class="grid">${rows.join("")}</div>` : ""}
      `;
    }
  }

  // ---- what was decided, over the last hours --------------------------------

  class EmsTimelineCard extends EmsBase {
    static get TICK_MS() { return 30000; }
    static get SIZE() { return 4; }
    static get extraSchema() {
      return [{ name: "hours", selector: { number: { min: 1, max: 48, step: 1, mode: "box" } } }];
    }

    _title(t) { return t.title_timeline; }

    _body(entry, t) {
      const hours = Math.max(1, Math.min(48, Number(this._config.hours) || 12));
      const rows = [];
      if (entry.battery && entry.battery.entities.status) {
        rows.push({ name: entry.battery.name, entity: entry.battery.entities.status, battery: true });
      }
      for (const app of entry.appliances) {
        if (app.entities.status) rows.push({ name: app.name, entity: app.entities.status });
      }
      if (!rows.length) return this._empty(t.no_history);
      const ids = rows.map((row) => row.entity);
      // The window moves in steps, so the history is not asked for anew at
      // every tick.
      const step = 120;
      const end = Math.ceil(Date.now() / 1000 / step) * step;
      const start = end - hours * 3600;
      const history = this._load(`timeline|${ids.join(",")}|${hours}|${end}`, 3600000, () =>
        this._hass.callWS({
          type: "history/history_during_period",
          start_time: new Date(start * 1000).toISOString(),
          entity_ids: ids,
          minimal_response: true,
          no_attributes: true,
          significant_changes_only: false,
        }), true);
      if (history === undefined) return this._empty(t.loading);
      const now = Date.now() / 1000;
      const span = Math.max(1, now - start);
      const seen = new Set();
      const bars = rows.map((row) => {
        const states = ((history && history[row.entity]) || [])
          .map((item) => [Math.max(start, Number(item.lu)), item.s]);
        const live = this._state(row.entity);
        if (live && (!states.length || states[states.length - 1][1] !== live.state)) {
          states.push([states.length ? now : start, live.state]);
        }
        const kind = row.battery ? "battery_status" : "appliance_status";
        const parts = states.map(([at, state], i) => {
          const until = i + 1 < states.length ? states[i + 1][0] : now;
          if (until <= at) return "";
          const tone = row.battery ? batteryTone(state) : applianceTone(state);
          seen.add(tone);
          const label = `${this._clockTime(new Date(at * 1000))}–${this._clockTime(new Date(until * 1000))} ${
            this._localized(kind, state)}`;
          return `<span class="t-${tone}" style="left:${((at - start) / span * 100).toFixed(2)}%;width:${
            Math.max(0.15, (until - at) / span * 100).toFixed(2)}%" title="${esc(label)}"></span>`;
        }).join("");
        return `<div class="name" title="${esc(row.name)}" data-entity="${esc(row.entity)}">${esc(row.name)}</div>
          <div class="bar" data-entity="${esc(row.entity)}">${parts}</div>`;
      }).join("");
      const tick = (share) => this._clockTime(new Date((start + span * share) * 1000));
      const order = ["on", "charge", "discharge", "peak", "crit", "wait", "off", "idle"];
      return `
        <div class="rows">${bars}
          <div></div><div class="axis"><span>${tick(0)}</span><span>${tick(0.5)}</span><span>${esc(t.now)}</span></div>
        </div>
        <div class="legend">${order.filter((tone) => seen.has(tone)).map((tone) =>
          `<span class="t-${tone}"><i class="box"></i>${esc(t["tone_" + tone])}</span>`).join("")}</div>
      `;
    }
  }

  // ---- the peak of each day of the month ------------------------------------

  class EmsMonthPeakCard extends EmsBase {
    static get TICK_MS() { return 60000; }
    static get SIZE() { return 4; }

    _title(t) { return t.title_month; }

    _body(entry, t) {
      const e = entry.entities;
      const source = entry.sources && entry.sources.quarter_average;
      if (!source || !e.month_max) return this._empty(t.no_demand);
      const today = new Date();
      const first = new Date(today.getFullYear(), today.getMonth(), 1);
      const days = new Date(today.getFullYear(), today.getMonth() + 1, 0).getDate();
      const factor = kwFactor(this._state(source));
      const stats = this._load(`month|${source}|${first.getTime()}`, 600000, async () => {
        const result = await this._hass.callWS({
          type: "recorder/statistics_during_period",
          start_time: first.toISOString(),
          statistic_ids: [source],
          period: "day",
          types: ["max"],
        });
        return (result[source] || []).map((row) => [new Date(row.start).getDate(), Number(row.max) * factor]);
      });
      if (stats === undefined) return this._empty(t.loading);
      const perDay = new Array(days + 1).fill(null);
      for (const [day, value] of stats || []) {
        if (Number.isFinite(value) && day >= 1 && day <= days) perDay[day] = value;
      }
      if (!perDay.some((value) => value !== null)) return this._empty(t.no_statistics);
      const monthMax = num(this._state(e.month_max));
      const high = num(this._state(e.high_limit));
      let best = 1;
      for (let day = 1; day <= days; day += 1) {
        if ((perDay[day] || 0) > (perDay[best] || 0)) best = day;
      }
      const top = Math.max(monthMax || 0, high || 0, perDay[best] || 0) * 1.1 || 1;
      const y = (value) => (100 - Math.max(0, Math.min(top, value)) / top * 100).toFixed(2);
      const width = 100 / days;
      const bars = perDay.map((value, day) => {
        if (day === 0 || value === null) return "";
        const colour = day === best ? "var(--ems-peak)" : "var(--ems-line)";
        return `<rect x="${((day - 1) * width + width * 0.15).toFixed(2)}" width="${(width * 0.7).toFixed(2)}" y="${
          y(value)}" height="${(100 - Number(y(value))).toFixed(2)}" fill="${colour}" opacity="${
          day === today.getDate() ? 0.6 : 1}"><title>${day}: ${this._kw(value)}</title></rect>`;
      }).join("");
      const hline = (value, colour) => (value === null ? "" :
        `<line x1="0" x2="100" y1="${y(value)}" y2="${y(value)}" stroke="${colour}" stroke-width="1.5"/>`);
      const monthName = (() => {
        try { return first.toLocaleDateString(this._lang, { month: "long" }); } catch (err) { return ""; }
      })();
      return `
        <div class="facts">
          <span data-entity="${esc(e.month_max)}">${esc(t.month_peak)} <b>${this._kw(monthMax)}</b></span>
          <span>${esc(t.highest_day)} <b>${best} ${esc(monthName)}</b> (${this._kw(perDay[best])})</span>
        </div>
        <div class="plot" data-entity="${esc(source)}">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none">
            ${bars}${hline(high, "var(--ems-peak)")}${hline(monthMax, "var(--ems-crit)")}
          </svg>
        </div>
        <div class="axis"><span>1</span><span>${Math.round(days / 2)}</span><span>${days}</span></div>
        <div class="legend">
          ${high === null ? "" : `<span style="--c:var(--ems-peak)"><i></i>${esc(t.high)} ${this._kw(high)}</span>`}
          ${monthMax === null ? "" : `<span style="--c:var(--ems-crit)"><i></i>${esc(t.month_peak)} ${this._kw(monthMax)}</span>`}
        </div>
      `;
    }
  }

  // ---- today's solar forecast against what came -----------------------------

  class EmsForecastCard extends EmsBase {
    static get TICK_MS() { return 60000; }
    static get SIZE() { return 4; }

    _title(t) { return t.title_forecast; }

    _body(entry, t) {
      const data = this._load(`forecast|${entry.entry_id}`, 300000, () =>
        this._hass.callWS({ type: DOMAIN + "/forecast", entry_id: entry.entry_id }));
      if (data === undefined) return this._empty(t.loading);
      if (data === null) return this._empty(t.old_backend);
      const hours = data.hours || [];
      if (!data.available || !hours.length) return this._empty(t.no_forecast);
      const top = Math.max(...hours.map((h) => Math.max(h.forecast_wh, h.actual_wh))) * 1.1 || 1;
      const width = 100 / hours.length;
      const height = (wh) => Math.max(0, Math.min(100, wh / top * 100));
      const bars = hours.map((h, i) => {
        const x = i * width;
        const forecast = height(h.forecast_wh);
        const actual = height(h.actual_wh);
        const begun = h.hour <= data.hour;
        return `<rect x="${(x + width * 0.12).toFixed(2)}" width="${(width * 0.76).toFixed(2)}" y="${
          (100 - forecast).toFixed(2)}" height="${forecast.toFixed(2)}" fill="var(--ems-solar)" opacity="0.25"/>${
          begun ? `<rect x="${(x + width * 0.27).toFixed(2)}" width="${(width * 0.46).toFixed(2)}" y="${
            (100 - actual).toFixed(2)}" height="${actual.toFixed(2)}" fill="var(--ems-solar)" opacity="${
            h.hour === data.hour ? 0.6 : 1}"/>` : ""}<title>${h.hour}:00  ${this._number(h.forecast_wh / 1000, 2)} / ${
          this._number(h.actual_wh / 1000, 2)} kWh</title>`;
      }).join("");
      const forecastKwh = hours.reduce((sum, h) => sum + h.forecast_wh, 0) / 1000;
      const actualKwh = hours.reduce((sum, h) => sum + h.actual_wh, 0) / 1000;
      const notes = [];
      if (data.today && Number.isFinite(data.today.ratio)) {
        notes.push(t.last_hours.replace("{n}", data.today.hours).replace("{p}",
          this._number(data.today.ratio * 100, 0)));
      }
      if (Number.isFinite(data.share)) {
        notes.push(`${t.share.replace("{p}", this._number(data.share * 100, 0))} (${
          data.share_learned ? t.share_learned.replace("{n}", data.days) : t.share_default})`);
      }
      const sunEntity = entry.battery && entry.battery.entities.expected_sun;
      const sun = num(this._state(sunEntity));
      return `
        <div class="facts">
          <span>${esc(t.forecast)} <b>${this._number(forecastKwh, 1)} kWh</b></span>
          <span>${esc(t.produced)} <b>${this._number(actualKwh, 1)} kWh</b></span>
          ${sun === null ? "" : `<span data-entity="${esc(sunEntity)}">${esc(t.for_battery)} <b>${this._number(sun, 1)} kWh</b></span>`}
        </div>
        <div class="plot"><svg viewBox="0 0 100 100" preserveAspectRatio="none">${bars}</svg></div>
        <div class="axis"><span>${hours[0].hour}:00</span><span>${hours[hours.length - 1].hour + 1}:00</span></div>
        <div class="legend">
          <span style="--c:var(--ems-solar);opacity:0.5"><i class="box"></i>${esc(t.forecast)}</span>
          <span style="--c:var(--ems-solar)"><i class="box"></i>${esc(t.produced)}</span>
        </div>
        ${notes.length ? `<div class="events notes">${notes.map((note) => `<div>${esc(note)}</div>`).join("")}</div>` : ""}
      `;
    }
  }

  // ---- one line -------------------------------------------------------------

  class EmsTileCard extends EmsBase {
    static get SIZE() { return 1; }
    static get GRID() { return { columns: 6, rows: 1, min_columns: 3 }; }
    static get CARD_CLASS() { return "tile"; }

    _body(entry, t) {
      const e = entry.entities;
      const status = this._state(e.status);
      const attrs = (status && status.attributes) || {};
      const estimate = num(this._state(e.estimate));
      const high = num(this._state(e.high_limit));
      const monthMax = num(this._state(e.month_max));
      const spare = kwOf(this._state(e.spare_power));
      const critical = attrs.demand_critical === true;
      const isHigh = attrs.demand_high === true;
      let level = "";
      if (critical) level = "crit";
      else if (isHigh || (estimate !== null && high !== null && estimate >= high)) level = "high";
      else if (attrs.auto_switching === false) level = "idle";
      const active = (attrs.active_appliances || []).length;
      const sub = [];
      if (critical) sub.push(t.critical);
      else if (isHigh) sub.push(t.high);
      if (spare !== null) sub.push(`${t.spare} ${this._kw(spare)}`);
      sub.push(`${active} ${t.active}`);
      const hasDemand = estimate !== null && high !== null;
      const scale = hasDemand ? Math.max(estimate, monthMax || high) || 1 : 1;
      return `
        <div class="tile-row" data-entity="${esc(hasDemand ? e.estimate : e.status)}">
          <span class="dot ${level}"></span>
          <div>
            <div class="tile-main">${hasDemand
              ? `${this._number(estimate, 2)} / ${this._kw(high)}`
              : esc(this._display(status) || entry.title)}</div>
            <div class="tile-sub">${esc(sub.join(" · "))}</div>
          </div>
          ${hasDemand ? `<div class="tile-bar"><span class="${level}" style="width:${
            (Math.max(0, Math.min(1, estimate / scale)) * 100).toFixed(1)}%"></span></div>` : ""}
        </div>
      `;
    }
  }

  const CARDS = [
    ["ems-quarter-card", EmsQuarterCard, "EMS quarter hour",
      "The running quarter hour as it builds up, against the shed, High and month-peak limits, with where EMS stepped in."],
    ["ems-battery-card", EmsBatteryCard, "EMS battery",
      "The home battery: its level with the reserve, what it does and why, what a stored kWh costs against the grid price."],
    ["ems-timeline-card", EmsTimelineCard, "EMS decisions",
      "What EMS decided for each appliance and the battery over the last hours, as coloured bars."],
    ["ems-month-peak-card", EmsMonthPeakCard, "EMS month peak",
      "The highest quarter hour of each day of the month, with the month peak and the High limit."],
    ["ems-forecast-card", EmsForecastCard, "EMS solar forecast",
      "Today's solar forecast per hour against what was produced, and how much of the forecast EMS counts on."],
    ["ems-tile-card", EmsTileCard, "EMS tile",
      "One line: the quarter-hour estimate against its limit, the spare power, and a colour when High or Critical is on."],
  ];
  window.customCards = window.customCards || [];
  for (const [type, cls, name, description] of CARDS) {
    if (!customElements.get(type)) customElements.define(type, cls);
    if (!window.customCards.some((card) => card.type === type)) {
      window.customCards.push({
        type, name, description, preview: false,
        documentationURL: "https://github.com/bwynants/hass-ems",
      });
    }
  }
})();
