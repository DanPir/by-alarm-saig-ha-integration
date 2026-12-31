/**
 * byalarm-card.js
 *
 * Wrapper attorno alla card nativa "tile" + feature "alarm-modes" di Home
 * Assistant: aspetto e dimensioni identici all'originale, con l'aggiunta di
 * tooltip/etichette personalizzate sui pulsanti, un'icona custom per il modo
 * "Perimetrale" e un avviso (icona arancione + elenco zone nel tooltip) sui
 * pulsanti di inserimento quando ci sono zone aperte o in tamper.
 *
 * Nessuna build necessaria: puro JavaScript, caricato direttamente.
 */

class ByAlarmCard extends HTMLElement {
  setConfig(config) {
    if (!config.entity) {
      throw new Error("Devi specificare 'entity' (es. alarm_control_panel.vimar_by_alarm)");
    }
    this._immediate?.reset();
    this._config = config;
    this._legacyLabels = {
      disarmed: "Disinserito",
      armed_home: "Perimetrale (INT)",
      armed_away: "Fuori casa (ON)",
      armed_night: "Notte (PAR)",
    };
    this._buildCard();
  }

  _modeLabels(mapping) {
    if (!mapping) return this._legacyLabels;
    const italian = this._hass.language?.startsWith("it");
    const labels = {
      disarmed: italian ? "Disinserito" : "Disarmed",
      armed_away: italian ? "Fuori casa" : "Away",
      armed_home: italian ? "Casa" : "Home",
      armed_night: italian ? "Notte" : "Night",
      armed_vacation: italian ? "Vacanza" : "Vacation",
      armed_custom_bypass: italian ? "Bypass personalizzato" : "Custom bypass",
    };
    for (const [partial, mode] of Object.entries(mapping)) {
      if (/^Par[A-D]$/.test(partial) && labels[mode]) {
        labels[mode] += ` (${italian ? "Parziale" : "Partial"} ${partial.slice(-1)})`;
      }
    }
    return labels;
  }

  _reviewCompact(state, requirePrompt = false) {
    const id = this._config.entity;
    return confirmPartialAttempt(
      () => this.isConnected && this._config.entity === id && this._hass.states[id], state,
      read => askAboutZones(this, read, state, this._hass.language?.startsWith("it"), this._config.labels),
      requirePrompt
    );
  }

  async _compactSelection(event) {
    // HA can route actions through the dashboard instead of the tile's hass.
    // Capture the option before the native feature handles the selection.
    const state = event.type === "click"
      ? event.composedPath().find(node => node.id?.startsWith("option-armed_"))?.id.slice(7)
      : event.detail?.value;
    const id = this._config.entity;
    const panel = this._hass?.states[id];
    if (!state || state === "disarmed" || panel?.state !== "disarmed" ||
        !panel.attributes.partial_mode_mapping || !byAlarmModes(panel).includes(state)) return;
    event.stopImmediatePropagation();
    event.preventDefault();
    try {
      await this._armCompact(id, state, ["alarm_control_panel", alarmActions[state][0], { entity_id: id }]);
    } catch (error) {
      const message = error.message || (this._hass.language?.startsWith("it") ? "Comando rifiutato" : "Command rejected");
      this.dispatchEvent(new CustomEvent("hass-notification", {
        bubbles: true, composed: true, detail: { message }
      }));
    }
  }

  async _armCompact(id, state, args) {
    if (this._reviewing) return;
    this._reviewing = true;
    try {
      const valid = () => {
        const latest = this._hass.states[id];
        return this.isConnected && this._config.entity === id &&
          latest?.state === "disarmed" && byAlarmModes(latest).includes(state);
      };
      const send = decision => decision === true ? this._hass.callService(...args) :
        this._hass.callService("byalarm_saig", "arm_with_exclusions",
          { entity_id: id, immediate: false, ...decision });
      const decision = await this._reviewCompact(state);
      if (!decision || !valid()) return;
      try {
        return await send(decision);
      } catch (error) {
        // A zone push can arrive after the tap. Never retry automatically.
        if (decision !== true || !valid() ||
            !(/^arm_rejected_(late|active)_zones$/.test(error.translation_key) ||
              /\berrore? 23\b/i.test(error.message))) throw error;
        const choice = await this._reviewCompact(state, true);
        if (choice == null) throw error;
        if (choice && valid()) return await send(choice);
      }
    } finally {
      this._reviewing = false;
    }
  }

  _tileHass(hass) {
    // Scope the service adapter to this one native tile. All other HA
    // controls, disarm calls and PIN-protected entities stay native.
    const id = this._config.entity;
    if (!hass.states[id]?.attributes.partial_mode_mapping) return hass;
    return { ...hass, callService: async (...args) => {
      const [domain, service, data, target] = args;
      const entity = target?.entity_id ?? data?.entity_id;
      const state = Object.keys(alarmActions).find(key => key !== "disarmed" && alarmActions[key][0] === service);
      const panel = this._hass.states[id];
      if (domain !== "alarm_control_panel" || !state ||
          (Array.isArray(entity) ? entity.length !== 1 || entity[0] !== id : entity !== id) ||
          panel?.state !== "disarmed" || !byAlarmModes(panel).includes(state))
        return hass.callService(...args);
      return this._armCompact(id, state, args);
    }};
  }

  async _buildCard() {
    if (this._buildingPromise) return this._buildingPromise;
    this._buildingPromise = (async () => {
      const helpers = await window.loadCardHelpers();
      const tile = {
        type: "tile",
        entity: this._config.entity,
        name: this._config.title,
        features: [{ type: "alarm-modes" }],
      };
      this._innerCard = await helpers.createCardElement(tile);
      for (const type of ["click", "value-changed"]) {
        this._innerCard.addEventListener(type, event => this._compactSelection(event), true);
      }
      if (this._hass) this._innerCard.hass = this._tileHass(this._hass);

      this.innerHTML = "";
      // One HA surface for the native tile, immediate actions and switch.
      const surface = document.createElement("ha-card");
      surface.style.cssText = "display:flex;flex-direction:column;position:relative;" +
        "height:100%;box-sizing:border-box;overflow:hidden;";
      this.appendChild(surface);
      this._innerCard.style.cssText = "flex:1 1 auto;min-height:0;" +
        "--ha-card-background:transparent;--ha-card-border-width:0px;" +
        "--ha-card-border-color:transparent;--ha-card-box-shadow:none;";
      surface.appendChild(this._innerCard);
      this._immediate = bindImmediate(surface, () => this._hass, this._config.entity, active => {
        this._innerCard.setConfig({ ...tile, features: active ? [] : tile.features });
        this._schedulePatch();
      }, true, this._config.icons, state => this._reviewCompact(state));
      this._immediate.update();
      this.style.display = "block";
      this._indicators = document.createElement("div");
      this._indicators.style.cssText = "position:absolute;inset-inline-end:12px;top:17px;" +
        "display:flex;align-items:center;gap:4px;pointer-events:none;white-space:nowrap;" +
        "font-size:12px;font-weight:500;line-height:20px;font-variant-numeric:tabular-nums;";
      surface.appendChild(this._indicators);
      this._clock = document.createElement("span");
      this._clock.hidden = true;
      this._clock.style.cssText = "background:var(--primary-background-color);color:var(--primary-text-color);" +
        "border-radius:12px;padding:2px 6px;";
      this._indicators.appendChild(this._clock);
      this._sizeObserver = new ResizeObserver(() => this._fitIndicators());
      this._observeSize();
      this._updateBadges();
      this._updateClock();

      this._built = true;
      // il componente nativo fa il suo render interno in modo asincrono:
      // aspettiamo un attimo prima di provare a patchare pulsanti/zone, e ci
      // riproviamo periodicamente finche' non troviamo gli elementi giusti.
      this._schedulePatch();
    })();
    return this._buildingPromise;
  }

