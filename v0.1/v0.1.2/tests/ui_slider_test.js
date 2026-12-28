/* Interactive frontend test for the V0.1.2 amount slider, beaker contents and
 * auto-draw UI. Evaluates real app.js inside a DOM stub and checks real HTTP
 * server validation for illegal inputs.
 *
 * Usage: node tests/ui_slider_test.js [baseUrl]   (default http://127.0.0.1:8765)
 */

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const BASE = process.argv[2] || "http://127.0.0.1:8765";
const APP = path.join(__dirname, "..", "src", "web", "static", "app.js");

let failures = 0;
function check(name, condition, detail) {
  if (condition) {
    console.log(`  PASS  ${name}`);
  } else {
    failures += 1;
    console.log(`  FAIL  ${name}${detail ? " :: " + detail : ""}`);
  }
}

function makeElement(id) {
  const classes = new Set();
  return {
    id, textContent: "", innerHTML: "", value: "", disabled: false, dataset: {}, className: "", title: "",
    style: { setProperty() {}, removeProperty() {} },
    classList: {
      add(...c) { c.forEach((x) => classes.add(x)); },
      remove(...c) { c.forEach((x) => classes.delete(x)); },
      toggle(c, force) { if (force === undefined) { classes.has(c) ? classes.delete(c) : classes.add(c); } else if (force) classes.add(c); else classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    querySelectorAll: () => [], querySelector: () => null,
    setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    appendChild() {}, addEventListener() {},
    onclick: null, oninput: null, onchange: null,
  };
}

function makeDocument() {
  const cache = new Map();
  return {
    getElementById(id) {
      if (!cache.has(id)) {
        const el = makeElement(id);
        if (id === "selection-panel") {
          let html = "";
          Object.defineProperty(el, "innerHTML", {
            get() { return html; },
            set(value) {
              html = value;
              // Mirror browser behaviour: assigning innerHTML recreates child
              // inputs with their rendered value attributes.
              for (const childId of ["amount-slider", "amount-input"]) {
                const tag = value.match(new RegExp(`<[^>]*id="${childId}"[^>]*>`));
                if (!tag || !cache.has(childId)) continue;
                const attrValue = tag[0].match(/value="([^"]*)"/);
                if (attrValue) cache.get(childId).value = attrValue[1];
              }
            },
          });
        }
        cache.set(id, el);
      }
      return cache.get(id);
    },
    querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
    __cache: cache,
  };
}

function makeApp(state) {
  const document = makeDocument();
  const sandbox = {
    document,
    fetch: () => Promise.reject(new Error("network disabled in slider test")),
    setTimeout: () => 0, clearTimeout: () => {}, console,
    __state: state,
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP, "utf8"), sandbox, { filename: "app.js" });
  vm.runInContext("state = __state; render();", sandbox);
  return {
    document,
    el: (id) => document.getElementById(id),
    run: (expr) => vm.runInContext(expr, sandbox),
    set: (expr) => vm.runInContext(expr, sandbox),
  };
}

function slide(app, value) {
  const el = app.el("amount-slider");
  el.value = String(value);
  el.oninput({ target: el });
}

function attr(html, elementId, name) {
  const tag = html.match(new RegExp(`<[^>]*id="${elementId}"[^>]*>`));
  if (!tag) return null;
  const m = tag[0].match(new RegExp(`${name}="([^"]*)"`));
  return m ? m[1] : null;
}

