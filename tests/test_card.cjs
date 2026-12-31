// Run with node --test tests/test_card.cjs. No browser or npm packages needed.
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

let Card;
const context = {
  HTMLElement: class {},
  window: {},
  clearTimeout, setTimeout, Date,
  customElements: { define: (_, ctor) => { Card = ctor; } },
  document: { createElement: () => ({ tagName: "HA-ICON", style: {} }) },
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,
  "../custom_components/byalarm_saig/www/byalarm-card.js"), "utf8"), context);

test("system tamper memory is independent of area memory", () => {
  const attributes = { memory_reset_available: true, allarme_in_memoria: false,
    anomalie_in_memoria: [{ type: "expansion", field: "DeviceTamper", name: "Contatti giorno", value: "Memory" }] };
  const panel = { state: "disarmed", attributes };
  assert.equal(context.canResetMemory(panel), false);
  assert.equal(context.byAlarmSummary(attributes).active, false);
  assert.match(context.byAlarmAnomalies(attributes, false, true).memory[0], /Reset from keypad/);
  assert.match(context.byAlarmAnomalies(attributes, true, true).memory[0], /Azzera da tastiera/);
  attributes.allarme_in_memoria = true;
  assert.equal(context.canResetMemory(panel), true);
  attributes.allarme_in_memoria = false;
  const badge = context.byAlarmBadges(panel, true)[0];
  assert.equal(badge.names[0], "Manomissione espansione - Contatti giorno (in memoria)");
  attributes.anomalie_impianto = [{ type: "control_unit", field: "MainsACAbsent" }];
  const mixed = context.byAlarmBadges(panel, false)[0];
  assert.equal(mixed.value, 2);
  assert.equal(mixed.names[0], "Mains failure");
  assert.notEqual(mixed.color, badge.color);
  attributes.anomalie_in_memoria = [{ field: "LowBattery" }];
  assert.equal(context.canResetMemory(panel), false);
});

test("reset requires current memory, explicit enable and disarmed state", () => {
  const attributes = { memory_reset_available: true, allarme_in_memoria: true };
  const panel = { state: "disarmed", attributes };
  assert.equal(context.canResetMemory(panel), true);
  for (const flag of [null, false, undefined, "True"]) {
    assert.equal(context.canResetMemory({ ...panel, attributes: {
      ...attributes, memory_reset_available: flag } }), false);
  }
  assert.equal(context.canResetMemory({ ...panel, state: "triggered" }), false);
  assert.equal(context.canResetMemory({ ...panel, attributes: {
    memory_reset_available: true, zone_ultimo_allarme: ["A"] } }), false);
});

test("blocked reset stays visible, explains why and rejects stale clicks", () => {
  const nodes = {};
  const box = { querySelector: key => nodes[key] = { focus() {} } };
  const panel = { state: "disarmed", attributes: {
    allarme_in_memoria: true, memory_reset_available: true } };
  const update = context.bindMemoryReset(box, () => panel, () => assert.fail("unexpected write"), () => true);
  update();
  panel.attributes.memory_reset_available = false;
  nodes["#reset-start"].onclick();
  panel.attributes.memory_reset_blocker = "disabled";
  update();
  assert.equal(box.hidden, false);
  assert.equal(nodes["#reset-start"].disabled, true);
  assert.match(nodes["[role=status]"].textContent, /disabilitato/);
  panel.attributes.memory_reset_available = true;
  update();
  assert.equal(nodes["#reset-start"].disabled, false);
  assert.equal(nodes["[role=status]"].textContent, "");
  panel.attributes.allarme_in_memoria = false;
  update();
  assert.equal(box.hidden, true);
});

test("one tap resets memory and a second tap cannot duplicate a pending request", async () => {
  const nodes = {};
  const box = { querySelector: key => nodes[key] = {} };
  let panel = { state: "disarmed", attributes: {
    zone_in_memoria: ["A"], memory_reset_available: true } };
  let sends = 0;
  const update = context.bindMemoryReset(box, () => panel, () => sends++);
  update();
  const button = nodes["#reset-start"];
  const first = button.onclick();
  assert.equal(sends, 1);
  update();
  assert.equal(button.disabled, true);
  await button.onclick();
  await first;
  assert.equal(sends, 1);
  assert.equal(button.disabled, false);
  panel = null;
  update();
  assert.equal(box.hidden, true);
});