  _schedulePatch(attempt = 0) {
    clearTimeout(this._patchTimer);
    this._patchTimer = setTimeout(() => {
      const done = this._applyPatches();
      if (!done && attempt < 20) {
        this._schedulePatch(attempt + 1);
      }
    }, 100);
  }

  connectedCallback() {
    this._observeSize();
    this._updateClock();
  }

  _observeSize() {
    if (!this.isConnected || !this._sizeObserver) return;
    this._sizeObserver.observe(this);
    this._sizeObserver.observe(this._indicators);
  }

  _fitIndicators() {
    if (!this._indicators) return;
    const badges = [...this._indicators.children].filter(el => el !== this._clock);
    const budget = this.clientWidth - 180 - (this._clock.hidden ? 0 : this._clock.offsetWidth + 4);
    const room = this._immediate?.fit(budget - badges.length * 28) || 0;
    this._indicators.style.insetInlineEnd = (12 + room) + "px";
    const compact = badges.length * 48 > budget - room;
    for (const badge of badges) {
      badge.firstElementChild.style.display = compact ? "none" : "inline-flex";
    }
    const info = this._innerCard.shadowRoot?.querySelector("ha-tile-info, .info");
    if (info) {
      const width = this._indicators.offsetWidth + room;
      info.style.marginInlineEnd = width ? (width + 8) + "px" : "";
    }
  }

  _updateBadges() {
    if (!this._indicators) return;
    const panel = this._hass?.states[this._config.entity];
    const badges = panel?.attributes?.byalarm_extended_dialog !== true || this._config.show_zones === false ? [] :
      byAlarmBadges(panel, this._hass?.language?.startsWith("it"));
    const nodes = badges.map(({ label, icon, value, color, names }) => {
      const badge = document.createElement("button");
      badge.type = "button";
      badge.style.cssText = "font:inherit;box-sizing:content-box;display:inline-flex;align-items:center;justify-content:center;gap:3px;" +
        "border-radius:12px;min-width:10px;padding:1px 5px;border:1px solid currentColor;" +
        "background:var(--card-background-color);";
      badge.style.color = color;
      badge.style.color = `color-mix(in srgb, ${color} 62%, var(--primary-text-color))`;
      badge.style.background = `color-mix(in srgb, ${color} 12%, var(--card-background-color))`;
      badge.title = [`${label}: ${value}`, ...names].join("\n");
      badge.setAttribute("aria-label", badge.title);
      if (window.matchMedia?.("(any-hover: hover)").matches) {
        badge.style.pointerEvents = "auto";
        badge.style.cursor = "pointer";
      }
      badge.onclick = () => this.dispatchEvent(new CustomEvent("hass-more-info", {
        bubbles: true, composed: true, detail: { entityId: this._config.entity },
      }));
      const symbol = document.createElement("ha-icon");
      symbol.icon = icon;
      symbol.style.cssText = "--mdc-icon-size:14px;align-items:center;pointer-events:none;";
      badge.append(symbol, String(value));
      return badge;
    });
    this._indicators.replaceChildren(...nodes, this._clock);
    this._fitIndicators();
  }

  disconnectedCallback() {
    zonePrompts.get(this)?.cancel();
    this._immediate?.reset();
    this._sizeObserver?.disconnect();
    clearTimeout(this._clockTimer);
    clearTimeout(this._patchTimer);
  }

  _updateClock() {
    clearTimeout(this._clockTimer);
    if (!this._clock || !this.isConnected) return;
    const panel = this._hass?.states[this._config.entity];
    const clock = panel && byAlarmCountdown(panel, Date.now() / 1000);
    if (!clock) {
      this._clock.hidden = true;
      return;
    }
    this._clock.textContent = clock.text;
    const label = this._hass.language?.startsWith("it") ? "Tempo di uscita stimato" : "Estimated exit time";
    this._clock.setAttribute("aria-label", `${label} ${clock.text}`);
    this._clock.hidden = false;
    this._clockTimer = setTimeout(() => this._updateClock(), clock.nextTick);
  }

  set hass(hass) {
    const changed = this._hass?.states[this._config?.entity] !== hass.states[this._config?.entity]
      || this._hass?.language !== hass.language;
    this._hass = hass;
    zonePrompts.get(this)?.update();
    if (changed) {
      this._immediate?.update();
      this._updateBadges();
      this._updateClock();
    }
    if (this._innerCard) {
      this._innerCard.hass = this._tileHass(hass);
    }
    if (this._built) {
      // il componente nativo puo' ri-renderizzare i propri elementi interni
      // ad ogni aggiornamento di stato, perdendo le nostre patch: le
      // riapplichiamo quindi ad ogni update (sono idempotenti ed economiche).
      this._applyPatches();
      if (changed) this._schedulePatch();
    }
  }

  /**
   * Applica le patch (tooltip/icone/avviso zone) ai pulsanti. Ritorna true
   * se gli elementi target esistono gia' nel DOM (per far smettere il
   * retry di _schedulePatch).
   */
  _applyPatches() {
    this._fitIndicators();
    const ready = this._patchOptions();
    const panel = this._hass?.states[this._config.entity];
    if (!this._innerCard || panel?.attributes?.byalarm_extended_dialog !== true) {
      this._restoreShield?.();
      this._restoreShield = null;
      return ready;
    }
    const icon = this._deepQueryAll(this._innerCard, "ha-state-icon")[0] ||
      this._deepQueryAll(this._innerCard, "ha-tile-icon")[0];
    this._restoreShield?.();
    this._restoreShield = null;
    if (!icon) return false;
    const restore = [];
    this._restoreShield = () => restore.forEach(undo => undo());
    const tone = byAlarmTone(panel.state, byAlarmSummary(panel.attributes));
    return paintByAlarmShield(icon, tone, restore) && ready;
  }

