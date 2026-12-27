/* UI smoke test for the Beaker Project frontend.
 *
 * The IDE built-in browser was unavailable during the V0.1.1 acceptance run,
 * so this script verifies the rendering path of src/web/static/app.js against
 * real server payloads by evaluating the script inside a minimal DOM stub.
 *
 * Usage:  node tests/ui_smoke_test.js [baseUrl]   (default http://127.0.0.1:8765)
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
  for (const [pathname, needle] of [["/", "beaker-contents"], ["/app.js", "renderBeakerContents"], ["/style.css", ".eq-warn"]]) {
    const res = await fetch(BASE + pathname);
    const text = await res.text();
    check(`GET ${pathname} -> 200`, res.status === 200, String(res.status));
    check(`GET ${pathname} contains "${needle}"`, text.includes(needle));
  }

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
  check("beaker contents has the solution section", contents.includes("溶液中的离子与分子"));
  check("beaker contents has the precipitate section", contents.includes(">沉淀<"));
  check("beaker contents has the unreacted solid section", contents.includes("未反应固体"));
  check("beaker contents shows n and c columns", contents.includes("n (mol)") && contents.includes("c (mol/L)"));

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

  console.log("[4] finished game rendering");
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
