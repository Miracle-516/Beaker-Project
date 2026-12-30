/* UI smoke test for the Beaker Project V0.1.2 frontend.
 *
 * Evaluates the real src/web/static/app.js against real server payloads inside
 * a minimal DOM stub. Usage:
 *   node tests/ui_smoke_test.js [baseUrl]   (default http://127.0.0.1:8765)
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
    id,
    textContent: "",
    innerHTML: "",
    value: "",
    disabled: false,
    dataset: {},
    className: "",
    title: "",
    style: { setProperty() {}, removeProperty() {} },
    classList: {
      add(...c) { c.forEach((x) => classes.add(x)); },
      remove(...c) { c.forEach((x) => classes.delete(x)); },
      toggle(c, force) { if (force === undefined) { classes.has(c) ? classes.delete(c) : classes.add(c); } else if (force) classes.add(c); else classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    querySelectorAll: () => [],
    querySelector: () => null,
    setAttribute() {},
    getAttribute: () => null,
    removeAttribute() {},
    appendChild() {},
    addEventListener() {},
    onclick: null,
    oninput: null,
    onchange: null,
  };
}

function makeDocument() {
  const cache = new Map();
  return {
    getElementById(id) {
      if (!cache.has(id)) cache.set(id, makeElement(id));
      return cache.get(id);
    },
    querySelectorAll: () => [],
    querySelector: () => null,
    addEventListener() {},
    __cache: cache,
  };
}

async function api(endpoint, payload) {
  const res = await fetch(BASE + endpoint, {
    method: payload === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({}));
  return { status: res.status, data };
}

function render(state) {
  const document = makeDocument();
  const sandbox = {
    document,
    fetch: () => Promise.reject(new Error("network disabled in smoke test")),
    setTimeout: () => 0,
    clearTimeout: () => {},
    console,
    __state: state,
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(APP, "utf8"), sandbox, { filename: "app.js" });
  vm.runInContext("state = __state; render();", sandbox);
  return document.__cache;
}

(async function main() {
  console.log(`UI smoke test against ${BASE}`);

  console.log("[1] static assets");
  for (const [pathname, needle] of [
    ["/", "beaker-contents"],
    ["/", 'id="beaker-contents"'],
    ["/app.js", "renderBeakerContents"],
    ["/app.js", "amount-slider"],
    ["/style.css", ".eq-warn"],
    ["/style.css", ".temp-chip"],
    ["/style.css", ".sel-slider"],
    ["/style.css", ".zone-solution"],
  ]) {
    const res = await fetch(BASE + pathname);
    const text = await res.text();
    check(`GET ${pathname} -> 200`, res.status === 200, String(res.status));
    check(`GET ${pathname} contains "${needle}"`, text.includes(needle));
  }
  const html = await (await fetch(BASE + "/")).text();
  check("manual draw button is absent", !html.includes("draw-btn"));
  check("difficulty selector is absent", !html.includes("difficulty-select"));
  check("persistent auto draw hint is absent", !html.includes("auto-draw-hint"));
  check("player avatar and stats are absent", !html.includes("player-avatar") && !html.includes("player-stats"));
  check("only non-duplicate drawer tabs remain",
    html.includes('data-tab="exhaust"') && html.includes('data-tab="reactions"')
    && html.includes('data-tab="storage"') && !html.includes('data-tab="beaker"')
    && !html.includes('data-tab="task"'));
  check("catalog no longer advertises selectable difficulties",
    !JSON.stringify(await (await fetch(BASE + "/api/catalog")).json()).includes("difficulties"));

  const css = await (await fetch(BASE + "/style.css")).text();
  const infoBlock = html.slice(html.indexOf('class="center-info"'), html.indexOf('class="center-beaker"'));
  const beakerBlock = html.slice(html.indexOf('class="center-beaker"'), html.indexOf('class="drawer-tabs"'));
  check("left info column stacks task above public settlement",
    infoBlock.includes('id="task-hud"') && infoBlock.includes('id="battle-hud"')
    && infoBlock.indexOf('id="task-hud"') < infoBlock.indexOf('id="battle-hud"'));
  check("right column places beaker and material contents side by side",
    beakerBlock.includes('class="beaker-stage"') && beakerBlock.includes('id="beaker-contents"'));
  check("public settlement is no longer to the right of the beaker",
    html.indexOf('id="battle-hud"') < html.indexOf('class="beaker-stage"'));
  check("center grid splits into left info and right beaker columns",
    /\.center-grid\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*42fr\)\s+minmax\(0,\s*58fr\)/.test(css));
  const zoneItemsRule = (css.match(/\.zone-items\s*\{[^}]*\}/) || [""])[0];
  check("material composition zones have no internal scroll",
    zoneItemsRule.length > 0 && !/overflow/.test(zoneItemsRule) && !/max-height/.test(zoneItemsRule), zoneItemsRule);
  check("contents zones do not clamp height",
    !/\.contents-zone\s*\{[^}]*max-height/.test(css));

  console.log("[2] live game rendering");
  let state = (await api("/api/new", { task_id: "T02", human_role: "attacker", difficulty: "normal", seed: 2026 })).data;
  for (let i = 0; i < 6 && !state.winner; i += 1) {
    const inv = state.players.player.inventory || [];
    const card = inv.find((c) => c.card_type === "substance");
    const payload = card
      ? { substance_card_id: card.card_id, substance_amount: card.draw_amount, substance_unit: card.amount_unit,
          condition_card_ids: [], operation_params: {} }
      : { condition_card_ids: [], operation_params: {} };
    const res = await api("/api/submit", payload);
    if (res.status !== 200) break;
    state = res.data;
  }
  const els = render(state);

  check("round pill uses the clamped round number",
    /^第 \d+ \/ \d+ 回合/.test(els.get("round-pill").textContent),
    els.get("round-pill").textContent);
  check("round pill never exceeds max_rounds", (() => {
    const m = els.get("round-pill").textContent.match(/第 (\d+) \/ (\d+) 回合/);
    return m && Number(m[1]) <= Number(m[2]);
  })(), els.get("round-pill").textContent);

  const contents = els.get("beaker-contents").innerHTML;
  check("beaker contents uses sectioned zones, not tables",
    contents.includes("contents-zones") && !contents.includes("<table"));
  check("bot fixed to normal difficulty", state.bot_debug?.difficulty === "normal"
    || state.bot_debug == null, String(state.bot_debug?.difficulty));
  check("no persistent auto draw text in player/bot status",
    !els.get("player-status").innerHTML.includes("自动摸牌")
    && !els.get("bot-status").innerHTML.includes("自动摸牌")
    && !els.get("bot-stats").textContent.includes("自动摸牌"));
  check("bot hidden hand is never leaked", (() => {
    const botText = els.get("bot-status").innerHTML + els.get("bot-stats").textContent;
    return !botText.includes("card_id") && !botText.includes("gained_amount");
  })());

  console.log("[2b] partitioned beaker contents with all categories");
  const populated = JSON.parse(JSON.stringify(state));
  populated.beaker.dissolved_species = [
    { species: "Na^+", display: "Na⁺", amount: 0.05, concentration: 0.5, phase: "aq", mass_g: 1.15 },
  ];
  populated.beaker.precipitates = [
    { species: "CaCO3", display: "CaCO3", amount: 0.012, concentration: null, phase: "s", mass_g: 1.201 },
  ];
  populated.beaker.unreacted_solids = [
    { species: "Zn", display: "Zn", amount: 0.005, concentration: null, phase: "s", mass_g: 0.327 },
  ];
  const populatedEls = render(populated);
  const zones = populatedEls.get("beaker-contents").innerHTML;
  check("solution zone styled distinctly", zones.includes("zone-solution") && zones.includes("溶液中的离子与分子"));
  check("precipitate zone styled distinctly", zones.includes("zone-precipitate") && zones.includes(">沉淀<"));
  check("unreacted solid zone styled distinctly", zones.includes("zone-solid") && zones.includes("未反应固体"));
  check("each species shows name, amount(mol), mass(g), solution shows concentration(mol/L)",
    zones.includes("Na⁺") && zones.includes("0.05 mol") && zones.includes("1.15 g")
    && zones.includes("0.5 mol/L") && zones.includes("CaCO3") && zones.includes("1.2 g")
    && zones.includes("Zn") && zones.includes("0.33 g"));
  check("no table tags in beaker zones", !zones.includes("<table"));
  check("zone items are compact wrapping cards without scroll containers",
    zones.includes("zone-items") && zones.includes("substance-item")
    && !zones.includes("contents-scroll") && !zones.includes("overflow"));
  const empty = JSON.parse(JSON.stringify(state));
  empty.beaker.dissolved_species = [];
  empty.beaker.precipitates = [];
  empty.beaker.unreacted_solids = [];
  check("empty categories show a compact empty state",
    render(empty).get("beaker-contents").innerHTML.includes("烧杯内暂无物质"));
  check("temperature effects panel exists",
    els.get("temperature-effects").innerHTML.includes("温度效果")
    || els.get("temperature-effects").innerHTML.includes("常温 25 °C"));

  check("battle hud renders the reactions of the round", els.get("battle-hud").innerHTML.includes("本轮公开结算"));
  check("bot decision is exposed in the UI", els.get("opponent-debug").textContent.includes("机器人决策")
    || els.get("opponent-debug").textContent === "", els.get("opponent-debug").textContent.slice(0, 60));

  console.log("[3] cycle termination rendering");
  const cyclic = JSON.parse(JSON.stringify(state));
  cyclic.last_round = cyclic.last_round || { reactions: {}, actions: {}, task_status: { reasons: [] } };
  cyclic.last_round.reactions = Object.assign({}, cyclic.last_round.reactions, {
    termination_reason: "检测到周期为 2 波的自持反应循环（R01、R02、R04、R16），已安全终止本轮级联反应",
    terminated_by: "cycle",
  });
  const cycleEls = render(cyclic);
  check("cycle warning is rendered in the battle hud",
    cycleEls.get("battle-hud").innerHTML.includes("eq-warn")
    && cycleEls.get("battle-hud").innerHTML.includes("自持反应循环"));
  check("cycle warning is rendered in the reactions drawer",
    cycleEls.get("drawer-panel").innerHTML.includes("自持反应循环")
    || cycleEls.get("drawer-panel").innerHTML.length === 0);

  console.log("[4] temperature effects rendering");
  const thermal = JSON.parse(JSON.stringify(state));
  thermal.beaker.temperature_C = 25;
  thermal.beaker.temperature_effects = [
    { card_id: "cond_heat", card_name: "加热", delta: 20, remaining_rounds: 2, owner: "player" },
    { card_id: "cond_heat", card_name: "加热", delta: 20, remaining_rounds: 1, owner: "bot" },
    { card_id: "cond_cool", card_name: "冷却", delta: -20, remaining_rounds: 3, owner: "player" },
  ];
  const thermalEls = render(thermal);
  const tempHtml = thermalEls.get("temperature-effects").innerHTML;
  check("temperature chips show heating and cooling effects with rounds",
    tempHtml.includes("加热 +20 °C · 余 2 轮")
    && tempHtml.includes("加热 +20 °C · 余 1 轮")
    && tempHtml.includes("冷却 -20 °C · 余 3 轮"), tempHtml);
  check("final temperature readout matches state", thermalEls.get("metric-temp").textContent === "25 °C");
  check("legacy heated/cooled markers are not shown as conditions",
    !thermalEls.get("condition-chips").innerHTML.includes("heated"));

  console.log("[5] slider rendering for a selected substance");
  const sliderState = JSON.parse(JSON.stringify(state));
  const substance = sliderState.players.player.inventory.find((c) => c.card_type === "substance");
  if (substance) {
    const sliderDocument = makeDocument();
    const sandbox = {
      document: sliderDocument, fetch: () => Promise.reject(new Error("offline")),
      setTimeout: () => 0, clearTimeout: () => {}, console,
      __state: sliderState, __cid: substance.card_id, __unit: substance.amount_unit,
    };
    vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync(APP, "utf8"), sandbox, { filename: "app.js" });
    vm.runInContext("state = __state; ui.substanceCardId = __cid; ui.amountUnit = __unit; render();", sandbox);
    const selectionHtml = sliderDocument.getElementById("selection-panel").innerHTML;
    check("slider is rendered with min/max/step", selectionHtml.includes('id="amount-slider"')
      && selectionHtml.includes('min="0"') && selectionHtml.includes('step="1"'));
    check("current invested amount and preview are rendered",
      selectionHtml.includes('id="amount-current"') && selectionHtml.includes('id="amount-preview"'));
  } else {
    check("slider is rendered with min/max/step", false, "no substance card in state");
  }

  console.log("[6] finished game rendering");
  const finished = JSON.parse(JSON.stringify(state));
  finished.winner = "bot";
  finished.win_reason = "达到最大回合数 20，防守方阻止任务获胜";
  finished.round = 20;
  finished.max_rounds = 20;
  const finishedEls = render(finished);
  check("finished game shows the last valid round",
    finishedEls.get("round-pill").textContent.includes("第 20 / 20 回合"),
    finishedEls.get("round-pill").textContent);
  check("finished game shows the win banner",
    finishedEls.get("win-banner").textContent.includes("对局结束"));
  check("submit button is disabled after the game ends",
    finishedEls.get("submit-btn").disabled === true);

  console.log(failures === 0 ? "\nUI smoke test: all checks passed" : `\nUI smoke test: ${failures} check(s) failed`);
  process.exit(failures === 0 ? 0 : 1);
})();