  /**
   * Cerca ricorsivamente dentro tutti gli shadow DOM annidati (la card Tile
   * con "features" nidifica piu' livelli di componenti) le opzioni della
   * fila di inserimento (ha-control-select le rende come
   * `[role="radio"] id="option-<mode>"`, dove <mode> combacia con le chiavi
   * di `labels`/`icons`) e ne sovrascrive title/aria-label,
   * dove configurata l'icona, e - se ci sono zone aperte/tamper - colora
   * l'icona dei pulsanti di inserimento (non "Disinserito") di arancione,
   * aggiungendo l'elenco delle zone al tooltip. Il protocollo non espone
   * quali zone blocchino quale specifica modalita' (verificato via dump
   * live della discovery: nessun campo di raggruppamento), quindi l'avviso
   * e' lo stesso su tutti i pulsanti di inserimento, senza
   * disabilitarli. Usare l'id invece dell'icona per il riconoscimento
   * della modalita' e' necessario perche' le icone native qui sono
   * renderizzate con un path SVG raw (nessun attributo "icon" leggibile).
   * Ritorna true se ha trovato ed etichettato almeno un elemento.
   */
  _patchOptions() {
    if (!this._innerCard) return false;

    const options = this._deepQueryAll(this._innerCard, '[role="radio"][id^="option-"]');
    if (!options.length) return false;

    const stateObj = this._hass?.states[this._config.entity];
    if (!stateObj || stateObj.state === "unavailable") return false;
    const mapping = stateObj.attributes.partial_mode_mapping;
    const labels = this._modeLabels(mapping);
    const italian = !mapping || this._hass.language?.startsWith("it");
    const openZones = (this._config.show_zones !== false && stateObj?.attributes.zone_aperte) || [];
    const tamperZones = (this._config.show_zones !== false && stateObj?.attributes.zone_tamper) || [];
    const warningParts = [];
    if (openZones.length) warningParts.push(`${italian ? "Zone aperte" : "Open zones"}: ${openZones.join(", ")}`);
    if (tamperZones.length) warningParts.push(`${italian ? "Zone in tamper" : "Tampered zones"}: ${tamperZones.join(", ")}`);
    const warningText = warningParts.join(" · ");

    let labeled = 0;
    options.forEach((optEl) => {
      const mode = optEl.id.replace(/^option-/, "");
      const isArmButton = mode !== "disarmed";
      const showWarning = isArmButton && warningText.length > 0;

      const iconName = this._config.icons?.[mode] ??
        (!mapping && mode === "armed_home" ? "mdi:dots-square" : null);
      if (iconName) {
        const currentIcon = optEl.querySelector("ha-svg-icon, ha-icon");
        const alreadyPatched = currentIcon && currentIcon.tagName === "HA-ICON" && currentIcon.icon === iconName;
        if (currentIcon && !alreadyPatched) {
          const replacement = document.createElement("ha-icon");
          replacement.icon = iconName;
          currentIcon.replaceWith(replacement);
        }
      }

      const label = this._config.labels?.[mode] ?? labels[mode];
      if (label) {
        const finalLabel = showWarning ? `${label} — ${warningText}` : label;
        optEl.title = finalLabel;
        optEl.setAttribute("aria-label", finalLabel);
        labeled++;
      }

      const iconEl = optEl.querySelector("ha-svg-icon, ha-icon");
      if (iconEl) {
        iconEl.style.color = showWarning ? "var(--warning-color, #ff9800)" : "";
      }
    });
    return labeled > 0;
  }

  /**
   * Attraversa sia lo shadow DOM che i figli "light DOM" di ogni nodo:
   * necessario perche' alcuni componenti (es. ha-card) hanno uno shadow
   * root che e' solo un <slot>, mentre il contenuto vero e proprio resta
   * nel light DOM dell'elemento e viene solo proiettato nello slot.
   */
  _deepQueryAll(root, selector) {
    const results = [];
    const visit = (node) => {
      if (node.matches && node.matches(selector)) results.push(node);
      if (node.shadowRoot) {
        Array.from(node.shadowRoot.children).forEach(visit);
      }
      Array.from(node.children || []).forEach(visit);
    };
    visit(root);
    return results;
  }

  getCardSize() {
    return (this._innerCard?.getCardSize?.() ?? 4) + (this._manyImmediate() ? 1 : 0);
  }

  _manyImmediate() {
    return this._hass?.states[this._config?.entity]?.attributes.immediate_insert_modes?.length > 2;
  }

  /**
   * Delega alla card "tile" nativa: senza questo, nelle dashboard a
   * sezioni/griglia Home Assistant non sa quanto e' larga di default questa
   * card custom e le assegna una larghezza generica (piu' larga
   * dell'originale).
   */
  getGridOptions() {
    const grid = this._innerCard?.getGridOptions?.() ??
      { columns: 6, rows: 2, min_columns: 6, min_rows: 2 };
    return this._manyImmediate() ? { ...grid, rows: 3, min_rows: 3 } : grid;
  }

  static getStubConfig(hass) {
    const entities = Object.keys(hass.states).filter((e) => e.startsWith("alarm_control_panel."));
    return { entity: entities[0] || "" };
  }
}

if (!customElements.get?.("byalarm-card")) customElements.define("byalarm-card", ByAlarmCard);

window.customCards = window.customCards || [];
if (!window.customCards.some(card => card.type === "byalarm-card")) window.customCards.push({
  type: "byalarm-card",
  name: "Vimar By-alarm Card",
  description: "Card nativa Home Assistant con tooltip personalizzati e zone aperte",
});

// Opt-in Lovelace enhancement. Leave unrecognized events to the HA frontend.
function byAlarmPanel(hass, id) {
  if (typeof id !== "string" || !id.startsWith("alarm_control_panel.")) return;
  const panel = hass?.states?.[id];
  if (panel?.attributes?.byalarm_extended_dialog === true &&
      !["unknown", "unavailable"].includes(panel.state)) return panel;
}

function byAlarmSummary(attrs) {
  const names = value => Array.isArray(value) ? value.filter(v => typeof v === "string") : [];
  const memory = names(attrs.zone_in_memoria);
  return {
    active: attrs.allarme_in_memoria === true || memory.length > 0,
    memory,
    last: names(attrs.zone_ultimo_allarme),
    opened: names(attrs.zone_aperte),
    excluded: names(attrs.zone_escluse),
  };
}

function byAlarmCountdown(panel, now) {
  const { estimated_exit_end: end, estimated_exit_duration: duration, tempo_di_uscita: exit } = panel.attributes;
  if (panel.state !== "arming" || exit !== true || !Number.isFinite(end) || end <= now) return;
  const seconds = Math.ceil(end - now);
  return {
    nextTick: Math.ceil((end - now - seconds + 1) * 1000),
    text: `≈ ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`,
    progress: duration > 0 ? Math.min(1, (end - now) / duration) : 0,
  };
}