test("device controls and dashboard use the same dialog, preserving other views", () => {
  const entityId = "alarm_control_panel.demo";
  const target = (detail, type = "hass-more-info") => context.byAlarmDialogTarget({ detail, type });
  assert.equal(target({ entityId }), entityId);
  assert.equal(target({ entityId, view: "info" }), entityId);
  const dialog = { dialogTag: "ha-more-info-dialog", dialogParams: { entityId, view: "info" } };
  assert.equal(target(dialog, "show-dialog"), entityId);
  assert.equal(target({ ...dialog, byalarmNative: true }, "show-dialog"), undefined);
  assert.equal(target({ ...dialog, dialogTag: "other-dialog" }, "show-dialog"), undefined);
  assert.equal(target({ entityId, view: "settings" }), undefined);
  assert.equal(target({ entityId, tab: "history" }), undefined);
  assert.equal(target({ entityId, fromUrl: true }), undefined);
});

test("extended dialog only accepts enabled, available alarm panels", () => {
  const id = "alarm_control_panel.test";
  const panel = { state: "disarmed", attributes: {} };
  const hass = { states: { [id]: panel, "sensor.demo": panel } };
  assert.equal(context.byAlarmPanel(hass, id), undefined);
  panel.attributes.byalarm_extended_dialog = true;
  assert.equal(context.byAlarmPanel(hass, id), panel);
  assert.equal(context.byAlarmPanel(hass, "sensor.demo"), undefined);
  panel.state = "unavailable";
  assert.equal(context.byAlarmPanel(hass, id), undefined);
});

test("open and excluded lists can overlap, previous alarm is separate from memory", () => {
  const data = context.byAlarmSummary({ zone_aperte: ["A", "B"], zone_escluse: ["B"],
    zone_ultimo_allarme: ["C"], allarme_in_memoria: false });
  assert.equal(data.active, false);
  assert.equal(data.memory.length, 0);
  assert.equal(data.opened.length, 2);
  assert.equal(data.excluded[0], "B");
  assert.equal(context.byAlarmSummary({ allarme_in_memoria: true }).active, true);
});

test("progress uses configured duration and stops when the exit signal clears", () => {
  const panel = { state: "arming", attributes: { tempo_di_uscita: true,
    estimated_exit_end: 200, estimated_exit_duration: 90 } };
  assert.equal(context.byAlarmCountdown(panel, 155).progress, 0.5);
  panel.attributes.tempo_di_uscita = false;
  assert.equal(context.byAlarmCountdown(panel, 156), undefined);
});

function fixture(config = {}) {
  const card = new Card();
  card._buildCard = () => {};
  card.setConfig({ entity: "panel", ...config });
  const attributes = {};
  card._hass = { language: "en", states: { panel: { attributes } } };
  const buttons = {};
  for (const mode of ["disarmed", "armed_away", "armed_night", "armed_home",
                      "armed_vacation", "armed_custom_bypass"]) {
    buttons[mode] = {
      id: "option-" + mode,
      matches: () => true,
      icon: { style: {}, replaceWith: icon => { buttons[mode].icon = icon; } },
      querySelector() { return this.icon; },
      setAttribute(key, value) { this[key] = value; },
    };
  }
  card._innerCard = { shadowRoot: { children: Object.values(buttons) } };
  return { card, attributes, buttons };
}

test("SAIG2 follows the current assignments and keeps native icons", () => {
  const { card, attributes, buttons } = fixture();
  attributes.partial_mode_mapping = {
    ParA: "armed_home", ParB: "armed_night", ParC: "armed_custom_bypass", ParD: "armed_vacation",
  };
  card._patchOptions();
  assert.equal(buttons.armed_night.title, "Night (Partial B)");
  assert.equal(buttons.armed_home["aria-label"], "Home (Partial A)");
  assert.equal(buttons.armed_home.icon.icon, undefined);
  assert.equal(buttons.armed_custom_bypass.title, "Custom bypass (Partial C)");
  assert.equal(buttons.armed_vacation.title, "Vacation (Partial D)");
  attributes.partial_mode_mapping = { ParA: "armed_night", ParB: "armed_home" };
  card._hass.language = "it";
  card._patchOptions();
  assert.equal(buttons.armed_night.title, "Notte (Parziale A)");
});

