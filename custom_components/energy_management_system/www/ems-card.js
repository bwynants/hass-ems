/*
 * EMS card — the dashboard card of the Energy Management System integration.
 *
 * Served and loaded by the integration itself (see card.py): there is no
 * dashboard resource to add and no build step, this file is the source.
 *
 *   type: custom:ems-card
 *   entry_id: <optional, the first EMS entry when omitted>
 *   title: <optional>
 *   show_modes: true
 *   show_log: true
 *   log_entries: 8
 *
 * The card asks the backend which entities belong to the entry
 * (energy_management_system/layout) and reads their states from `hass`; the
 * decision log and the open repairs come from energy_management_system/activity.
 */
(() => {
  const DOMAIN = "energy_management_system";
  const QUARTER_SECONDS = 900;
  const LAYOUT_REFRESH_MS = 60000;
  const ACTIVITY_REFRESH_MS = 30000;
  const CLOCK_MS = 5000;

  const TEXT = {
    en: {
      loading: "Loading…",
      no_entry: "No Energy Management System entry found.",
      old_backend: "The integration does not answer the card. Restart Home Assistant after updating.",
      spare: "Spare",
      managed: "Managed",
      auto: "Auto switching",
      quarter: "Quarter-hour demand",
      estimate: "Estimate",
      shed: "Shed",
      high: "High",
      critical: "Critical",
      month_peak: "Month peak",
      left: "left",
      room: "Room for the rest of the quarter",
      over_high: "High",
      over_critical: "Critical",
      over_room: "at most {room} kW on average for the rest of the quarter stays under the month peak of {peak} kW.",
      over_now_too_much: "Now {power} kW: {reduce} kW too much.",
      over_now_fits: "Now {power} kW: that fits.",
      over_lost: "the month peak of {peak} kW can no longer be kept this quarter. Every kW less still lowers the new peak.",
      no_appliances: "No appliances configured.",
      setpoint: "setpoint",
      of: "of",
      not_consuming: "Switched on but not drawing power",
      force_below: "force charge below",
      car: "Car",
      once_title: "Charge once",
      once_waiting_off_peak: "planned for the off-peak tariff",
      once_waiting_car: "waiting for the car",
      once_paused: "paused: tariff unknown",
      sun_title: "Sun hold-back",
      sun_expected: "Sun expected",
      grid_until: "Grid charge until",
      sun_target: "Charge target",
      sun_need: "Needed to target",
      sun_capacity: "Battery",
      sun_needed_by: "Car needed by",
      sun_share: "Share counted on",
      sun_share_learned: "forecast, learned from {days} days",
      sun_share_default: "default, still learning",
      sun_share_tuned: "tuned on {nights} nights",
      sun_tuned: "Self-tuning would use",
      sun_tuned_level_car_day: "this car, this kind of day",
      sun_tuned_level_car: "this car",
      sun_tuned_level_charger: "all cars",
      sun_tuning_learning: "self-tuning: still collecting nights, the forecast share is used",
      sun_tuning_no_connected_sensor: "self-tuning needs a connected sensor; the forecast share is used",
      sun_status_no_capacity: "no grid limit: battery capacity missing or no car connected",
      sun_status_no_forecast: "no solar forecast",
      sun_status_learning: "still learning the house load",
      sun_details: "Details",
      sun_hour: "Hour",
      sun_solar: "Sun",
      sun_house: "House",
      sun_presence: "Car home",
      sun_counted: "Counted",
      sun_day: "Day",
      sun_planned: "Planned",
      sun_offered: "Offered",
      sun_short: "Short",
      sun_no_review: "No nights reviewed yet.",
      recent: "Recent decisions",
      no_log: "No decisions logged since the last restart.",
      repairs: "open repairs",
      repair: "open repair",
      unavailable: "Unavailable",
      for: "for",
      label_entry: "EMS entry",
      label_title: "Title",
      label_modes: "Show mode buttons",
      label_log: "Show recent decisions",
      label_entries: "Number of decisions",
    },
    nl: {
      loading: "Laden…",
      no_entry: "Geen Energy Management System gevonden.",
      old_backend: "De integratie antwoordt de kaart niet. Herstart Home Assistant na het updaten.",
      spare: "Vrij",
      managed: "Beheerd",
      auto: "Automatisch schakelen",
      quarter: "Kwartiervermogen",
      estimate: "Schatting",
      shed: "Afschakelen",
      high: "Hoog",
      critical: "Kritiek",
      month_peak: "Maandpiek",
      left: "resterend",
      room: "Ruimte voor de rest van het kwartier",
      over_high: "Hoog",
      over_critical: "Kritiek",
      over_room: "met gemiddeld hoogstens {room} kW voor de rest van het kwartier blijf je onder de maandpiek van {peak} kW.",
      over_now_too_much: "Nu {power} kW: {reduce} kW te veel.",
      over_now_fits: "Nu {power} kW: dat past.",
      over_lost: "de maandpiek van {peak} kW is dit kwartier niet meer te houden. Elke kW minder verlaagt de nieuwe piek nog.",
      no_appliances: "Geen toestellen ingesteld.",
      setpoint: "instelwaarde",
      of: "van",
      not_consuming: "Ingeschakeld maar verbruikt niets",
      force_below: "geforceerd laden onder",
      car: "Auto",
      once_title: "Eenmalig laden",
      once_waiting_off_peak: "gepland bij daltarief",
      once_waiting_car: "wacht op de auto",
      once_paused: "gepauzeerd: tarief onbekend",
      sun_title: "Zon-reservering",
      sun_expected: "Verwachte zon",
      grid_until: "Net laden tot",
      sun_target: "Laaddoel",
      sun_need: "Nodig tot laaddoel",
      sun_capacity: "Batterij",
      sun_needed_by: "Auto nodig tegen",
      sun_share: "Aandeel dat meetelt",
      sun_share_learned: "prognose, geleerd uit {days} dagen",
      sun_share_default: "standaardwaarde, leert nog",
      sun_share_tuned: "afgesteld op {nights} nachten",
      sun_tuned: "Zelflerend zou gebruiken",
      sun_tuned_level_car_day: "deze auto, dit soort dag",
      sun_tuned_level_car: "deze auto",
      sun_tuned_level_charger: "alle auto's",
      sun_tuning_learning: "zelflerend: verzamelt nog nachten, het prognose-aandeel wordt gebruikt",
      sun_tuning_no_connected_sensor: "zelflerend heeft een verbonden-sensor nodig; het prognose-aandeel wordt gebruikt",
      sun_status_no_capacity: "geen netlimiet: batterijcapaciteit ontbreekt of geen auto aangesloten",
      sun_status_no_forecast: "geen zonneprognose",
      sun_status_learning: "huisverbruik wordt nog geleerd",
      sun_details: "Details",
      sun_hour: "Uur",
      sun_solar: "Zon",
      sun_house: "Huis",
      sun_presence: "Auto thuis",
      sun_counted: "Geteld",
      sun_day: "Dag",
      sun_planned: "Gepland",
      sun_offered: "Aangeboden",
      sun_short: "Tekort",
      sun_no_review: "Nog geen nachten beoordeeld.",
      recent: "Recente beslissingen",
      no_log: "Geen beslissingen gelogd sinds de laatste herstart.",
      repairs: "open herstellingen",
      repair: "open herstelling",
      unavailable: "Niet beschikbaar",
      for: "sinds",
      label_entry: "EMS",
      label_title: "Titel",
      label_modes: "Modusknoppen tonen",
      label_log: "Recente beslissingen tonen",
      label_entries: "Aantal beslissingen",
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

  const clamp01 = (value) => Math.max(0, Math.min(1, value));

  /** Which colour family a reason belongs to. */
  const tone = (reason, on) => {
    if (!reason) return "idle";
    if (reason.startsWith("critical_")) return "crit";
    if (reason.startsWith("peak_") || reason === "measurement_lost") return "peak";
    if (reason === "sun_holdback") return "wait";
    if (reason === "start_delayed" || reason === "stop_delayed" || reason === "warming_up") return "wait";
    if (reason === "unmanaged" || reason === "auto_switching_off") return "idle";
    return on ? "on" : "off";
  };

  const STYLE = `
    :host { display: block; }
    ha-card { padding: 16px; }
    .part { display: contents; }
    .head { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
    .title { font-size: 1.25rem; font-weight: 500; flex: 1 1 auto; min-width: 0; }
    .chip { font-size: 0.85rem; color: var(--secondary-text-color); white-space: nowrap; }
    .chip b { color: var(--primary-text-color); font-weight: 500; }
    button { font: inherit; cursor: pointer; }
    .auto {
      border: 1px solid var(--divider-color); border-radius: 16px; padding: 4px 12px;
      background: none; color: var(--secondary-text-color); font-size: 0.85rem;
    }
    .auto.on { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
    .section { margin-top: 16px; }
    .label { font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--secondary-text-color); margin-bottom: 6px; display: flex; justify-content: space-between; gap: 8px; }
    .label span:last-child { text-transform: none; letter-spacing: 0; }
    .track { position: relative; height: 14px; border-radius: 7px; background: var(--divider-color); }
    .fill { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 7px; background: var(--primary-color); }
    .fill.warn { background: var(--warning-color, #ffa600); }
    .fill.bad { background: var(--error-color, #db4437); }
    .mark { position: absolute; top: -3px; bottom: -3px; width: 2px; background: var(--primary-text-color); opacity: 0.55; }
    .mark.high { background: var(--warning-color, #ffa600); opacity: 1; }
    .mark.critical { background: var(--error-color, #db4437); opacity: 1; }
    .legend { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 6px; font-size: 0.85rem; color: var(--secondary-text-color); }
    .legend b { color: var(--primary-text-color); font-weight: 500; }
    .over { margin-top: 8px; padding: 8px 10px; border-radius: 8px; font-size: 0.9rem; line-height: 1.35;
      border-left: 4px solid var(--warning-color, #ffa600); background: rgba(255, 166, 0, 0.12); }
    .over.critical { border-left-color: var(--error-color, #db4437); background: rgba(219, 68, 55, 0.12); }
    .app { padding: 12px 0; border-top: 1px solid var(--divider-color); }
    .app:first-child { border-top: none; padding-top: 0; }
    .row { display: flex; align-items: center; gap: 8px; }
    .dot { width: 10px; height: 10px; border-radius: 50%; flex: 0 0 auto; background: var(--disabled-text-color, #9e9e9e); }
    .dot.on { background: var(--success-color, #43a047); }
    .dot.peak { background: var(--warning-color, #ffa600); }
    .dot.crit { background: var(--error-color, #db4437); }
    .dot.wait { background: var(--info-color, #039be5); }
    .name { font-weight: 500; flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .power { color: var(--secondary-text-color); white-space: nowrap; }
    .status { margin: 2px 0 8px 18px; font-size: 0.9rem; }
    .status .muted, .extra, .amps { color: var(--secondary-text-color); }
    .amps { font-size: 0.8rem; margin: 4px 0 0 18px; }
    .app .track { height: 8px; border-radius: 4px; margin-left: 18px; }
    .app .fill { border-radius: 4px; background: var(--success-color, #43a047); }
    .app .fill.peak { background: var(--warning-color, #ffa600); }
    .app .fill.crit { background: var(--error-color, #db4437); }
    .modes { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 0 18px; }
    .mode {
      border: 1px solid var(--divider-color); border-radius: 14px; padding: 3px 10px;
      background: none; color: var(--primary-text-color); font-size: 0.8rem;
    }
    .mode.active { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
    .extra { font-size: 0.8rem; margin: 8px 0 0 18px; }
    .sun { margin: 10px 0 0 18px; font-size: 0.8rem; }
    .sun .head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .sun .head .title { font-weight: 500; font-size: 0.85rem; margin-right: 4px; }
    .sun .muted { color: var(--secondary-text-color); }
    .sun .note { color: var(--secondary-text-color); margin-top: 4px; }
    .sun .facts { display: grid; grid-template-columns: repeat(auto-fill, minmax(130px, 1fr)); gap: 4px 12px; margin-top: 6px; }
    .sun .facts span { color: var(--secondary-text-color); display: block; }
    .sun .facts b { font-weight: 500; }
    .sun .toggle { border: none; background: none; padding: 0; margin-top: 6px; color: var(--primary-color); font-size: 0.8rem; cursor: pointer; }
    .sun table { border-collapse: collapse; width: 100%; margin-top: 4px; font-variant-numeric: tabular-nums; }
    .sun th { text-align: right; font-weight: 500; color: var(--secondary-text-color); padding: 1px 0 1px 8px; }
    .sun td { text-align: right; padding: 1px 0 1px 8px; }
    .sun th:first-child, .sun td:first-child { text-align: left; padding-left: 0; }
    .warn-line { color: var(--error-color, #db4437); font-size: 0.85rem; margin: 6px 0 0 18px; }
    .log { font-size: 0.85rem; }
    .log div { display: flex; gap: 8px; padding: 2px 0; }
    .log time { color: var(--secondary-text-color); flex: 0 0 auto; font-variant-numeric: tabular-nums; }
    .log .who { font-weight: 500; flex: 0 0 auto; }
    .log .what { flex: 1 1 auto; min-width: 0; }
    .log .amp { color: var(--secondary-text-color); flex: 0 0 auto; }
    .issues { display: block; margin-top: 12px; color: var(--error-color, #db4437); font-size: 0.9rem; text-decoration: none; }
    .empty { color: var(--secondary-text-color); font-size: 0.9rem; }
  `;

  class EmsCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._layout = null;
      this._activity = null;
      this._error = null;
      this._frame = null;      // which blocks the frame was built for
      this._partHtml = {};     // key -> the html its holder shows
      this._holders = {};      // key -> the holder element
      this._layoutAt = 0;
      this._activityAt = 0;
      this._activityKey = null;
      this._busy = { layout: false, activity: false };
      this._sunOpen = new Set();   // appliances whose sun details are unfolded
      this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
    }

    static getStubConfig() {
      return {};
    }

    static getConfigForm() {
      const label = (schema, hass) => {
        const t = TEXT[(hass && hass.locale && hass.locale.language) || "en"] || TEXT.en;
        return {
          entry_id: t.label_entry,
          title: t.label_title,
          show_modes: t.label_modes,
          show_log: t.label_log,
          log_entries: t.label_entries,
        }[schema.name];
      };
      return {
        schema: [
          { name: "entry_id", selector: { config_entry: { integration: DOMAIN } } },
          { name: "title", selector: { text: {} } },
          { name: "show_modes", selector: { boolean: {} } },
          { name: "show_log", selector: { boolean: {} } },
          { name: "log_entries", selector: { number: { min: 1, max: 30, mode: "box" } } },
        ],
        computeLabel: label,
      };
    }

    setConfig(config) {
      this._config = { show_modes: true, show_log: true, log_entries: 8, ...(config || {}) };
      this._layout = null;
      this._activity = null;
      this._layoutAt = 0;
      this._activityAt = 0;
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
      const apps = this._entry ? this._entry.appliances.length : 1;
      return 3 + apps * 2 + (this._config.show_log ? 3 : 0);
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
      if (!this._hass) return;
      const now = Date.now();
      if (!this._busy.layout && now - this._layoutAt > LAYOUT_REFRESH_MS) {
        this._loadLayout();
      }
      const entry = this._entry;
      if (!entry) return;
      // The log only grows when a decision changes: fetch on a change of any
      // appliance's status, and now and then for a setpoint that moved.
      const key = entry.appliances
        .map((app) => {
          const status = this._state(app.entities.status);
          return status ? status.state + "|" + status.attributes.setpoint_amps : "";
        })
        .join(";");
      if (
        !this._busy.activity &&
        (key !== this._activityKey || now - this._activityAt > ACTIVITY_REFRESH_MS)
      ) {
        this._activityKey = key;
        this._loadActivity(entry.entry_id);
      }
    }

    async _loadLayout() {
      this._busy.layout = true;
      this._layoutAt = Date.now();
      try {
        const result = await this._hass.callWS({ type: DOMAIN + "/layout" });
        this._layout = result.entries || [];
        this._error = null;
      } catch (err) {
        if (!this._layout) this._error = "old_backend";
      }
      this._busy.layout = false;
      this._refresh();
      this._render();
    }

    async _loadActivity(entryId) {
      this._busy.activity = true;
      this._activityAt = Date.now();
      try {
        this._activity = await this._hass.callWS({
          type: DOMAIN + "/activity",
          entry_id: entryId,
          limit: Math.max(1, Math.min(30, Number(this._config.log_entries) || 8)),
        });
      } catch (err) {
        this._activity = this._activity || { log: [], issues: [] };
      }
      this._busy.activity = false;
      this._render();
    }

    // ---- actions ------------------------------------------------------------

    _onClick(event) {
      const target = event.target.closest("[data-action]");
      if (!target || !this._hass) return;
      const action = target.dataset.action;
      if (action === "sun-details") {
        const id = target.dataset.app;
        if (this._sunOpen.has(id)) this._sunOpen.delete(id);
        else this._sunOpen.add(id);
        this._render();
        return;
      }
      if (action === "mode") {
        this._hass.callService("select", "select_option", {
          entity_id: target.dataset.entity,
          option: target.dataset.mode,
        });
      } else if (action === "auto") {
        this._hass.callService("switch", "toggle", { entity_id: target.dataset.entity });
      } else if (action === "more") {
        this.dispatchEvent(new CustomEvent("hass-more-info", {
          bubbles: true,
          composed: true,
          detail: { entityId: target.dataset.entity },
        }));
      }
    }

    // ---- formatting ---------------------------------------------------------

    _number(value, digits) {
      if (value === null || value === undefined || !Number.isFinite(Number(value))) return "–";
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

    _display(stateObj) {
      if (!stateObj) return "–";
      if (this._hass.formatEntityState) return this._hass.formatEntityState(stateObj);
      const unit = stateObj.attributes.unit_of_measurement;
      return unit ? stateObj.state + " " + unit : stateObj.state;
    }

    _reasonText(reason) {
      const key = `component.${DOMAIN}.entity.sensor.appliance_status.state.${reason}`;
      return (this._hass.localize && this._hass.localize(key)) || reason;
    }

    _modeText(mode) {
      const key = `component.${DOMAIN}.entity.select.appliance_mode.state.${mode}`;
      return (this._hass.localize && this._hass.localize(key)) || mode;
    }

    _onceText(choice) {
      const key = `component.${DOMAIN}.entity.select.charge_once.state.${choice}`;
      return (this._hass.localize && this._hass.localize(key)) || choice;
    }

    _sunModeText(mode) {
      const key = `component.${DOMAIN}.entity.select.sun_holdback.state.${mode}`;
      return (this._hass.localize && this._hass.localize(key)) || mode;
    }

    // Weekday and clock time of a moment, e.g. "do 14:00".
    _dayTime(iso) {
      const date = new Date(iso);
      if (Number.isNaN(date.getTime())) return String(iso);
      const lang = (this._hass && this._hass.locale && this._hass.locale.language) || "en";
      let day = "";
      try {
        day = date.toLocaleDateString(lang, { weekday: "short" }) + " ";
      } catch (err) {
        day = "";
      }
      return day + this._clockTime(iso);
    }

    _duration(seconds) {
      const total = Math.max(0, Math.round(seconds));
      const minutes = Math.floor(total / 60);
      return minutes + ":" + String(total % 60).padStart(2, "0");
    }

    _ago(iso) {
      const then = Date.parse(iso);
      if (!Number.isFinite(then)) return "";
      const minutes = Math.max(0, Math.floor((Date.now() - then) / 60000));
      if (minutes < 1) return "";
      if (minutes < 60) return minutes + " min";
      const hours = Math.floor(minutes / 60);
      if (hours < 24) return hours + " h " + (minutes % 60) + " min";
      return Math.floor(hours / 24) + " d";
    }

    _clockTime(iso) {
      const date = new Date(iso);
      if (Number.isNaN(date.getTime())) return "";
      return String(date.getHours()).padStart(2, "0") + ":" + String(date.getMinutes()).padStart(2, "0");
    }

    // ---- rendering ----------------------------------------------------------

    // The frame (style, ha-card and one holder per block) is built once.
    // After that only the blocks whose content changed are replaced: the
    // rest of the card stays in the page as it is. Replacing the whole card
    // on every update took away the element the browser keeps the scroll
    // position on, and a scrolled dashboard jumped with each update.
    _render() {
      const parts = this._parts();
      const frame = parts.map(([key]) => key).join("|");
      if (frame !== this._frame) {
        this._frame = frame;
        this._partHtml = {};
        this._holders = {};
        this.shadowRoot.innerHTML =
          `<style>${STYLE}</style><ha-card>` +
          parts.map(([key]) => `<div class="part" data-part="${key}"></div>`).join("") +
          `</ha-card>`;
        this.shadowRoot.querySelectorAll(".part").forEach((node) => {
          this._holders[node.dataset.part] = node;
        });
      }
      for (const [key, html] of parts) {
        if (this._partHtml[key] === html) continue;
        this._partHtml[key] = html;
        const holder = this._holders[key];
        if (holder) holder.innerHTML = html;
      }
    }

    // The card's blocks as [key, html]. The keys are the same on every
    // update (an empty block keeps its holder), so the frame is not rebuilt.
    _parts() {
      const t = this._t;
      const message = (text) => [["message", `<div class="empty">${esc(text)}</div>`]];
      if (!this._hass) return message(t.loading);
      if (this._error) return message(t[this._error]);
      if (!this._layout) return message(t.loading);
      const entry = this._entry;
      if (!entry) return message(t.no_entry);
      return [
        ["head", this._header(entry)],
        ["quarter", this._quarter(entry)],
        ["appliances", this._appliances(entry)],
        ["log", this._config.show_log ? this._log() : ""],
        ["issues", this._issues()],
      ];
    }

    _header(entry) {
      const t = this._t;
      const e = entry.entities;
      const chip = (label, power, amps) => {
        const p = this._state(power);
        const a = this._state(amps);
        if (!p && !a) return "";
        const parts = [];
        if (p) parts.push(esc(this._display(p)));
        if (a) parts.push(esc(this._display(a)));
        return `<span class="chip">${esc(label)} <b>${parts.join(" · ")}</b></span>`;
      };
      const auto = this._state(e.auto_switching);
      const autoButton = auto
        ? `<button class="auto ${auto.state === "on" ? "on" : ""}" data-action="auto"
             data-entity="${esc(e.auto_switching)}">${esc(t.auto)}</button>`
        : "";
      return `<div class="head">
        <div class="title">${esc(this._config.title || entry.title)}</div>
        ${chip(t.spare, e.spare_power, e.spare_amps)}
        ${chip(t.managed, e.managed_power, e.managed_amps)}
        ${autoButton}
      </div>`;
    }

    _quarter(entry) {
      const t = this._t;
      const e = entry.entities;
      const estimate = num(this._state(e.estimate));
      const high = num(this._state(e.high_limit));
      if (estimate === null || high === null) return "";
      const critical = num(this._state(e.critical_limit));
      const shed = num(this._state(e.shed_limit));
      const monthMax = num(this._state(e.month_max));
      const ceiling = num(this._state(e.projected_ceiling));
      const scale = Math.max(estimate, high, critical || 0, monthMax || 0) * 1.1 || 1;
      const pct = (value) => (clamp01(value / scale) * 100).toFixed(1) + "%";
      const level = estimate >= high ? "bad" : shed !== null && estimate >= shed ? "warn" : "";
      const mark = (value, cls) =>
        value === null ? "" : `<div class="mark ${cls}" style="left:${pct(value)}"></div>`;
      const item = (label, value) =>
        value === null ? "" : `<span>${esc(label)} <b>${this._number(value, 2)} kW</b></span>`;
      const left = QUARTER_SECONDS - (Math.floor(Date.now() / 1000) % QUARTER_SECONDS);
      const over = this._overLimit(entry, monthMax);
      return `<div class="section">
        <div class="label"><span>${esc(t.quarter)}</span><span>${this._duration(left)} ${esc(t.left)}</span></div>
        <div class="track">
          <div class="fill ${level}" style="width:${pct(estimate)}"></div>
          ${mark(shed, "shed")}${mark(high, "high")}${mark(critical, "critical")}
        </div>
        <div class="legend">
          ${item(t.estimate, estimate)}${item(t.shed, shed)}${item(t.high, high)}
          ${item(t.critical, critical)}${item(t.month_peak, monthMax)}
        </div>
        <div class="legend">${
          // Always there, so the card keeps its height in the first minute
          // of a quarter, when there is no figure yet.
          ceiling === null ? `<span>${esc(t.room)} <b>–</b></span>` : item(t.room, ceiling)
        }</div>
        ${over}
      </div>`;
    }

    // Once High or Critical is on: what the house may still draw to stay
    // under the month peak, and how much the current draw is over that.
    _overLimit(entry, monthMax) {
      const t = this._t;
      const e = entry.entities;
      const isOn = (id) => { const s = this._state(id); return !!s && s.state === "on"; };
      const critical = isOn(e.demand_critical);
      if (!critical && !isOn(e.demand_high)) return "";
      const roomState = this._state(e.peak_ceiling);
      const room = num(roomState);
      if (room === null || monthMax === null) return "";
      const attrs = (roomState && roomState.attributes) || {};
      const power = typeof attrs.power === "number" ? attrs.power : null;
      const reduce = typeof attrs.reduce_by === "number" ? attrs.reduce_by : null;
      const fill = (text, values) =>
        text.replace(/\{(\w+)\}/g, (_, key) => `<b>${this._number(values[key], 2)}</b>`);
      const values = { room, peak: monthMax, power, reduce };
      let text = room > 0 ? fill(t.over_room, values) : fill(t.over_lost, values);
      if (room > 0 && power !== null && reduce !== null) {
        text += " " + fill(reduce > 0 ? t.over_now_too_much : t.over_now_fits, values);
      }
      const label = critical ? t.over_critical : t.over_high;
      return `<div class="over ${critical ? "critical" : "high"}"><b>${esc(label)}:</b> ${text}</div>`;
    }

    _appliances(entry) {
      if (!entry.appliances.length) {
        return `<div class="section empty">${esc(this._t.no_appliances)}</div>`;
      }
      return `<div class="section">${entry.appliances
        .map((app) => this._appliance(entry, app))
        .join("")}</div>`;
    }

    _appliance(entry, app) {
      const t = this._t;
      const e = app.entities;
      const status = this._state(e.status);
      const attrs = (status && status.attributes) || {};
      const known = status && status.state !== "unavailable" && status.state !== "unknown";
      const reason = known ? status.state : null;
      const kind = tone(reason, attrs.on);

      const power = this._state(e.power);
      const powerText = power ? esc(this._display(power)) : "";

      let statusText = known ? esc(this._display(status)) : esc(t.unavailable);
      const since = known ? this._ago(attrs.since) : "";
      if (since) statusText += ` <span class="muted">· ${esc(t.for)} ${esc(since)}</span>`;
      if (known && attrs.wait_seconds) {
        statusText += ` <span class="muted">(${this._duration(attrs.wait_seconds)})</span>`;
      }

      // Draw against the setpoint range of the appliance's own number entity.
      const setpointEntity = this._state(e.setpoint);
      const setAttrs = (setpointEntity && setpointEntity.attributes) || {};
      // An on/off appliance has no setpoint entity: its fixed current is the
      // whole scale.
      const fixed = Number(app.fixed_current) > 0 ? Number(app.fixed_current) : null;
      const max = Number.isFinite(Number(setAttrs.max)) ? Number(setAttrs.max) : fixed;
      const min = Number.isFinite(Number(setAttrs.min)) ? Number(setAttrs.min) : null;
      const setpoint = attrs.setpoint_amps ?? (attrs.on ? num(setpointEntity) : null);
      const draw = attrs.on ? attrs.draw_amps ?? null : null;
      let bar = "";
      if (max) {
        const pct = (value) => (clamp01(value / max) * 100).toFixed(1) + "%";
        const fillTone = kind === "peak" || kind === "crit" ? kind : "";
        const parts = [];
        if (draw !== null) parts.push(`${this._number(draw, 1)} A`);
        if (min !== null) parts.push(`${esc(t.of)} ${this._number(min, 0)}–${this._number(max, 0)} A`);
        else if (fixed !== null) parts.push(`${esc(t.of)} ${this._number(fixed, 1)} A`);
        if (setpoint !== null && setpoint !== undefined) {
          parts.push(`${esc(t.setpoint)} ${this._number(setpoint, 1)} A`);
        }
        bar = `<div class="track">
            <div class="fill ${fillTone}" style="width:${pct(draw || 0)}"></div>
            ${min === null ? "" : `<div class="mark" style="left:${pct(min)}"></div>`}
            ${setpoint === null || setpoint === undefined ? "" : `<div class="mark high" style="left:${pct(setpoint)}"></div>`}
          </div>
          <div class="amps">${parts.join(" · ")}</div>`;
      }

      let modes = "";
      const mode = this._state(e.mode);
      if (this._config.show_modes && mode) {
        const options = (mode.attributes && mode.attributes.options) || entry.modes || [];
        modes = `<div class="modes">${options
          .map((option) => `<button class="mode ${option === mode.state ? "active" : ""}"
              data-action="mode" data-entity="${esc(e.mode)}" data-mode="${esc(option)}">${esc(this._modeText(option))}</button>`)
          .join("")}</div>`;
      }

      const extras = [];
      const soc = this._state(e.soc);
      // The car's own name where the charger knows which one is plugged in.
      const carName = (status && status.attributes && status.attributes.car) || t.car;
      if (soc && num(soc) !== null) extras.push(`${esc(carName)} ${esc(this._display(soc))}`);
      else if (carName !== t.car) extras.push(esc(carName));
      const below = this._state(e.force_charge_below);
      if (below && num(below)) extras.push(`${esc(t.force_below)} ${esc(this._display(below))}`);
      const extra = extras.length ? `<div class="extra">${extras.join(" · ")}</div>` : "";

      const notConsuming = this._state(e.not_consuming);
      const warning = notConsuming && notConsuming.state === "on"
        ? `<div class="warn-line">${esc(t.not_consuming)}</div>`
        : "";

      return `<div class="app">
        <div class="row">
          <span class="dot ${kind}"></span>
          <span class="name" data-action="more" data-entity="${esc(e.status || "")}">${esc(app.name)}</span>
          <span class="power">${powerText}</span>
        </div>
        <div class="status">${statusText}</div>
        ${bar}${warning}${modes}${extra}${this._chargeOnce(app)}${this._sun(app)}
      </div>`;
    }

    // Charge once: the buttons, and what a requested charge is waiting for.
    // While it runs the status line says so.
    _chargeOnce(app) {
      const t = this._t;
      const e = app.entities;
      const select = this._state(e.charge_once);
      if (!select) return "";
      const choice = select.state;
      const asked = choice === "now" || choice === "next_off_peak";
      const mode = this._state(e.mode);
      // Not offered for an appliance EMS leaves alone.
      if (mode && mode.state === "unmanaged") return "";
      let buttons = "";
      if (this._config.show_modes) {
        const options = (select.attributes && select.attributes.options) || [];
        buttons = options
          .map((option) => `<button class="mode ${option === choice ? "active" : ""}"
              data-action="mode" data-entity="${esc(e.charge_once)}" data-mode="${esc(option)}">${esc(this._onceText(option))}</button>`)
          .join("");
      } else if (asked) {
        buttons = `<span class="muted">${esc(this._onceText(choice))}</span>`;
      } else {
        return "";
      }
      const phase = select.attributes && select.attributes.phase;
      let note = "";
      if (asked && phase === "waiting") {
        note = choice === "next_off_peak" ? t.once_waiting_off_peak : t.once_waiting_car;
      } else if (asked && phase === "paused") {
        note = t.once_paused;
      }
      return `<div class="sun">
        <div class="head"><span class="title">${esc(t.once_title)}</span>${buttons}</div>
        ${note ? `<div class="note">${esc(note)}</div>` : ""}
      </div>`;
    }

    // Sun hold-back: the switch, why there is or is no plan, the plan's
    // figures, and (unfolded) the hour-by-hour working and the daily review.
    _sun(app) {
      const t = this._t;
      const e = app.entities;
      const sun = this._state(e.expected_sun);
      const select = this._state(e.sun_holdback);
      if (!sun && !select) return "";
      const a = (sun && sun.attributes) || {};
      const mode = (select && select.state) || a.mode || "off";

      let buttons = "";
      if (this._config.show_modes && select) {
        const options = (select.attributes && select.attributes.options) || [];
        buttons = options
          .map((option) => `<button class="mode ${option === mode ? "active" : ""}"
              data-action="mode" data-entity="${esc(e.sun_holdback)}" data-mode="${esc(option)}">${esc(this._sunModeText(option))}</button>`)
          .join("");
      } else if (mode !== "off") {
        buttons = `<span class="muted">${esc(this._sunModeText(mode))}</span>`;
      }
      const head = `<div class="head"><span class="title">${esc(t.sun_title)}</span>${buttons}</div>`;
      if (mode === "off" || !sun) return `<div class="sun">${head}</div>`;

      // Why there is no plan; or, in `auto`, why the share is not the tuned one.
      const note = t["sun_status_" + a.status]
        || (mode === "auto" && a.tuning !== "ok" ? t["sun_tuning_" + a.tuning] : undefined);
      const fact = (label, value) =>
        value === null ? "" : `<div><span>${esc(label)}</span><b>${value}</b></div>`;
      const has = (value) => value !== null && value !== undefined;
      // `share` since the self-tuning; `forecast_share` from an older backend.
      const shareNow = has(a.share) ? a.share : a.forecast_share;
      const facts = [
        fact(t.sun_expected, num(sun) === null ? null : `${this._number(num(sun), 1)} kWh`),
        fact(t.grid_until, has(a.grid_charge_until) ? `${this._number(a.grid_charge_until, 0)} %` : null),
        fact(t.sun_target, has(a.target) ? `${this._number(a.target, 0)} %` : null),
        fact(t.sun_need, has(a.need_kwh) ? `${this._number(a.need_kwh, 1)} kWh` : null),
        fact(t.sun_capacity, has(a.capacity_kwh) ? `${this._number(a.capacity_kwh, 1)} kWh` : null),
        fact(t.sun_needed_by, a.needed_by ? esc(this._dayTime(a.needed_by)) : null),
        fact(t.sun_share, has(shareNow)
          ? `${this._number(shareNow * 100, 0)} % <span class="muted">(${esc(
              a.share_source === "tuned"
                ? t.sun_share_tuned.replace("{nights}", a.tuned_nights)
                : a.forecast_share_learned
                  ? t.sun_share_learned.replace("{days}", a.forecast_days)
                  : t.sun_share_default)})</span>`
          : null),
        // In shadow and on: what the self-tuning would count on instead.
        fact(t.sun_tuned, mode !== "auto" && has(a.tuned_share)
          ? `${this._number(a.tuned_share * 100, 0)} % <span class="muted">(${esc(
              t["sun_tuned_level_" + a.tuned_level] || "")})</span>`
          : null),
      ].join("");

      const hours = (a.hours || []).filter((h) => h.solar_kwh > 0 || h.counted_kwh > 0);
      const review = a.review || [];
      let details = "";
      if (hours.length || review.length) {
        const id = app.id || app.name;
        const open = this._sunOpen.has(id);
        details = `<button class="toggle" data-action="sun-details" data-app="${esc(id)}">${open ? "▾" : "▸"} ${esc(t.sun_details)}</button>`;
        if (open) {
          if (hours.length) {
            details += `<table><tr><th>${esc(t.sun_hour)}</th><th>${esc(t.sun_solar)}</th><th>${esc(t.sun_house)}</th><th>${esc(t.sun_presence)}</th><th>${esc(t.sun_counted)}</th></tr>${hours
              .map((h) => `<tr><td>${esc(this._dayTime(h.hour))}</td>
                <td>${this._number(h.solar_kwh, 2)} kWh</td>
                <td>${has(h.house_kw) ? this._number(h.house_kw, 2) + " kW" : "–"}</td>
                <td>${has(h.presence) ? this._number(h.presence * 100, 0) + " %" : "–"}</td>
                <td>${this._number(h.counted_kwh, 2)} kWh</td></tr>`)
              .join("")}</table>`;
          }
          details += review.length
            ? `<table><tr><th>${esc(t.sun_day)}</th><th>${esc(t.sun_planned)}</th><th>${esc(t.sun_offered)}</th><th>${esc(t.sun_short)}</th></tr>${review
                .map((r) => `<tr><td>${esc(r.day)}</td>
                  <td>${this._number(r.planned_kwh, 1)} kWh</td>
                  <td>${this._number(r.offered_kwh, 1)} kWh</td>
                  <td>${this._number(r.short_kwh, 1)} kWh</td></tr>`)
                .join("")}</table>`
            : `<div class="note">${esc(t.sun_no_review)}</div>`;
        }
      }
      return `<div class="sun">${head}
        ${note ? `<div class="note">${esc(note)}</div>` : ""}
        ${facts ? `<div class="facts">${facts}</div>` : ""}
        ${details}
      </div>`;
    }

    _log() {
      const t = this._t;
      const log = (this._activity && this._activity.log) || [];
      const rows = log.length
        ? log.map((entry) => `<div>
            <time>${esc(this._clockTime(entry.time))}</time>
            <span class="who">${esc(entry.appliance)}</span>
            <span class="what">${esc(this._reasonText(entry.reason))}</span>
            <span class="amp">${entry.setpoint === null || entry.setpoint === undefined ? "" : this._number(entry.setpoint, 1) + " A"}</span>
          </div>`).join("")
        : `<div class="empty">${esc(t.no_log)}</div>`;
      return `<div class="section">
        <div class="label"><span>${esc(t.recent)}</span><span></span></div>
        <div class="log">${rows}</div>
      </div>`;
    }

    _issues() {
      const issues = (this._activity && this._activity.issues) || [];
      if (!issues.length) return "";
      const t = this._t;
      return `<a class="issues" href="/config/repairs">⚠ ${issues.length} ${esc(issues.length === 1 ? t.repair : t.repairs)}</a>`;
    }
  }

  if (!customElements.get("ems-card")) {
    customElements.define("ems-card", EmsCard);
  }
  window.customCards = window.customCards || [];
  if (!window.customCards.some((card) => card.type === "ems-card")) {
    window.customCards.push({
      type: "ems-card",
      name: "EMS",
      description: "Energy Management System: quarter-hour demand, appliances and why each is on or off.",
      preview: false,
      documentationURL: "https://github.com/bwynants/hass-ems",
    });
  }
})();