const alarmTones = { memory: "#d32f2f", opened: "#1565c0", excluded: "#8e44c5" };

const anomalyLabels = {
  control_unit: ["Control unit tamper", "Manomissione centrale"],
  keyboard: ["Keypad tamper", "Manomissione tastiera"],
  expansion: ["Expansion tamper", "Manomissione espansione"],
  ControlUnitNoLink: ["Control unit offline", "Centrale scollegata"],
  MainsACAbsent: ["Mains failure", "Assenza rete elettrica"],
  LowBattery: ["Low battery", "Batteria scarica"],
  BatteryDisconnected: ["Battery disconnected", "Batteria scollegata"],
  BatteryShortCircuit: ["Battery short circuit", "Batteria in cortocircuito"],
  BatteryInefficiency: ["Battery fault", "Batteria inefficiente"],
  PSTNNoLine: ["No PSTN line", "Linea PSTN assente"],
  GSMNoLine: ["No GSM signal", "Segnale GSM assente"],
  GSMJamming: ["GSM jamming", "Disturbo GSM"],
  SomeDeviceBatteryLow: ["Low device battery", "Batteria periferica scarica"],
};

function byAlarmAnomalies(attrs, it, keypadHint = false) {
  function names(items, hint = false) {
    if (!Array.isArray(items)) return [];
    return items.map(({ type, field, name }) => {
      const key = field === "DeviceTamper" ? type : field;
      const label = anomalyLabels[key]?.[it ? 1 : 0] || field;
      const text = name ? label + " - " + name : label;
      if (hint && field === "DeviceTamper") {
        return text + (it ? " (Azzera da tastiera)" : " (Reset from keypad)");
      }
      return text;
    });
  }
  return { active: names(attrs.anomalie_impianto), memory: names(attrs.anomalie_in_memoria, keypadHint) };
}

function hasTamperMemory(attrs) {
  return Array.isArray(attrs.anomalie_in_memoria) &&
    attrs.anomalie_in_memoria.some(item => item.field === "DeviceTamper");
}

function byAlarmBadges(panel, it) {
  if (!panel || ["unknown", "unavailable"].includes(panel.state)) return [];
  const data = byAlarmSummary(panel.attributes);
  const badges = [];
  if (data.active || panel.state === "triggered") {
    const alarm = panel.state === "triggered";
    const names = alarm ? data.last : data.memory;
    badges.push({ label: alarm ? (it ? "Allarme" : "Alarm") : (it ? "Memoria allarme" : "Alarm memory"),
      icon: "mdi:alarm-light", value: names.length || "!", names, color: alarmTones.memory });
  }
  const { active, memory } = byAlarmAnomalies(panel.attributes, it);
  if (active.length || memory.length) {
    const names = [...active, ...memory.map(name => name + (it ? " (in memoria)" : " (in memory)"))];
    badges.push({ label: it ? "Anomalie impianto" : "System anomalies",
      icon: "mdi:alert", value: names.length, names, color: active.length ? alarmTones.memory : "#b45309" });
  }
  if (data.opened.length) badges.push({ label: it ? "Zone aperte" : "Open zones",
    icon: "mdi:door-open", value: data.opened.length, names: data.opened, color: alarmTones.opened });
  if (data.excluded.length) badges.push({ label: it ? "Zone escluse" : "Excluded zones",
    icon: "mdi:shield-off-outline", value: data.excluded.length, names: data.excluded, color: alarmTones.excluded });
  return badges;
}

function byAlarmTone(state, data) {
  if (state === "triggered" || data.active) return alarmTones.memory;
  if (data.opened.length && data.excluded.length) return "split";
  if (data.opened.length) return alarmTones.opened;
  if (data.excluded.length) return alarmTones.excluded;
  if (["disarmed", "unknown", "unavailable"].includes(state)) return "#9e9e9e";
  if (state.startsWith("armed_")) return "#43a047";
  return "#ef9a16";
}

// Keep HA's actual shield path (including the moon for Night). A CSS color
// cannot contain a gradient, so put the paint server in the same SVG tree.
let shieldSerial = 0;
function paintByAlarmShield(icon, tone, restore) {
  const paint = (style, property, value) => {
    if (restore) {
      const original = style.getPropertyValue(property);
      const priority = style.getPropertyPriority(property);
      restore.push(() => style.setProperty(property, original, priority));
    }
    style.setProperty(property, value, "important");
  };
  const color = tone === "split" ? alarmTones.opened : tone;
  paint(icon.style, "color", color);
  let node = icon;
  while (node) {
    const root = node.shadowRoot || node;
    const svg = root.querySelector("svg");
    if (svg) {
      const paths = svg.querySelectorAll('path:not([fill="none"])');
      if (!paths.length) return false;
      let gradient = svg.querySelector("linearGradient[data-byalarm]");
      if (tone === "split" && !gradient) {
        gradient = document.createElementNS(svg.namespaceURI, "linearGradient");
        gradient.id = "byalarm-shield-" + ++shieldSerial;
        gradient.setAttribute("data-byalarm", "");
        for (const fill of [alarmTones.opened, alarmTones.excluded]) {
          const stop = document.createElementNS(svg.namespaceURI, "stop");
          stop.setAttribute("offset", "50%");
          stop.setAttribute("stop-color", fill);
          gradient.appendChild(stop);
        }
        svg.appendChild(gradient);
        restore?.push(() => gradient.remove());
      }
      if (tone !== "split") gradient?.remove();
      const fill = tone === "split" ? "url(#" + gradient.id + ")" : color;
      for (const path of paths) paint(path.style, "fill", fill);
      return true;
    }
    node = root.querySelector("ha-state-icon, ha-icon, ha-svg-icon");
  }
  return false;
}

const alarmActions = {
  disarmed: ["alarm_disarm", "mdi:shield-off-outline", "Disarm", "Disinserisci"],
  armed_away: ["alarm_arm_away", "mdi:lock", "Away", "Totale"],
  armed_night: ["alarm_arm_night", "mdi:weather-night", "Night", "Notte"],
  armed_home: ["alarm_arm_home", "mdi:home", "Home", "Casa"],
  armed_vacation: ["alarm_arm_vacation", "mdi:airplane", "Vacation", "Vacanza"],
  armed_custom_bypass: ["alarm_arm_custom_bypass", "mdi:shield-half-full", "Custom bypass", "Bypass personalizzato"],
};

function byAlarmModeIcon(state, icons) {
  if (Object.hasOwn(alarmActions, state)) return icons?.[state] ?? alarmActions[state][1];
  if (state === "triggered") return "mdi:shield-alert";
  if (["arming", "disarming", "pending"].includes(state)) return "mdi:shield-half-full";
  return "mdi:shield-check";
}

const partialKeys = ["ParA", "ParB", "ParC", "ParD"];