test("overrides survive updates and warnings clear on every arm button", () => {
  const { card, attributes, buttons } = fixture({
    labels: { armed_night: "Sleep" }, icons: { armed_night: "mdi:bed" },
  });
  attributes.partial_mode_mapping = { ParA: "armed_night" };
  attributes.zone_aperte = ["Door"];
  attributes.zone_tamper = ["Window"];
  card._patchOptions();
  assert.equal(buttons.armed_night.icon.icon, "mdi:bed");
  assert.equal(buttons.disarmed.title, "Disarmed");
  for (const [mode, button] of Object.entries(buttons)) {
    if (mode === "disarmed") continue;
    assert.match(button.title, /Door.*Window/);
    assert.equal(button.title, button["aria-label"]);
    assert.ok(button.icon.style.color);
  }
  card._config.show_zones = false;
  card._patchOptions();
  assert.equal(buttons.armed_night.title, "Sleep");
  assert.equal(buttons.armed_vacation.icon.style.color, "");
});

test("original SAIG keeps the perimeter icon and labels", () => {
  const { card, buttons } = fixture();
  card._patchOptions();
  assert.equal(buttons.armed_home.title, "Perimetrale (INT)");
  assert.equal(buttons.armed_home.icon.icon, "mdi:dots-square");
});

test("estimated exit clock follows panel state and expires without changing it", (t) => {
  const { card, attributes } = fixture();
  const panel = card._hass.states.panel;
  t.mock.method(Date, "now", () => 100000);
  card.isConnected = true;
  card._clock = { setAttribute() {} };
  panel.state = "arming";
  attributes.tempo_di_uscita = true;
  card._updateClock();
  assert.equal(card._clock.hidden, true);
  attributes.estimated_exit_end = 220;
  card._updateClock();
  assert.equal(card._clock.textContent, "≈ 2:00");
  assert.equal(card._clock.hidden, false);
  panel.state = "armed_away";
  card._updateClock();
  assert.equal(card._clock.hidden, true);
  panel.state = "arming";
  attributes.estimated_exit_end = 99;
  card._updateClock();
  assert.equal(card._clock.hidden, true);
  assert.equal(panel.state, "arming");
  card.disconnectedCallback();
});

test("dialog respects area permissions and partial assignments", () => {
  const panel = { state: "disarmed", attributes: {
    available_insert_modes: ["Dis", "Tot", "ParA"],
    partial_mode_mapping: { ParA: "armed_night", ParB: "armed_home" },
  }};
  assert.equal(context.byAlarmModes(panel).join(), "disarmed,armed_night,armed_away");
  panel.attributes.partial_mode_mapping.ParA = "armed_home";
  assert.equal(context.byAlarmModes(panel).join(), "disarmed,armed_home,armed_away");
  panel.state = "arming";
  assert.equal(context.byAlarmModes(panel).join(), "disarmed");
  panel.attributes.available_insert_modes = ["Tot"];
  assert.equal(context.byAlarmModes(panel).length, 0);
  panel.state = "disarmed";
  panel.attributes.code_format = "number";
  assert.equal(context.byAlarmModes(panel).length, 0);
});

test("dialog orders partials by letter between Disarm and Away", () => {
  const panel = { state: "disarmed", attributes: {
    available_insert_modes: ["Tot", "ParD", "ParB", "Dis", "ParC", "ParA"],
    partial_mode_mapping: { ParD: "armed_home", ParB: "armed_night",
      ParC: "armed_custom_bypass", ParA: "armed_vacation" },
  }};
  assert.equal(context.byAlarmModes(panel).join(),
    "disarmed,armed_vacation,armed_night,armed_custom_bypass,armed_home,armed_away");
});

