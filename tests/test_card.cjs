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

test("blocked reset stays visible, explains why and cancels pending confirmation", () => {
  const nodes = {};
  const box = { dataset: { question: "?" }, querySelector: key => nodes[key] = { focus() {} } };
  const panel = { state: "disarmed", attributes: {
    allarme_in_memoria: true, memory_reset_available: true } };
  const update = context.bindMemoryReset(box, () => panel, () => assert.fail("unexpected write"), () => true);
  update();
  nodes["#reset-start"].onclick();
  panel.attributes.memory_reset_available = false;
  panel.attributes.memory_reset_blocker = "disabled";
  update();
  assert.equal(box.hidden, false);
  assert.equal(nodes["#reset-start"].disabled, true);
  assert.equal(nodes["#confirm-reset"].hidden, true);
  assert.match(nodes["[role=status]"].textContent, /disabilitato/);
  panel.attributes.memory_reset_available = true;
  update();
  assert.equal(nodes["#reset-start"].disabled, false);
  assert.equal(nodes["[role=status]"].textContent, "");
  panel.attributes.allarme_in_memoria = false;
  update();
  assert.equal(box.hidden, true);
});

test("reset cancels, sends once and invalidates a stale confirmation", () => {
  const nodes = {};
  const box = { dataset: { question: "?", result: "done" },
    querySelector: key => nodes[key] = { focus() {} } };
  let panel = { state: "disarmed", attributes: Object.freeze({
    zone_in_memoria: ["A"], memory_reset_available: true }) };
  let sends = 0;
  const update = context.bindMemoryReset(box, () => panel, () => sends++);
  const click = key => nodes[key].onclick({ currentTarget: nodes[key] });
  update();
  click("#reset-start");
  update();
  assert.equal(nodes["[role=status]"].textContent, "?");
  click("#cancel-reset");
  assert.equal(nodes["[role=status]"].textContent, "");
  click("#reset-start");
  click("#reset-send");
  click("#reset-send");
  assert.equal(sends, 1);
  assert.deepEqual(panel.attributes.zone_in_memoria, ["A"]);
  click("#reset-start");
  panel = { ...panel };
  click("#reset-send");
  assert.equal(nodes["[role=status]"].textContent, "");
  assert.equal(sends, 1);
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