function armingTitle(state, it, labels) {
  const name = labels?.[state] || alarmActions[state][it ? 3 : 2];
  return it ? `Inserimento ${name}` : `Arming ${name}`;
}

const zonePrompts = new WeakMap();

function askAboutZones(parent, read, state, it, labels) {
  if (zonePrompts.has(parent)) return false;
  const host = document.createElement("div");
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = `
    <style>
      dialog { width:min(440px,94vw); box-sizing:border-box; max-height:88dvh;
        border:0; border-radius:24px; padding:22px; color:var(--primary-text-color);
        background:var(--ha-card-background,var(--card-background-color,#fff));
        font:var(--ha-font-size-m,14px)/1.45 var(--ha-font-family-body,Roboto,sans-serif);
        overflow-wrap:anywhere; box-shadow:0 12px 48px #0004 }
      dialog::backdrop { background:#0008 }
      strong { font-size:19px }
      ul { padding-inline-start:20px; margin:8px 0 }
      p { margin:16px 0 0 }
      footer { display:flex; flex-wrap:wrap; justify-content:flex-end; margin-top:16px; gap:8px }
      button { min-height:44px; padding:0 12px; border:0; border-radius:12px;
        font:inherit; font-weight:500; cursor:pointer; background:transparent; color:var(--primary-color) }
      button:not(:first-child):enabled { background:var(--secondary-background-color) }
      button:last-child:enabled { color:var(--error-color) }
      button:disabled { color:var(--disabled-text-color, #888); cursor:default }
      [hidden] { display:none }
    </style>
    <dialog aria-labelledby="zone-question"><strong id="zone-question"></strong>
      <div aria-live="polite" aria-atomic="true"><p></p><ul></ul><p></p></div>
      <footer><button autofocus></button><button disabled></button><button disabled></button></footer>
    </dialog>`;
  const prompt = shadow.querySelector("dialog");
  prompt.querySelector("strong").textContent = armingTitle(state, it, labels);
  const [heading, warning] = prompt.querySelectorAll("p");
  const list = prompt.querySelector("ul");
  const [cancel, normal, exclude] = prompt.querySelectorAll("button");
  cancel.textContent = it ? "Annulla" : "Cancel";
  normal.textContent = it ? "Procedi normalmente" : "Arm normally";
  exclude.textContent = it ? "Inserisci con esclusioni" : "Arm with exclusions";
  parent.appendChild(host);
  return new Promise(resolve => {
    let shown;
    const finish = result => {
      if (!zonePrompts.delete(parent)) return;
      if (prompt.open) prompt.close();
      host.remove();
      resolve(result);
    };
    const update = () => {
      const current = read();
      if (!current || !parent.isConnected) {
        finish(false);
        return false;
      }
      if (shown?.key === current.key) return true;
      shown = current;
      const open = current.names.length > 0;
      heading.textContent = open ? (it ? "Zone aperte" : "Open zones") :
        (it ? "Nessuna zona aperta per questa modalità" : "No open zones for this mode");
      list.replaceChildren(...current.names.map(name => {
        const row = document.createElement("li");
        row.textContent = name;
        return row;
      }));
      list.hidden = warning.hidden = !open;
      normal.disabled = open;
      exclude.disabled = !open || !current.token;
      warning.textContent = current.token ? (it ?
        "La centrale può escludere anche altre zone aperte nell'area. Controlla il badge Zone escluse dopo l'inserimento." :
        "The panel may also exclude other open zones in this area. Check Excluded zones after arming.") :
        (it ? "Esclusione non disponibile." : "Exclusion unavailable.");
      return false;
    };
    // If a push overtook the UI, show the new choice before accepting a click.
    const submit = button => {
      if (update() && !button.disabled) finish(shown);
    };
    zonePrompts.set(parent, { update, cancel: () => finish(false) });
    cancel.onclick = prompt.onclose = () => finish(false);
    normal.onclick = () => submit(normal);
    exclude.onclick = () => submit(exclude);
    update();
    if (zonePrompts.has(parent)) prompt.showModal();
  });
}

async function confirmPartialAttempt(getPanel, state, ask, requirePrompt = false) {
  const panel = getPanel();
  if (!panel) return false;
  const partial = state === "armed_away" ? "Tot" :
    partialKeys.find(key => panel.attributes.partial_mode_mapping?.[key] === state);
  if (!partial || panel.state !== "disarmed") return requirePrompt ? null : true;
  const read = () => {
    const current = getPanel();
    if (current?.state !== "disarmed") return null;
    const a = current.attributes;
    if (partial !== "Tot" && a.partial_mode_mapping?.[partial] !== state) return null;
    if (Array.isArray(a.available_insert_modes) && !a.available_insert_modes.includes(partial)) return null;
    const observed = a.zone_aperte_per_parziale?.[partial];
    const opened = Array.isArray(observed) ? observed : a.zone_aperte;
    if (!Array.isArray(opened)) return null;
    const names = [...opened].sort();
    const token = names.length ? a.exclusion_confirmations?.[partial] : undefined;
    return { names, token, key: JSON.stringify([names, token]) };
  };
  const initial = read();
  if (!initial) return false;
  if (!initial.names.length || (partial === "Tot" && !initial.token)) return requirePrompt ? null : true;
  const approved = await ask(read);
  if (!approved || approved.key !== read()?.key) return false;
  if (!approved.names.length) return true;
  return approved.token ? { mode: partial, confirmation: approved.token } : false;
}

function immediateModes(panel) {
  if (panel?.state !== "disarmed") return [];
  const allowed = panel.attributes.immediate_insert_modes;
  if (!Array.isArray(allowed)) return [];
  const modes = byAlarmModes(panel);
  return [...partialKeys, "Tot"].filter(key => allowed.includes(key) &&
    panel.attributes.available_insert_modes?.includes(key) &&
    modes.includes(key === "Tot" ? "armed_away" : panel.attributes.partial_mode_mapping?.[key]));
}