test("compact badges count overlapping categories independently and hide stale counts", () => {
  const panel = { state: "arming", attributes: {
    zone_in_memoria: ["A"], zone_aperte: ["A", "B"], zone_escluse: ["B", "C", "D"],
  }};
  const badges = context.byAlarmBadges(panel, true);
  assert.equal(badges.map(b => b.value).join(), "1,2,3");
  assert.equal(badges.map(b => b.color).join(), "#d32f2f,#1565c0,#8e44c5");
  assert.equal(badges[1].label, "Zone aperte");
  panel.state = "unavailable";
  assert.equal(context.byAlarmBadges(panel).length, 0);
});

test("compact card keeps the countdown last, including after a badge disappears", () => {
  const { card, attributes } = fixture();
  card._clock = {};
  card._fitIndicators = () => {};
  let children;
  card._indicators = { replaceChildren: (...nodes) => { children = nodes; } };
  const create = context.document.createElement;
  context.document.createElement = () => ({ style: {}, append() {}, setAttribute() {} });
  try {
    attributes.zone_aperte = ["A"];
    card._updateBadges();
    assert.deepEqual(children, [card._clock]);
    attributes.byalarm_extended_dialog = true;
    card._updateBadges();
    assert.equal(children.length, 2);
    assert.equal(children[0].title, "Open zones: 1\nA");
    assert.equal(children.at(-1), card._clock);
    attributes.zone_aperte = [];
    card._updateBadges();
    assert.deepEqual(children, [card._clock]);
  } finally {
    context.document.createElement = create;
  }
});

test("compact alarm badge distinguishes area memory from the last alarm", () => {
  const panel = { state: "disarmed", attributes: { zone_ultimo_allarme: ["A", "B"] } };
  assert.equal(context.byAlarmBadges(panel).length, 0);
  panel.attributes.allarme_in_memoria = true;
  assert.equal(context.byAlarmBadges(panel)[0].value, "!");
  panel.state = "triggered";
  assert.equal(context.byAlarmBadges(panel)[0].value, 2);
});

test("shield follows memory, open zones, exclusions and then panel state", () => {
  const data = context.byAlarmSummary({});
  const color = () => context.byAlarmTone("disarmed", data);
  assert.equal(color(), "#9e9e9e");
  assert.equal(context.byAlarmTone("armed_night", data), "#43a047");
  data.excluded.push("A");
  assert.equal(color(), "#8e44c5");
  data.opened.push("B");
  assert.equal(color(), "split");
  assert.equal(context.byAlarmTone("armed_night", data), "split");
  assert.equal(context.byAlarmTone("triggered", data), "#d32f2f");
  assert.equal(context.byAlarmTone("disarmed", { ...data, excluded: [] }), "#1565c0");
  data.active = true;
  assert.equal(color(), "#d32f2f");
  assert.equal(context.byAlarmTone("armed_away", data), "#d32f2f");
});

test("compact shield preserves the native style by default and restores it on opt-out", () => {
  const { card, attributes } = fixture();
  let color = "native";
  const icon = { querySelector: () => null, style: {
    getPropertyValue: () => color, getPropertyPriority: () => "",
    setProperty: (_, value) => { color = value; }
  } };
  card._innerCard = {};
  card._fitIndicators = () => {};
  card._patchOptions = () => true;
  card._deepQueryAll = () => [icon];
  attributes.allarme_in_memoria = true;
  card._applyPatches();
  assert.equal(color, "native");
  attributes.byalarm_extended_dialog = true;
  card._applyPatches();
  assert.equal(color, "#d32f2f");
  delete attributes.byalarm_extended_dialog;
  card._applyPatches();
  assert.equal(color, "native");
});

test("immediate activation follows permissions, remapping and disarmed state", () => {
  const panel = { state: "disarmed", attributes: {
    available_insert_modes: ["Dis", "Tot", "ParA", "ParB"],
    partial_mode_mapping: { ParA: "armed_home", ParB: "armed_night" },
    immediate_insert_modes: ["ParA", "ParB"],
  }};
  assert.deepEqual([...context.immediateModes(panel)], ["ParA", "ParB"]);
  panel.attributes.immediate_insert_modes = ["ParB", "ParD"];
  assert.deepEqual([...context.immediateModes(panel)], ["ParB"]);
  panel.attributes.code_arm_required = true;
  assert.equal(context.immediateModes(panel).length, 0);
  panel.attributes.code_arm_required = false;
  panel.state = "arming";
  assert.equal(context.immediateModes(panel).length, 0);
});