async function post(endpoint, payload) {
  const res = await fetch(BASE + endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return { status: res.status, data: await res.json().catch(() => ({})) };
}

(async function main() {
  console.log(`UI slider test against ${BASE}`);
  const initial = await (await fetch(BASE + "/api/state")).json();
  if (!initial || !initial.players) {
    throw new Error("Could not load live state from " + BASE);
  }

  const state = JSON.parse(JSON.stringify(initial));
  state.players.player.inventory = [
    { card_id: "naoh_s", name: "氢氧化钠固体", card_type: "substance", phase: "s",
      available_amount: 10, amount_unit: "g", minimum_increment: 0.01,
      molar_mass: 39.997, concentration: null, draw_amount: 40, risk_level: "warning" },
    { card_id: "nacl_aq", name: "氯化钠溶液", card_type: "substance", phase: "aq",
      available_amount: 100, amount_unit: "mL", minimum_increment: 1,
      molar_mass: 58.44, concentration: 1.0, draw_amount: 100, risk_level: "normal" },
    { card_id: "co2_g", name: "二氧化碳气体", card_type: "substance", phase: "g",
      available_amount: 0.02, amount_unit: "mol", minimum_increment: 0.005,
      molar_mass: 44.009, concentration: null, draw_amount: 0.02, risk_level: "normal" },
  ];

  const app = makeApp(state);
  const html = () => app.el("selection-panel").innerHTML;

  console.log("[1] solid mass (0.01 g increment) bidirectional sync");
  app.run('onCardClick("naoh_s")');
  check("slider max equals stock / increment", attr(html(), "amount-slider", "max") === "1000",
    attr(html(), "amount-slider", "max"));
  check("slider step is 1 integer tick", attr(html(), "amount-slider", "step") === "1");
  check("initial slider value covers full stock", app.el("amount-slider").value === "1000"
    || attr(html(), "amount-slider", "value") === "1000");

  slide(app, 500);
  check("slider -> input text updates to 5", app.run("ui.amountText") === "5", app.run("ui.amountText"));
  check("slider -> current invested amount shown",
    app.el("amount-current").textContent.includes("当前投入 5 g"), app.el("amount-current").textContent);
  check("slider -> estimated remaining shown",
    app.el("amount-preview").textContent.includes("预计剩余 5 g"), app.el("amount-preview").textContent);

  app.el("amount-input").oninput({ target: { value: "2.34" } });
  check("input text -> slider position syncs", app.el("amount-slider").value === "234",
    app.el("amount-slider").value);
  check("input text -> canonical amount exact", Math.abs(app.run("previewAmount().canonical") - 2.34) < 1e-9);
  check("input text -> remaining preview updates",
    app.el("amount-preview").textContent.includes("预计剩余 7.66 g"), app.el("amount-preview").textContent);

  console.log("[2] unit switching (g <-> mol)");
  app.el("unit-select").onchange({ target: { value: "mol" } });
  check("unit switch keeps canonical amount", Math.abs(app.run("previewAmount().canonical") - 2.34) < 0.005,
    String(app.run("previewAmount().canonical")));
  check("unit switch keeps slider step position", app.el("amount-slider").value === "234",
    app.el("amount-slider").value);
  check("unit switch converts displayed text to mol", app.run("ui.amountUnit") === "mol"
    && Math.abs(Number(app.run("ui.amountText")) - 2.34 / 39.997) < 1e-6, app.run("ui.amountText"));
  check("unit switch keeps slider max in canonical steps", attr(html(), "amount-slider", "max") === "1000");

  console.log("[3] invalid input and precision");
  app.el("amount-input").oninput({ target: { value: "abc" } });
  check("illegal characters rejected without moving slider",
    app.run("previewAmount().error").length > 0 && app.el("amount-slider").value === "234");
  app.el("amount-input").oninput({ target: { value: "2.345" } });
  check("off-increment input rejected", app.run("previewAmount().error").includes("最小刻度")
    && app.el("amount-slider").value === "234", app.run("previewAmount().error"));
  app.el("amount-input").oninput({ target: { value: "0" } });
  check("zero input rejected", app.run("previewAmount().error").length > 0
    && app.el("amount-slider").value === "234");

  console.log("[4] stock change recomputes slider range");
  app.el("unit-select").onchange({ target: { value: "g" } });
  app.el("amount-input").oninput({ target: { value: "2" } });
  check("valid text input syncs slider to 200 steps", app.el("amount-slider").value === "200");
  state.players.player.inventory[0].available_amount = 1;
  app.set("render()");
  check("slider max shrinks with stock", attr(html(), "amount-slider", "max") === "100",
    attr(html(), "amount-slider", "max"));
  check("stale amount is flagged", app.run("previewAmount().error").includes("库存不足"),
    app.run("previewAmount().error"));

  console.log("[5] solution volume (1 mL increment, mL <-> L)");
  app.run('onCardClick("nacl_aq")');
  check("solution slider max = 100", attr(html(), "amount-slider", "max") === "100");
  slide(app, 25);
  check("solution slider -> 25 mL", app.run("ui.amountText") === "25"
    && Math.abs(app.run("previewAmount().canonical") - 25) < 1e-9);
  app.el("unit-select").onchange({ target: { value: "L" } });
  check("solution unit switch mL -> L", app.run("ui.amountUnit") === "L"
    && Math.abs(Number(app.run("ui.amountText")) - 0.025) < 1e-9, app.run("ui.amountText"));
  check("solution canonical unchanged after unit switch",
    Math.abs(app.run("previewAmount().canonical") - 25) < 1e-6);
  check("solution remaining preview",
    app.el("amount-preview").textContent.includes("预计剩余 75 mL"), app.el("amount-preview").textContent);

  console.log("[6] gas amount (0.005 mol increment)");
  app.run('onCardClick("co2_g")');
  check("gas slider max = 4 steps", attr(html(), "amount-slider", "max") === "4");
  slide(app, 3);
  check("gas slider produces exact 0.015 mol", app.run("ui.amountText") === "0.015"
    && Math.abs(app.run("previewAmount().canonical") - 0.015) < 1e-9, app.run("ui.amountText"));
  app.el("amount-input").oninput({ target: { value: "0.012" } });
  check("gas off-increment rejected", app.run("previewAmount().error").includes("最小刻度")
    && app.el("amount-slider").value === "3");

  console.log("[7] main beaker contents with many species");
  state.beaker.dissolved_species = Array.from({ length: 15 }, (_, i) => ({
    species: `X${i}^+`, display: `X${i}⁺`, amount: 0.001 * (i + 1),
    concentration: 0.01 * (i + 1), phase: "aq", mass_g: 0.1 * (i + 1),
  }));
  state.beaker.precipitates = [{ species: "CaCO3", display: "CaCO3", amount: 0.012,
    concentration: null, phase: "s", mass_g: 1.201 }];
  state.beaker.temperature_effects = [
    { card_id: "cond_heat", card_name: "加热", delta: 20, remaining_rounds: 2, owner: "player" },
    { card_id: "cond_cool", card_name: "冷却", delta: -20, remaining_rounds: 3, owner: "bot" },
  ];
  state.beaker.temperature_C = 25;
  state.players.player.last_draw = { message: "获得新物质卡：氯化钠溶液 +100 mL。", round: 1 };
  app.set("render()");
  const beakerHtml = app.el("beaker-contents").innerHTML;
  check("all 15 species rendered in main view",
    state.beaker.dissolved_species.every((s) => beakerHtml.includes(s.display)));
  check("species count shown in zone header", beakerHtml.includes("溶液中的离子与分子")
    && beakerHtml.includes('class="zone-count">15<'));
  check("amounts and units shown", beakerHtml.includes("mol") && beakerHtml.includes("mol/L")
    && beakerHtml.includes(" g"));
  check("no table markup and zone items wrap without internal scroll",
    !beakerHtml.includes("<table") && beakerHtml.includes("zone-items")
    && !beakerHtml.includes("contents-scroll"));
  check("temperature effects shown with remaining rounds",
    app.el("temperature-effects").innerHTML.includes("加热 +20 °C · 余 2 轮")
    && app.el("temperature-effects").innerHTML.includes("冷却 -20 °C · 余 3 轮"));
  check("persistent auto draw hint is absent from main UI",
    !app.document.__cache.has("auto-draw-hint"));

  console.log("[8] server validation cannot be bypassed by frontend preview");
  const fresh = await post("/api/new", { task_id: "T01", difficulty: "normal", human_role: "attacker", seed: 2026 });
  check("POST /api/new -> 200", fresh.status === 200);
  const ownedSubstance = fresh.data.players.player.inventory.find(
    (c) => c.card_type === "substance" && c.available_amount >= c.minimum_increment * 1.5
  );
  const invalid = ownedSubstance
    ? await post("/api/submit", {
        substance_card_id: ownedSubstance.card_id,
        substance_amount: ownedSubstance.minimum_increment * 1.5,
        substance_unit: ownedSubstance.amount_unit,
        condition_card_ids: [], operation_params: {},
      })
    : { status: 400, data: { error: "no substance card" } };
  check("off-increment amount rejected by server", invalid.status === 400
    && String(invalid.data.error).includes("最小刻度"), JSON.stringify(invalid.data));
  const overStock = ownedSubstance
    ? await post("/api/submit", {
        substance_card_id: ownedSubstance.card_id,
        substance_amount: 99999,
        substance_unit: ownedSubstance.amount_unit,
        condition_card_ids: [], operation_params: {},
      })
    : { status: 400 };
  check("over-stock amount rejected by server", overStock.status === 400, JSON.stringify(overStock.data));
  const beforeDraw = fresh.data.players.player.inventory;
  const drawAttempt = await post("/api/draw", {});
  const afterDraw = (await (await fetch(BASE + "/api/state")).json()).players.player.inventory;
  check("POST /api/draw rejected with explicit message", drawAttempt.status === 400
    && String(drawAttempt.data.error).includes("自动获得"), JSON.stringify(drawAttempt.data));
  check("POST /api/draw grants no cards", JSON.stringify(beforeDraw) === JSON.stringify(afterDraw));

  console.log(failures === 0 ? "\nUI slider test: all checks passed" : `\nUI slider test: ${failures} check(s) failed`);
  process.exit(failures === 0 ? 0 : 1);
})();