// Each surface owns its selection. Never change the native tile's service calls.
function bindImmediate(parent, getHass, id, onActive, compact = false, icons, review) {
  const host = document.createElement("div");
  host.style.flex = "none";
  parent.appendChild(host);
  const dom = host.attachShadow({ mode: "open" });
  dom.innerHTML = `
    <style>
      /* In the dialog both sets of actions share the native controls' grid row. */
      ${compact ? "" : `
        :host(:not([hidden])) { display:contents }
        section:not(:empty) { grid-area:1 / 1; align-self:stretch; align-items:stretch; margin:16px 0; padding:0;
          display:grid; grid-template-columns:repeat(auto-fit,minmax(92px,1fr)); gap:6px }
        label { grid-area:2 / 1 }
        [role=alert] { grid-area:3 / 1 }
      `}
      label, section { display:flex; align-items:center; gap:8px; padding:4px 12px }
      label { justify-content:space-between; cursor:pointer; font-size:14px; min-height:32px;
        padding-bottom:8px; color:var(--primary-text-color) }
      label.compact { position:absolute; inset-inline-end:12px; top:7px; padding:0;
        min-height:40px; gap:6px; font-size:12px; font-weight:500; white-space:nowrap }
      section { flex-wrap:wrap }
      label.compact + [role=alert]:not(:empty) { padding-bottom:8px }
      section:has(+ label.compact) { padding:2px 12px 10px }
      button { flex:1 1 92px; overflow-wrap:anywhere; background:var(--primary-color); color:var(--text-primary-color,white);
        font:inherit; border:0; border-radius:12px; padding:8px; cursor:pointer;
        display:flex; align-items:center; justify-content:center; gap:4px;
        flex-direction:${compact ? "row" : "column"} }
      ha-icon { color:inherit; flex:none; --mdc-icon-size:${compact ? "20px" : "24px"} }
      input { appearance:none; margin:0; width:36px; height:20px; border-radius:12px;
        background:var(--secondary-text-color); cursor:pointer; flex:none }
      input:checked { background:var(--primary-color) }
      input:before { content:""; display:block; margin:3px; width:14px; height:14px;
        background:white; border-radius:50% }
      input:checked:before { transform:translateX(16px) }
      section:empty { display:none }
      [role=alert] { color:var(--error-color); padding-inline:12px }
    </style>
    <section></section><label><span></span><input type="checkbox" role="switch"></label>
    <div role="alert"></div>`;
  const label = dom.querySelector("label");
  const caption = dom.querySelector("span");
  if (compact) label.className = "compact";
  const toggle = dom.querySelector("input");
  const actions = dom.querySelector("section");
  const error = dom.querySelector("[role=alert]");
  let active = false, sending = false, previous;
  const panel = () => getHass()?.states[id];
  function update() {
    const current = panel();
    const modes = immediateModes(current);
    const it = getHass()?.language?.startsWith("it");
    if (!modes.length) {
      toggle.checked = false;
      error.textContent = "";
    }
    host.hidden = !modes.length;
    toggle.disabled = sending;
    if (active !== toggle.checked) {
      active = toggle.checked;
      onActive(active);
    }
    const key = JSON.stringify([active, sending, modes, it, current?.attributes.partial_mode_mapping]);
    if (key === previous) return;
    previous = key;
    const full = it ? "Attivazione immediata" : "Immediate activation";
    caption.textContent = compact ? (it ? "Immediata" : "Immediate") : full;
    if (compact) label.title = toggle.ariaLabel = full;
    actions.replaceChildren();
    if (!active) return;
    for (const mode of modes) {
      const state = mode === "Tot" ? "armed_away" : current.attributes.partial_mode_mapping[mode];
      const button = document.createElement("button");
      button.type = "button";
      button.disabled = sending;
      const icon = document.createElement("ha-icon");
      icon.icon = byAlarmModeIcon(state, icons);
      icon.ariaHidden = "true";
      const text = document.createElement("span");
      text.textContent = alarmActions[state][it ? 3 : 2] + (it ? " subito" : " now");
      button.appendChild(icon);
      button.appendChild(text);
      button.onclick = async () => {
        if (!active || sending || !host.isConnected || !actions.contains(button) ||
            !immediateModes(panel()).includes(mode)) return;
        const decision = review ? await review(state) : true;
        if (!decision) return;
        if (!active || sending || !host.isConnected || !actions.contains(button) ||
            !immediateModes(panel()).includes(mode)) return;
        sending = true;
        error.textContent = "";
        update();
        try {
          if (decision === true) {
            await getHass().callService("byalarm_saig", "arm_immediate", { entity_id: id, mode });
          } else {
            await getHass().callService("byalarm_saig", "arm_with_exclusions",
              { entity_id: id, immediate: true, ...decision });
          }
        } catch (err) {
          error.textContent = err.message || (it ? "Comando rifiutato" : "Command rejected");
        } finally {
          sending = false;
          toggle.checked = false;
          update();
        }
      };
      actions.appendChild(button);
    }
  }
  toggle.onchange = () => { error.textContent = ""; update(); };
  function fit(space) {
    if (!compact || host.hidden) return 0;
    caption.hidden = space < 116;
    return label.offsetWidth + 8;
  }
  return { update, fit, reset() { toggle.checked = false; error.textContent = ""; update(); } };
}

function byAlarmModes(panel) {
  const a = panel.attributes;
  if (!Array.isArray(a.available_insert_modes) || a.code_format || a.code_arm_required) return [];
  const allowed = new Set(a.available_insert_modes);
  const modes = [];
  if (allowed.has("Dis")) modes.push("disarmed");
  if (panel.state !== "disarmed") return modes;
  for (const key of partialKeys) {
    const mode = a.partial_mode_mapping?.[key];
    if (allowed.has(key) && mode?.startsWith("armed_") && Object.hasOwn(alarmActions, mode))
      modes.push(mode);
  }
  if (allowed.has("Tot")) modes.push("armed_away");
  return [...new Set(modes)];
}

function canResetMemory(panel) {
  return panel?.state === "disarmed" && panel.attributes.memory_reset_available === true &&
    byAlarmSummary(panel.attributes).active;
}

const resetReasons = new Map([
  ["status", ["Incomplete area status", "Stato area incompleto"]],
  ["area_count", ["Reset requires exactly one visible area", "Il reset richiede una sola area visibile"]],
  ["no_memory", ["No system memory reported", "Nessuna memoria segnalata dal sistema"]],
  ["not_disarmed", ["Waiting for disarm confirmation", "In attesa della conferma di disinserimento"]],
  ["active_tamper", ["Device tamper still active", "Manomissione ancora attiva"]],
  ["active_alarm", ["An area or zone is still in alarm", "Un’area o una zona è ancora in allarme"]],
  ["disabled", ["The gateway disabled reset", "Il gateway ha disabilitato l’azzeramento"]],
  ["unknown_command", ["Reset command or enable flag unavailable", "Comando o abilitazione non disponibili"]],
]);

function bindMemoryReset(box, currentPanel, send, italian = () => false) {
  const start = box.querySelector("#reset-start");
  const message = box.querySelector("[role=status]");
  let pending = false;
  function update() {
    const panel = currentPanel();
    box.hidden = panel?.state !== "disarmed" || !byAlarmSummary(panel.attributes).active;
    start.disabled = pending || !canResetMemory(panel);
    if (!box.hidden && !pending && start.disabled) {
      const reason = resetReasons.get(panel.attributes.memory_reset_blocker) ??
        ["Reset unavailable. Check the integration version.", "Reset non disponibile. Verifica la versione dell’integrazione."];
      message.textContent = reason[italian() ? 1 : 0];
    } else {
      message.textContent = "";
    }
  }
  start.onclick = async () => {
    if (pending || !canResetMemory(currentPanel())) return;
    pending = true;
    start.disabled = true;
    try {
      await send();
    } finally {
      pending = false;
      update();
    }
  };
  return update;
}