test("immediate toggle sends only on click and resets on success or rejection", async () => {
  const create = context.document.createElement;
  let buttons = [];
  const nodes = { label: { offsetWidth: 104 }, input: { checked: false }, span: {}, "[role=alert]": {}, section: {
    replaceChildren() { buttons = []; }, appendChild(b) { buttons.push(b); },
    contains(b) { return buttons.includes(b); }
  }};
  const host = { style: {}, isConnected: true, attachShadow: () => ({ querySelector: k => nodes[k] }) };
  context.document.createElement = tag => tag === "div" ? host : {
    tag, children: [], appendChild(child) { this.children.push(child); }
  };
  const calls = [];
  const hass = { states: { panel: { state: "disarmed", attributes: {
    available_insert_modes: ["Tot", "ParA", "ParB", "ParC", "ParD"],
    immediate_insert_modes: ["Tot", "ParA", "ParB", "ParC", "ParD"],
    partial_mode_mapping: { ParA: "armed_home", ParB: "armed_night",
      ParC: "armed_custom_bypass", ParD: "armed_vacation" } } } },
    async callService(...args) { calls.push(args); if (calls.length === 5) throw Error("blocked"); } };
  try {
    const widget = context.bindImmediate({ appendChild() {} }, () => hass, "panel", () => {});
    widget.update();
    assert.equal(buttons.length, 0);
    const labels = ["Home", "Night", "Custom bypass", "Vacation", "Away"];
    const icons = ["home", "weather-night", "shield-half-full", "airplane", "lock"];
    for (const [i, mode] of ["ParA", "ParB", "ParC", "ParD", "Tot"].entries()) {
      nodes.input.checked = true;
      nodes.input.onchange();
      assert.equal(calls.length, i);
      const stale = buttons[i];
      assert.equal(stale.children[0].tag, "ha-icon");
      assert.equal(stale.children[0].icon, "mdi:" + icons[i]);
      assert.equal(stale.children[1].textContent, labels[i] + " now");
      await stale.onclick();
      await stale.onclick();
      assert.equal(nodes.input.checked, false);
      assert.equal(calls.length, i + 1);
      assert.deepEqual(JSON.parse(JSON.stringify(calls[i])),
        ["byalarm_saig", "arm_immediate", { entity_id: "panel", mode }]);
    }
    assert.equal(nodes["[role=alert]"].textContent, "blocked");
    const compact = context.bindImmediate({ appendChild() {} }, () => hass, "panel", () => {},
      true, {}, async state => state === "armed_night" && ({ mode: "ParB", confirmation: "reviewed" }));
    compact.update();
    nodes.input.checked = true;
    nodes.input.onchange();
    await buttons[1].onclick();
    assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), ["byalarm_saig", "arm_with_exclusions",
      { entity_id: "panel", immediate: true, mode: "ParB", confirmation: "reviewed" }]);
  } finally { context.document.createElement = create; }
});

test("tile, immediate actions and toggle share one HA card in both states", async () => {
  const create = context.document.createElement;
  const nodes = { label: { offsetWidth: 104 }, input: { checked: false }, span: {}, "[role=alert]": {}, section: {
    replaceChildren() { this.buttons = []; }, appendChild(b) { this.buttons.push(b); }
  }};
  const element = tag => ({
    tag, children: [], style: {},
    appendChild(child) { this.children.push(child); },
    attachShadow() { return { querySelector: key => nodes[key] }; }
  });
  const tile = element("tile");
  const captures = {};
  tile.addEventListener = (name, handler, capture) => { if (capture) captures[name] = handler; };
  tile.setConfig = config => { tile.config = config; };
  context.window.loadCardHelpers = async () => ({ createCardElement: async () => tile });
  context.document.createElement = element;
  context.ResizeObserver = class {};
  try {
    const card = Object.assign(new Card(), element("wrapper"));
    card._schedulePatch = card._updateBadges = () => {};
    card._config = { entity: "panel", icons: { armed_away: "mdi:lock-outline" } };
    card._hass = { states: { panel: { state: "disarmed", attributes: {
      available_insert_modes: ["Tot"], immediate_insert_modes: ["Tot"] } } } };
    await card._buildCard();
    assert.ok(captures.click && captures["value-changed"]);
    const [surface] = card.children;
    assert.equal(surface.tag, "ha-card");
    assert.equal(surface.children[0], tile);
    const controls = surface.children[1];
    assert.equal(nodes.label.className, "compact");
    assert.equal(nodes.span.textContent, "Immediate");
    assert.equal(nodes.input.ariaLabel, "Immediate activation");
    assert.equal(card._immediate.fit(200), 112);
    assert.equal(nodes.span.hidden, false);
    card._immediate.fit(60);
    assert.equal(nodes.span.hidden, true);
    card._hass.language = "it";
    card._immediate.update();
    assert.equal(nodes.span.textContent, "Immediata");
    assert.equal(card.getGridOptions().rows, 2);
    for (const checked of [false, true, false]) {
      nodes.input.checked = checked;
      nodes.input.onchange();
      assert.equal(card.children.length, 1);
      assert.equal(surface.children[1], controls);
      assert.equal(controls.hidden, false);
      assert.equal(nodes.section.buttons.length, Number(checked));
      if (checked) assert.equal(nodes.section.buttons[0].children[0].icon, "mdi:lock-outline");
    }
  } finally {
    context.document.createElement = create;
    delete context.ResizeObserver;
    delete context.window.loadCardHelpers;
  }
});

test("partial confirmation skips unrelated activity and respects remapped modes", async () => {
  const panel = { state: "disarmed", attributes: {
    partial_mode_mapping: { ParA: "armed_home", ParB: "armed_night" },
    zone_aperte: ["PIR"], zone_aperte_per_parziale: { ParB: [] },
  }};
  const prompts = [];
  const review = state => context.confirmPartialAttempt(() => panel, state, read => {
    prompts.push([...read().names]);
    return false;
  });
  assert.equal(await review("armed_night"), true);
  assert.equal(prompts.length, 0);
  panel.attributes.zone_aperte.push("Window");
  panel.attributes.zone_aperte_per_parziale.ParB = ["Window"];
  assert.equal(await review("armed_night"), false);
  assert.equal(await review("armed_home"), false);
  assert.equal(await review("disarmed"), true);
  assert.equal(await review("armed_away"), true);
  assert.deepEqual(prompts, [["Window"], ["PIR", "Window"]]);
});

test("confirmation rejects a stale click, changed mapping or lost permission", async () => {
  const panel = { state: "disarmed", attributes: {
    partial_mode_mapping: { ParA: "armed_night" }, zone_aperte: ["Window"],
    exclusion_confirmations: { ParA: "first", Tot: "total" } } };
  const review = (state, ask) => context.confirmPartialAttempt(() => panel, state, ask);
  assert.equal(await review("armed_night", read => {
    const before = read();
    panel.attributes.zone_aperte.push("Door");
    return before;
  }), false);
  assert.equal(await review("armed_away", read => read()).then(d => d.mode), "Tot");
  assert.equal(await review("armed_night", read => {
    const before = read();
    delete panel.attributes.exclusion_confirmations.ParA;
    return before;
  }), false);
  assert.equal(await review("armed_night", read => read()), false);
  assert.equal(await review("armed_night", read => {
    panel.attributes.partial_mode_mapping.ParA = "armed_home";
    return read();
  }), false);
});