function openByAlarmDialog(root, id, openNative, labels, icons) {
  const host = document.createElement("div");
  const shadow = host.attachShadow({ mode: "open" });
  // Static markup only. All gateway-provided strings go through textContent.
  shadow.innerHTML = `
    <style>
      dialog { width:min(440px,94vw); max-width:94vw; max-height:88dvh; box-sizing:border-box;
        border:0; border-radius:24px; padding:20px; color:var(--primary-text-color);
        background:var(--ha-card-background,var(--card-background-color,#fff));
        font:var(--ha-font-size-m,14px)/1.45 var(--ha-font-family-body,Roboto,sans-serif);
        overscroll-behavior:contain; box-shadow:0 12px 48px #0004 }
      dialog::backdrop { background:#0008 }
      header,section { display:flex; align-items:center; gap:12px }
      header strong { flex:1; font-size:19px; overflow-wrap:anywhere }
      button { cursor:pointer; font:inherit; color:var(--primary-color); background:transparent;
        border:0; min-height:44px; padding:0 10px; border-radius:12px }
      button:hover { background:var(--secondary-background-color) }
      #close { font-size:26px; width:44px; color:inherit }
      #status { text-align:center; font-size:23px; margin:10px 0 }
      #ring { margin:12px auto; width:116px; height:116px; border-radius:50%; display:grid;
        place-items:center; background:conic-gradient(transparent var(--progress,0%),var(--divider-color) 0),var(--track) }
      #center { display:grid; place-content:center; justify-items:center; width:104px; height:104px;
        border-radius:50%; background:var(--card-background-color); font-size:21px;
        font-variant-numeric:tabular-nums }
      ha-icon { color:var(--accent); --mdc-icon-size:38px }
      #immediate { display:grid; grid-template-columns:minmax(0,1fr) }
      #controls { grid-area:1 / 1; display:grid; grid-template-columns:repeat(auto-fit,minmax(92px,1fr)); gap:6px; margin:16px 0 }
      #controls button { background:var(--secondary-background-color); color:inherit;
        display:grid; justify-items:center; align-content:center; gap:4px; padding:10px 4px; overflow-wrap:anywhere }
      #controls button:hover:not(:disabled) { box-shadow:inset 0 0 0 2px var(--primary-color) }
      #controls button:disabled { opacity:.55; cursor:default }
      #controls button[aria-pressed=true] { background:#9e9e9e; color:#111; opacity:1 }
      #controls ha-icon { color:inherit; --mdc-icon-size:24px }
      #error { color:var(--error-color); overflow-wrap:anywhere }
      #reset-result { color:var(--success-color, #388e3c); text-align:center }
      section { border-top:1px solid var(--divider-color); padding:12px 0 }
      section div { flex:1; overflow-wrap:anywhere }
      section span { color:var(--secondary-text-color); display:block }
      section b { padding:3px 10px; border-radius:16px; background:var(--secondary-background-color) }
      section ha-icon { --mdc-icon-size:24px; color:var(--secondary-text-color) }
      section.active ha-icon { color:var(--tone) }
      section.active b { background:var(--tone); color:var(--ink) }
      #reset { text-align:center; margin-bottom:8px }
      #reset-start { color:var(--error-color); font-weight:500 }
      #reset-start:disabled { color:var(--secondary-text-color); cursor:default; background:transparent }
      #reset [role=status] { color:var(--secondary-text-color); font-size:14px }
      footer { text-align:end }
    </style>
    <dialog aria-labelledby="name">
      <header><strong id="name"></strong><button id="close" autofocus>×</button></header>
      <div id="status" role="status"></div>
      <div id="ring"><div id="center"><ha-icon></ha-icon><div id="time"></div></div></div>
      <div id="immediate"><div id="controls"></div></div><div id="error" role="alert"></div><div id="summary"></div>
      <div id="reset-result" role="status"></div>
      <div id="reset" hidden>
        <button id="reset-start"></button>
        <div role="status"></div>
      </div>
      <footer><button id="native"></button></footer>
    </dialog>`;
  const $ = sel => shadow.querySelector(sel);
  const dialog = $("dialog");
  let timer, last, language, sending = false, controlsKey;
  const review = state => confirmPartialAttempt(
    () => dialog.open && byAlarmPanel(root.hass, id), state,
    read => askAboutZones(dialog, read, state, root.hass.language?.startsWith("it"), labels)
  );
  const immediate = bindImmediate($("#immediate"), () => sending ? null : root.hass, id, active => {
    $("#controls").style.visibility = active ? "hidden" : "";
    $("#controls").inert = active;
  }, false, icons, review);
  const reset = $("#reset");
  const updateReset = bindMemoryReset(reset, () => sending ? null : byAlarmPanel(root.hass, id), async () => {
    sending = true;
    $("#error").textContent = "";
    $("#reset-result").textContent = "";
    render();
    try {
      await root.hass.callService("byalarm_saig", "reset_alarm_memory", { entity_id: id });
      $("#reset-result").textContent = root.hass.language?.startsWith("it") ?
        "Memoria di area e zone azzerata." : "Area and zone memory cleared.";
    } catch (error) {
      $("#error").textContent = error.message || (root.hass.language?.startsWith("it") ?
        "Azzeramento non confermato" : "Reset unconfirmed");
    } finally {
      sending = false;
      if (dialog.open) render();
    }
  }, () => root.hass.language?.startsWith("it"));
  const cleanup = () => {
    zonePrompts.get(dialog)?.cancel();
    clearInterval(timer);
    host.remove();
  };
  const native = () => {
    dialog.close();
    cleanup();
    openNative();
  };
  function render() {
    const hass = root.hass;
    const panel = byAlarmPanel(hass, id);
    if (!panel) { dialog.close(); return; }
    const it = hass.language?.startsWith("it");
    const a = panel.attributes;
    zonePrompts.get(dialog)?.update();
    immediate.update();
    const modes = byAlarmModes(panel);
    const key = JSON.stringify([modes, panel.state, it, sending]);
    if (controlsKey !== key) {
      controlsKey = key;
      const controls = $("#controls");
      controls.replaceChildren();
      for (const mode of modes) {
        const [service, , en, italian] = alarmActions[mode];
        const button = document.createElement("button");
        button.type = "button";
        button.innerHTML = "<ha-icon></ha-icon><span></span>";
        button.querySelector("ha-icon").icon = byAlarmModeIcon(mode, icons);
        button.querySelector("span").textContent = it ? italian : en;
        button.setAttribute("aria-pressed", String(mode === panel.state));
        button.disabled = sending || mode === panel.state || panel.state === "disarming";
        button.onclick = async () => {
          const current = byAlarmPanel(root.hass, id);
          if (sending || !current || current.state === mode || current.state === "disarming" ||
              !byAlarmModes(current).includes(mode)) return;
          const decision = await review(mode);
          if (!decision) return;
          const latest = byAlarmPanel(root.hass, id);
          if (!dialog.open || sending || !latest || !controls.contains(button) || controls.inert ||
              latest.state === mode || latest.state === "disarming" || !byAlarmModes(latest).includes(mode)) return;
          sending = true;
          $("#error").textContent = "";
          $("#reset-result").textContent = "";
          render();
          try {
            if (decision === true) {
              await root.hass.callService("alarm_control_panel", service, { entity_id: id });
            } else {
              await root.hass.callService("byalarm_saig", "arm_with_exclusions",
                { entity_id: id, immediate: false, ...decision });
            }
          } catch (error) {
            $("#error").textContent = error.message || (it ? "Comando rifiutato" : "Command rejected");
          } finally {
            sending = false;
            if (dialog.open) render();
          }
        };
        controls.appendChild(button);
      }
    }
    const clock = byAlarmCountdown(panel, Date.now() / 1000);
    const text = clock?.text || "";
    if ($("#time").textContent !== text) $("#time").textContent = text;
    $("#ring").style.setProperty("--progress", clock ? clock.progress * 100 + "%" : "100%");
    const data = byAlarmSummary(a);
    if (data.active || panel.state !== "disarmed") $("#reset-result").textContent = "";
    const tone = byAlarmTone(panel.state, data);
    const shield = $("#center ha-icon");
    $("#reset-start").textContent = it ? "Azzera memoria allarme" : "Reset alarm memory";
    updateReset();
    if (panel === last && language === hass.language) {
      paintByAlarmShield(shield, tone);
      return;
    }
    last = panel;
    language = hass.language;
    $("#name").textContent = a.friendly_name || id;
    $("#close").ariaLabel = it ? "Chiudi" : "Close";
    $("#native").textContent = it ? "Apri pannello nativo" : "Open native panel";
    $("#status").textContent = hass.formatEntityState?.(panel) || panel.state;
    $("#ring").style.setProperty("--track", tone === "split"
      ? `linear-gradient(to right, ${alarmTones.opened} 50%, ${alarmTones.excluded} 50%)` : tone);
    shield.icon = byAlarmModeIcon(panel.state, icons);
    paintByAlarmShield(shield, tone);
    const summary = $("#summary");
    summary.replaceChildren();
    function row(title, names, active, icon, tone, empty, ink = "#fff") {
      const section = document.createElement("section");
      section.innerHTML = "<ha-icon></ha-icon><div><strong></strong><span></span></div><b></b>";
      section.querySelector("ha-icon").icon = icon;
      section.style.setProperty("--ink", ink);
      section.classList.toggle("active", active);
      section.style.setProperty("--tone", tone);
      section.querySelector("strong").textContent = title;
      section.querySelector("span").textContent = names.join(" · ") || empty;
      section.querySelector("b").textContent = active && !names.length ? "!" : String(names.length);
      summary.appendChild(section);
    }
    const none = it ? "Nessuna" : "None";
    row(it ? "Memoria allarme" : "Alarm memory", data.memory, data.active, "mdi:alarm-light", alarmTones.memory,
      data.active ? (it ? "Memoria di area" : "Area memory") : none);
    if (data.active && !data.memory.length && data.last.length) {
      row(it ? "Ultimo allarme" : "Last alarm", data.last, false, "mdi:history", "", none);
    }
    const anomalies = byAlarmAnomalies(a, it, true);
    if (anomalies.active.length) {
      row(it ? "Anomalie attive" : "Active anomalies", anomalies.active, true,
        a.anomalie_impianto.some(item => item.field === "DeviceTamper") ? "mdi:hammer" : "mdi:alert",
        alarmTones.memory, none);
    }
    if (anomalies.memory.length) {
      row(it ? "Anomalie in memoria" : "Anomalies in memory", anomalies.memory, true,
        hasTamperMemory(a) ? "mdi:hammer" : "mdi:history", "#b45309", none);
    }
    row(it ? "Zone aperte" : "Open zones", data.opened, !!data.opened.length, "mdi:door-open", alarmTones.opened, none);
    row(it ? "Zone escluse" : "Excluded zones", data.excluded, !!data.excluded.length, "mdi:shield-off-outline", alarmTones.excluded, none);
  }
  $("#close").onclick = () => dialog.close();
  $("#native").onclick = native;
  dialog.onclose = cleanup;
  dialog.onclick = event => {
    if (event.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom)
      dialog.close();
  };
  try {
    document.body.appendChild(host);
    render();
    dialog.showModal();
    timer = setInterval(() => {
      if (!dialog.open || !host.isConnected || !root.isConnected) return cleanup();
      try { render(); } catch { native(); }
    }, 250);
  } catch (error) {
    cleanup();
    throw error;
  }
  return dialog;
}

function byAlarmDialogTarget(event) {
  const detail = event.detail;
  if (!detail || event.defaultPrevented || detail.byalarmNative) return;
  const direct = event.type === "show-dialog";
  if (direct && detail.dialogTag !== "ha-more-info-dialog") return;
  const params = direct ? detail.dialogParams : detail;
  if (!params?.entityId || params.byalarmNative || params.fromUrl) return;
  if ((params.view ?? params.tab ?? "info") !== "info") return;
  return params.entityId;
}

let byAlarmDialog, openingNative = false;
function handleByAlarmDialog(event) {
  if (openingNative) return;
  const id = byAlarmDialogTarget(event);
  if (!id) return;
  const root = document.querySelector("home-assistant");
  if (!byAlarmPanel(root?.hass, id)) return;
  const source = event.composedPath()[0];
  const { type, detail } = event;
  const openNative = () => {
    openingNative = true;
    try {
      (source?.isConnected ? source : root).dispatchEvent(new CustomEvent(type, {
        bubbles:true, composed:true, cancelable:true, detail:{...detail, byalarmNative:true},
      }));
    } finally {
      openingNative = false;
    }
  };
  try {
    const previous = byAlarmDialog;
    const card = event.composedPath().find(node => node instanceof ByAlarmCard && node._config?.entity === id);
    byAlarmDialog = openByAlarmDialog(root, id, openNative, card?._config.labels, card?._config.icons);
    previous?.close();
    event.stopImmediatePropagation();
    event.preventDefault();
  } catch (error) {
    console.warn("By-alarm dialog unavailable, using native dialog", error);
  }
}

// Lovelace and the global frontend may load different revisions during an upgrade.
const dialogHandler = Symbol.for("byalarm_saig.moreInfo");
for (const type of ["hass-more-info", "show-dialog"]) {
  if (window[dialogHandler]) window.removeEventListener(type, window[dialogHandler], true);
  window.addEventListener?.(type, handleByAlarmDialog, true);
}
window[dialogHandler] = handleByAlarmDialog;