function livePromptFixture(t) {
  const { card, attributes } = fixture();
  card.isConnected = true;
  card.appendChild = () => {};
  card._innerCard = null;
  card._hass.states.panel.state = "disarmed";
  Object.assign(attributes, {
    partial_mode_mapping: { ParA: "armed_night" }, zone_aperte: ["PIR", "Door"],
    zone_aperte_per_parziale: { ParA: ["Door"] }, exclusion_confirmations: { ParA: "first" }
  });
  const buttons = [{}, {}, {}], headings = [{}, {}];
  const list = { replaceChildren(...rows) { this.names = rows.map(row => row.textContent); } };
  const dialog = {
    querySelector: key => key === "ul" ? list : {},
    querySelectorAll: key => key === "button" ? buttons : headings,
    showModal() { this.open = true; }, close() { this.open = false; }
  };
  const create = context.document.createElement;
  t.after(() => { context.document.createElement = create; });
  context.document.createElement = () => ({
    attachShadow: () => ({ querySelector: () => dialog }), remove() {}
  });
  const push = (names, token) => {
    attributes.zone_aperte_per_parziale.ParA = names;
    attributes.exclusion_confirmations.ParA = token;
    card.hass = { ...card._hass };
  };
  return { card, attributes, buttons, list, dialog, push };
}

test("same live dialog switches between both actions and tracks only relevant zones", async t => {
  const { card, buttons, list, dialog, push } = livePromptFixture(t);
  const [, normal, exclude] = buttons;
  const decision = card._reviewCompact("armed_night");
  assert.deepEqual(list.names, ["Door"]);
  assert.ok(normal.disabled && !exclude.disabled);
  push(["Window", "Door"], "both");
  assert.deepEqual(list.names, ["Door", "Window"]);
  push(["Window"], "window");
  assert.deepEqual(list.names, ["Window"]);
  push([], undefined);
  assert.ok(dialog.open && !normal.disabled && exclude.disabled);
  assert.deepEqual(list.names, []);
  push(["Door"], "latest");
  assert.ok(dialog.open && normal.disabled && !exclude.disabled);
  exclude.onclick();
  const result = await decision;
  assert.equal(result.confirmation, "latest");
  assert.equal(result.mode, "ParA");
});

test("clearing the last zone requires explicit normal arming", async t => {
  const { card, buttons, dialog, push } = livePromptFixture(t);
  const decision = card._reviewCompact("armed_night");
  push([], undefined);
  buttons[2].onclick();
  assert.ok(dialog.open);
  buttons[1].onclick();
  assert.equal(await decision, true);
});

test("stale click updates the list without sending and lost permission leaves Cancel", async t => {
  const { card, attributes, buttons, dialog, list, push } = livePromptFixture(t);
  const decision = card._reviewCompact("armed_night");
  attributes.zone_aperte_per_parziale.ParA.push("Window");
  buttons[2].onclick();
  assert.ok(dialog.open);
  assert.deepEqual(list.names, ["Door", "Window"]);
  push(["Door"], undefined);
  assert.ok(buttons[1].disabled && buttons[2].disabled);
  buttons[0].onclick();
  assert.equal(await decision, false);
});

test("a panel state change closes the active review", async t => {
  const { card, dialog, push } = livePromptFixture(t);
  const decision = card._reviewCompact("armed_night");
  card._hass.states.panel.state = "arming";
  push([], undefined);
  assert.equal(await decision, false);
  assert.equal(dialog.open, false);
});

test("extended badge and controls share mode icons and preserve alarm and transition symbols", () => {
  const expected = {
    disarmed: "mdi:shield-off-outline", armed_away: "mdi:lock",
    armed_night: "mdi:weather-night", armed_home: "mdi:home",
    armed_vacation: "mdi:airplane", armed_custom_bypass: "mdi:shield-half-full",
  };
  for (const [mode, icon] of Object.entries(expected)) {
    assert.equal(context.byAlarmModeIcon(mode), icon);
    assert.equal(context.byAlarmModeIcon(mode, { [mode]: "mdi:star" }), "mdi:star");
  }
  for (const state of ["arming", "disarming", "pending"]) {
    assert.equal(context.byAlarmModeIcon(state), "mdi:shield-half-full");
  }
  assert.equal(context.byAlarmModeIcon("triggered", { triggered: "mdi:star" }), "mdi:shield-alert");
});

test("arming title follows language and the configured mode label", () => {
  assert.equal(context.armingTitle("armed_night", false), "Arming Night");
  assert.equal(context.armingTitle("armed_night", true), "Inserimento Notte");
  assert.equal(context.armingTitle("armed_home", true, { armed_home: "Perimetro" }), "Inserimento Perimetro");
});

test("original SAIG keeps native tile services and selection events", async t => {
  const { card, dialog } = livePromptFixture(t);
  card._hass.states.panel.attributes = { zone_aperte: ["Door"], supported_features: 6 };
  assert.equal(card._tileHass(card._hass), card._hass);
  card._armCompact = () => assert.fail("unexpected arming interception");
  for (const type of ["click", "value-changed"]) {
    await card._compactSelection({
      type, composedPath: () => [{ id: "option-armed_away" }], detail: { value: "armed_away" },
      stopImmediatePropagation: () => assert.fail("native event stopped"),
      preventDefault: () => assert.fail("native selection cancelled"),
    });
  }
  assert.ok(!dialog.open);
});

test("compact option stops native dispatch and reviews only the relevant door", async t => {
  const { card, attributes, buttons, list, dialog, push } = livePromptFixture(t);
  attributes.available_insert_modes = ["Dis", "ParA", "Tot"];
  const calls = [];
  card._hass.callService = async (...args) => calls.push(args);
  let stopped = 0;
  const event = { type: "click", composedPath: () => [{}, { id: "option-armed_night" }],
    stopImmediatePropagation() { stopped++; }, preventDefault() {} };
  const pending = card._compactSelection(event);
  assert.equal(stopped, 1);
  assert.ok(dialog.open);
  assert.deepEqual(list.names, ["Door"]);
  await card._compactSelection({ ...event, type: "value-changed", detail: { value: "armed_night" } });
  assert.equal(stopped, 2);
  assert.equal(calls.length, 0);
  buttons[2].onclick();
  await pending;
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1], "arm_with_exclusions");
  push([], undefined);
  await card._compactSelection(event);
  assert.equal(calls[1][1], "alarm_arm_night");
});

test("compact rejection after a late push needs a fresh explicit decision", async t => {
  const { card, attributes, buttons, dialog, push } = livePromptFixture(t);
  attributes.available_insert_modes = ["Dis", "ParA"];
  push([], undefined);
  let calls = 0;
  card._hass.callService = async () => {
    calls++;
    push(["Door"], "late");
    throw new Error("Panel rejected arming (error 23)");
  };
  const args = ["alarm_control_panel", "alarm_arm_night", { entity_id: "panel" }];
  const pending = card._armCompact("panel", "armed_night", args);
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(dialog.open);
  buttons[0].onclick();
  await pending;
  assert.equal(calls, 1);
  push([], undefined);
  card._hass.callService = async () => { calls++; throw new Error("error 23"); };
  await assert.rejects(card._armCompact("panel", "armed_night", args), /error 23/);
  assert.equal(calls, 2);
});

test("compact native tile reviews only arming for its own entity", async () => {
  const { card, attributes } = fixture();
  card.isConnected = true;
  card._hass.states.panel.state = "disarmed";
  Object.assign(attributes, { partial_mode_mapping: { ParB: "armed_night" },
    available_insert_modes: ["Dis", "ParB", "Tot"] });
  const calls = [];
  card._hass.callService = async (...args) => calls.push(args);
  const local = card._tileHass(card._hass);
  const args = ["alarm_control_panel", "alarm_arm_night", {}, { entity_id: ["panel"] }];
  card._reviewCompact = async () => false;
  await local.callService(...args);
  assert.equal(calls.length, 0);
  card._reviewCompact = async state => {
    assert.equal(state, "armed_night");
    return { mode: "ParB", confirmation: "checked" };
  };
  await local.callService(...args);
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])), ["byalarm_saig", "arm_with_exclusions",
    { entity_id: "panel", immediate: false, mode: "ParB", confirmation: "checked" }]);
  await local.callService("alarm_control_panel", "alarm_disarm", { entity_id: "panel" });
  await local.callService("alarm_control_panel", "alarm_arm_away", { entity_id: "other" });
  assert.equal(calls[1][1], "alarm_disarm");
  assert.equal(calls[2][1], "alarm_arm_away");
  delete card._reviewCompact;
  attributes.zone_aperte = ["PIR"];
  attributes.zone_aperte_per_parziale = { ParB: [] };
  await local.callService(...args);
  assert.deepEqual(calls[3], args);
});
