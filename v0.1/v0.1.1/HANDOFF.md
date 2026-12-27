# 《烧杯计划 Beaker Project》V0.1.1 交接文档

> 依据当前工作区**实际文件与代码**编写，供全新 AI 会话无历史聊天记录时继续开发。
> 状态标记：**【已实现】**=代码存在；**【已测试】**=有自动化测试且最近一次运行通过；**【仅计划】**=无实际代码支持。
> 更新日期：2026-12-27（V0.1.1 系统性 Bug 修复轮）。

---

## 0. 版本与目录

```text
v0.1/
├── 《烧杯计划》v0.1规则.md      # 既有规则文档（V0.1 原版与 v0.1.1 均未修改）
├── run.py / README.md / HANDOFF.md / 玩家规则.md / src/ / tests/   # 原始 V0.1（未修改）
├── v0.1.1/                       # 本版本：V0.1 的系统性 Bug 修复
│   ├── run.py / README.md / HANDOFF.md / 玩家规则.md
│   ├── src/  (core / data / web)
│   └── tests/
└── v0.1.2/                       # 从 v0.1.1 完整克隆，作为下一阶段开发起点
```

- 三个版本的运行入口、静态资源路径与测试路径完全独立（均以 `__file__` 解析 `src/data` 与 `src/web/static`）。
- 版本之间不共享任何可写入的运行数据或临时状态文件（游戏状态全部在内存中，无落盘文件）。
- V0.1.1 是针对 V0.1 的**修复版本**，不改变核心回合制规则、不新增游戏机制。

---

## 1. V0.1.1 修复清单（本次全部改动）

### 1.1 反应引擎的循环反应（最高优先级）

| 项 | 内容 |
| --- | --- |
| 现象 | 玩家投入 CO₂、对方投入 CaCO₃ 且存在加热条件时，R01 / R02 / R04 / R16 相互触发，反应方程式区域连续出现 30 条重复方程式，直到跑满 16 波上限且没有任何提示。 |
| 根本原因 | `src/core/engine.py` 的级联循环只以「本波无可用反应」为终止条件，没有任何循环检测。V0.1 的简化单向反应表存在**闭合反应组**（R04 生成 Ca²⁺ 与 HCO₃⁻ → R16 生成 CO₃²⁻ 与 CO₂ → R01/R02 又消耗掉它们），组内反应的每一个反应物都能在组内被再生，因此可以无限自我触发。 |
| 修改内容 | 1) 新增 `_is_self_sustaining()`：按 `(物种, 相态)` 判定一组反应是否把自身消耗的反应物全部再生。<br>2) 新增 `_detect_cycle()`：结合「参与反应集合以 1–6 波为周期重复」与「该组反应自持闭合」两个信号判定循环；比较基于**反应身份**而非浮点数完全相等，因此反应量逐波变化也能识别；逐波衰减的重复视为正常级联，不误判。<br>3) 循环命中后安全终止级联，并在 `ReactionReport.termination_reason` / `terminated_by` / `cycle_info` 中记录原因与周期。<br>4) 未命中循环但达到 16 波上限时，以 `terminated_by = "wave_limit"` 明确报告，不再静默结束。<br>5) 前端在结算区（`.eq-warn`）与反应抽屉中显示终止提示。<br>6) 未截断方程式列表：已发生的每一波都完整保留在 `report.applied` / `report.waves` 中。 |
| 效果 | 复现场景由 16 波 / 30 条方程式变为 5 波 / 9 条方程式，并提示「检测到周期为 2 波的自持反应循环（R01、R02、R04、R16），已安全终止本轮级联反应」。每一波与每轮结束的元素、电荷、化学计量、非负校验仍然全部执行。 |
| 文件 | `src/core/engine.py`、`src/web/static/app.js`、`src/web/static/style.css` |
| 测试 | `tests/test_v011_fixes.py::ReactionCycleTests`（test_01 ~ test_05） |

### 1.2 操作卡与条件卡的联合出牌校验

| 项 | 内容 |
| --- | --- |
| 现象 | 同一行动中同时使用操作卡与条件卡时，操作卡看不到尚未应用的条件：蒸发 + 加热、蒸馏 + 加热、结晶 + 冷却被错误拒绝。 |
| 根本原因 | `Game.validate_action()` 先在模拟烧杯中执行操作卡，之后才校验条件卡归属；条件卡只被校验「是否在库存中」，从未被应用到模拟烧杯，因此操作前置条件读取到的是旧状态。 |
| 修改内容 | `validate_action()` 重新排序为：① 卡牌归属 / 类型 / 库存 / 单位 / 刻度 → ② 操作名额与高风险惩罚 → ③ 在临时烧杯副本上模拟本次物质投入 → ④ 在同一副本上应用本次条件卡与催化剂 → ⑤ 最后检查操作卡前置条件。校验阶段只使用副本，不修改正式烧杯状态；操作前置条件没有被跳过（无固体的过滤仍被拒绝）；催化剂仍只改变速率类别，不能绕过反应基础条件。 |
| 文件 | `src/core/game.py` |
| 测试 | `tests/test_v011_fixes.py::JointActionTests`（test_06 ~ test_12，其中 test_09 用探针直接断言操作执行时烧杯已带 `heated` 且温度 ≥ 60 °C） |

### 1.3 简化蒸发 / 蒸馏 / 结晶的操作条件

| 项 | 内容 |
| --- | --- |
| 现象 | 操作卡必须搭配条件卡才能使用，规则负担过重。 |
| 根本原因 | `_evaporate()` / `_distill()` 强制要求 `heated`、`_crystallize()` 强制要求 `cooled`。 |
| 修改内容 | 三张操作卡自带所需过程：蒸发与蒸馏内部临时加热到 80 °C，结晶内部临时冷却到 5 °C（`_with_process_temperature()`，`finally` 中恢复原温度）。**不额外永久改变烧杯的全局温度，不留下 `heated` / `cooled` 条件标记**；结晶阈值与蒸馏的挥发性限制完全不变；其余操作（过滤 / 稀释 / 倾析）的前置要求不变。机器人不再把加热、冷却卡当作这三张操作卡的必需组合条件（`bot._expand()` 中跳过），卡牌描述同步更新。 |
| 文件 | `src/core/operations.py`、`src/core/bot.py`、`src/data/cards.json` |
| 测试 | `tests/test_v011_fixes.py::JointActionTests`（test_11、test_12）、`BotDebugTests::test_24` |

### 1.4 加热与冷却条件冲突

| 项 | 内容 |
| --- | --- |
| 现象 | 双方同时使用相反条件卡时 `heated` 与 `cooled` 同时 active，最终温度由固定遍历顺序（player 后 bot）决定，机器人享有固定后手优势。 |
| 根本原因 | `BeakerState.set_condition()` 只设置条件、不清除对立条件；结算时按固定顺序逐个应用。 |
| 修改内容 | **采用的冲突规则：热条件互斥，冲突时相互抵消并回到常温 25 °C。** (a) 同回合同时请求加热与冷却 → 两者都取消；(b) 本回合请求与上一回合仍在生效的相反条件冲突 → 同样两者都取消。规则只看「本回合请求集合 + 当前仍生效的条件」，不看提交顺序，也不看玩家/机器人身份。条件持续回合数维持原规则（条件卡 2 轮、催化剂 1 轮）；条件过期后温度按仍生效的条件自动恢复（`_sync_temperature()` 修正了原先清除加热但冷却仍在生效时温度残留的缺陷）；冲突会在结算信息中提示。 |
| 文件 | `src/core/beaker.py`、`src/core/game.py` |
| 测试 | `tests/test_v011_fixes.py::ThermalConflictTests`（test_13 ~ test_16，含交换身份与交换提交顺序的一致性断言） |

### 1.5 结算失败时的完整状态回滚

| 项 | 内容 |
| --- | --- |
| 现象 | `_resolve()` 异常时只恢复双方库存与行动摘要，烧杯、任务进度、胜负、回合数、条件、暂存区、待决反应等全部残留，可能出现「物质已进烧杯但库存被恢复」的不一致。 |
| 根本原因 | 结算过程直接修改 `self.beaker` / `self.hold` / `self.players[...]`，异常处理只做了部分快照恢复。 |
| 修改内容 | 改为**原子提交**：整轮结算在私有副本（`clone_for_simulation()`）上完成，全部步骤成功后由 `_adopt()` 一次性提交烧杯、任务进度、胜负、回合数、历史、双方库存与各项玩家标记；失败时正式状态没有任何部分修改。`clone_for_simulation()` 同时改为只复制可变状态、共享不可变卡牌/反应/任务目录，机器人单次决策耗时从数秒降到 0.03–0.05 秒。 |
| 文件 | `src/core/game.py` |
| 测试 | `tests/test_v011_fixes.py::AtomicSettlementTests`（test_17 ~ test_19）。test_17 用故障注入（在**结算后期**的第 2 次守恒校验处抛出 `ConservationError`）逐项比对烧杯四类物质、液体体积、温度、环境条件、暂存区、待决反应、双方库存、任务进度、胜负、回合数、历史长度、摸牌标记、操作惩罚与行动摘要，确认完全一致。 |

### 1.6 回合结束显示

| 项 | 内容 |
| --- | --- |
| 现象 | 最后一轮结算后 `round_no` 变为 21，前端显示「第 21 / 20 回合」。 |
| 根本原因 | 内部回合计数直接对外暴露，没有做展示层钳制。 |
| 修改内容 | 新增 `Game.display_round = min(round_no, max_rounds)`，`state_dict()` 中 `round` 为展示回合、`round_no` 保留真实内部计数。内部回合推进与胜负判断逻辑未改动；结算历史中的回合编号仍为实际进行的回合（1–20）；对局结束后 `submit_round()` 继续抛出「对局已结束」，前端提交按钮禁用；新对局回合数重置为 1。 |
| 文件 | `src/core/game.py`、`src/web/static/app.js` |
| 测试 | `tests/test_v011_fixes.py::RoundDisplayTests`（test_20 ~ test_22） |

### 1.7 机器人候选动作调试日志

| 项 | 内容 |
| --- | --- |
| 现象 | 日志出现「合法候选 41/27」——合法候选数大于总候选数。 |
| 根本原因 | `choose_action()` 中 `candidates` 统计的是初始枚举数量，而 `scored` 统计的是扩展之后的合法数量，两者被放进同一个「合法/总数」比值里。 |
| 修改内容 | 统一统计口径为三个互不混淆的数字：**初始枚举候选数**（`enumerated_candidates`）、**扩展生成候选数**（`expanded_candidates`）、**通过校验候选数**（`legal_candidates`），另加 `total_candidates`（实际考虑的唯一候选数）。日志文本改为「初始枚举 N 个候选，扩展新增 M 个，共 T 个，通过校验 L 个」。日志同时标注模拟范围：「仅模拟机器人单方行动，对手视为不出牌，非实际结算结果」，并写入 `last_decision.simulation_scope`。 |
| 文件 | `src/core/bot.py` |
| 测试 | `tests/test_v011_fixes.py::BotDebugTests`（test_23 ~ test_25） |

---

## 2. 修改文件清单

| 文件 | 变更 |
| --- | --- |
| `src/core/engine.py` | 反应组自持判定、周期检测、`termination_reason` / `terminated_by` / `cycle_info` 字段与序列化 |
| `src/core/beaker.py` | 热条件常量、`thermal_conflict()`、`cancel_thermal_conditions()`、`_sync_temperature()` 温度跟随修正 |
| `src/core/operations.py` | `_with_process_temperature()`、蒸发/蒸馏/结晶自带过程与新提示文案 |
| `src/core/game.py` | `validate_action()` 重排、`_apply_condition_cards()`、原子结算 `_resolve()` / `_settle()` / `_adopt()`、`clone_for_simulation()` 轻量化、`display_round` |
| `src/core/bot.py` | 候选计数口径、模拟范围标注、自带过程操作不再搭配热条件卡 |
| `src/data/cards.json` | 蒸发/蒸馏/结晶三张操作卡的描述（库存、浓度、摩尔质量、反应配平数据未改动） |
| `src/web/static/app.js` | 回合号钳制展示、循环终止提示、机器人决策展示 |
| `src/web/static/index.html` | 新增 `opponent-debug` 节点 |
| `src/web/static/style.css` | `.eq-warn`、`.opponent-debug` 样式 |
| `tests/test_v011_fixes.py` | **新增** 25 项 V0.1.1 回归测试 |
| `tests/ui_smoke_test.js` | **新增** 前端渲染冒烟测试（Node） |
| `tests/test_beaker_project.py` | test_18 按新规则更新（蒸发/结晶不再需要条件卡，并断言不残留条件标记与温度变化） |
| `README.md` / `HANDOFF.md` / `玩家规则.md` | 版本说明、规则更新、测试统计 |

未修改：`src/data/reactions.json`（反应配平未动）、`src/data/tasks.json`、卡牌库存/浓度/摩尔质量数据、
`src/core/{species,substance,units,validator,reaction,cards,inventory,tasks,ph,rng,format}.py`、核心规则文档。

---

## 3. 项目结构（v0.1.1 实际文件）

```text
v0.1.1/
├── run.py
├── README.md                       # 项目说明
├── 玩家规则.md                      # 玩家规则与界面说明
├── HANDOFF.md                      # 本文档
├── src/
│   ├── core/
│   │   ├── species.py              # 化学式解析、规范键、元素组成、摩尔质量
│   │   ├── units.py                # 单位换算、EPS、1 L 上限、WATER_MOL_PER_L
│   │   ├── substance.py            # Substance 溶解/电离产物与化学计量校验
│   │   ├── beaker.py               # BeakerState、Amount、ConditionStatus、StorageItem、PhResult、apply_overflow、温度条件
│   │   ├── validator.py            # MassBalanceValidator、MaterialLedger、StoichEntry
│   │   ├── reaction.py             # Reaction、ReactionCondition、load_reactions
│   │   ├── engine.py               # ReactionEngine：竞争反应联合分配 + 循环检测
│   │   ├── ph.py                   # EquilibriumSolver（有限精确 pH 接口）
│   │   ├── operations.py           # 6 种操作卡（含自带加热/冷却过程）+ 重新投入
│   │   ├── tasks.py                # Task、TaskTarget、HoldProgress、load_tasks
│   │   ├── cards.py                # Card、遗留 CardInstance（未使用）、load_cards
│   │   ├── inventory.py            # PlayerInventory 唯一库存源、合并键、刻度校验
│   │   ├── format.py               # 显示专用格式化（质量/体积 2 位、物质的量/浓度 4 位）
│   │   ├── rng.py                  # SeededRNG
│   │   ├── bot.py                  # Bot（easy/normal/hard 本地启发式 + 决策日志）
│   │   └── game.py                 # Game、Player、Action、RoundResult、原子结算
│   ├── data/
│   │   ├── cards.json              # 44 张卡牌（统一初始库存与固体刻度）
│   │   ├── reactions.json          # 24 条核验反应（R01–R23、R99）
│   │   └── tasks.json              # 5 张内测任务（T01–T05）
│   └── web/
│       ├── server.py               # HTTP API、静态文件、bot 决策调试日志输出
│       └── static/
│           ├── index.html          # 三段式布局 + 常驻烧杯物质三区
│           ├── style.css           # 样式（含常驻三区独立滚动、循环提示）
│           └── app.js              # 状态驱动渲染与交互
└── tests/
    ├── test_beaker_project.py      # 20 项化学与规则测试
    ├── test_inventory_and_draw.py  # 17 项库存、摸牌与初始状态测试
    ├── test_v01_fixes.py           # 17 项 V0.1 修复回归测试
    ├── test_v011_fixes.py          # 25 项 V0.1.1 修复回归测试
    └── ui_smoke_test.js            # 前端渲染冒烟测试（Node）
```

### 核心文件职责

| 文件 | 关键入口 |
| --- | --- |
| `engine.py` | `ReactionEngine.resolve()`：候选筛选 → 共享反应物需求比例联合分配 → 统一消耗/生成 → 步进守恒 → 多波次 → **循环检测与终止** → 气体逸出 → 溢出 → 引擎级守恒 |
| `beaker.py` | `BeakerState`、`thermal_conflict()`、`cancel_thermal_conditions()`、`_sync_temperature()`、`element_inventory`、`to_dict`、`apply_overflow` |
| `game.py` | `Game.__init__`（动态排除目标产物卡）、`excluded_draw_card_ids()`、`draw()`、`validate_action()`、`_apply_condition_cards()`、`_resolve()`/`_settle()`/`_adopt()`、`display_round`、`state_dict()` |
| `bot.py` | `Bot.choose_draw()`、`choose_action()`、`_enumerate_actions()`、`_expand()`、`_evaluate()`、`_relevant_reactant_bonus()`、`last_decision` |
| `operations.py` | `apply_substance_card()`、`execute_operation()`（filter/dilute/evaporate/distill/decant/crystallize/reintroduce）、`_with_process_temperature()` |
| `server.py` | `_game`/`_bot` + `_server_lock`、`state_payload()`（含 `bot_debug`）、`logging` 输出 `beaker.bot` DEBUG |
| `app.js` | `render()`/`renderBeakerContents()`/`renderDrawer()`/`previewAmount()`/`api()` |

---

## 4. 已实现功能（【已实现】【已测试】除非另有标注）

### 4.1 化学与核心引擎
- 【已实现】【已测试】化学式解析、元素组成、摩尔质量；单位换算；`BeakerState` 独立状态（NaCl 电离为 `Na^+`/`Cl^-`）。
- 【已实现】【已测试】24 条净离子反应（R01–R23、R99），加载逐条元素/电荷守恒校验；含 **R22** `Zn(s) + Cu^2+ → Zn^2+ + Cu(s)`、**R23** `Cu^2+ + CO3^2- → CuCO3(s)`。
- 【已实现】【已测试】竞争反应按共享反应物「总需求/可用量」比例联合分配，与数据库排列顺序无关；先统一消耗再统一生成；步进守恒 + 全局元素/电荷守恒 + 非负校验。
- 【已实现】【已测试】**自持反应循环检测与安全终止**（见 1.1），正常多波级联仍可进行且不被误判。
- 【已实现】【已测试】开放容器 1 L 上限与比例溢出、气体逸出记录、催化剂仅 `delayed→fast`、风险标签与 forbidden 拦截、6 种操作卡与过滤暂存/重新投入、独立 pH 接口。

### 4.2 抽牌与库存
- 【已实现】【已测试】按当前任务动态构建本局抽牌池（`Game.excluded_draw_card_ids`）：只排除 yields 覆盖任务全部正向目标 `(species, phase)` 的物质卡，反应原料卡一律保留；不改 `self.cards`，不影响其他任务。
- 【已实现】【已测试】统一初始库存：所有溶液卡 `concentration=1.0 mol/L`、`draw_amount=default_amount=100 mL`（0.1 mol 溶质）；所有固体卡 `minimum_increment=0.01 g`、`draw_amount=default_amount=round(M, 2) g`；气体/条件/操作卡不变。
- 【已实现】【已测试】`PlayerInventory` 唯一库存源；重复摸牌自动合并；双方每回合最多主动摸 1 张，机器人同规则；投入量刻度/库存校验。
- 【已实现】【已测试】**原子结算**：结算成功才扣库存；失败时烧杯、库存、任务、胜负、回合、历史、条件、暂存区全部保持原样。

### 4.3 机器人
- 【已实现】【已测试】本地规则启发式，无网络/API，固定种子可复现。
- 【已实现】【已测试】进攻方优先完成任务；防守方优先阻止任务/破坏已生成目标产物；无收益地空放条件/操作卡扣分；硬难度 2 层对手最佳应对采样。
- 【已实现】【已测试】调试日志输出至服务控制台与 API `bot_debug`；候选计数口径统一（初始枚举 / 扩展生成 / 通过校验），并标注模拟范围。

### 4.4 界面与精度
- 【已实现】【已测试（核心 + Node 渲染冒烟）】【真实浏览器验收未完成，见 6.3】主界面常驻三区（`#beaker-contents`，默认展开）：溶液中的离子与分子（物种、n(mol)、c(mol/L)）、沉淀（物种、n(mol)）、未反应固体（物种、n(mol)）；独立滚动；直接读取 `state.beaker`。
- 【已实现】【已测试】显示与内部计算精度分离：`src/core/format.py` 与 `app.js` `fmtFixed/fmt/fmtMass/fmtVolume`；核心内部浮点不舍入。
- 【已实现】对手摸牌匿名化；SVG 烧杯；4 个详情抽屉；投入量校验/预计剩余；toast 提示；机器人决策展示（`#opponent-debug`）。

---

## 5. 已确定的游戏规则

1. **回合流程**：校验双方行动 → 公开双方行动 → 物质投入 → 条件/催化剂 → 操作（奇数轮玩家先、偶数轮机器人先）→ 反应结算 → 高风险惩罚标记 → 任务维持判定 → 全局守恒校验 → 成功后扣库存 → 条件计时、惩罚生效轮转、摸牌标记重置、回合递增。**整个流程在私有副本上执行，成功后才整体提交。**
2. **出牌名额**：物质卡 ≤1、操作名额 ≤1（操作卡或重新投入二选一）、条件/催化剂不限且不占名额；条件持续 2 次结算、催化剂仅当轮。
3. **主动摸牌**：双方每回合最多成功摸 1 张，不占出牌名额；机器人同规则且受同一 `draw()` 限制；对手库存内容隐藏。
4. **抽牌池排除**：按当前任务动态排除目标产物卡，保留全部反应原料卡，不永久修改卡牌库。
5. **库存合并键**：`("substance", formula, phase, concentration, dissolution_behavior, ionization_behavior, amount_unit, minimum_increment)`；非物质的合并键 `("non_substance", card_type, operation or condition_name or id)`。
6. **投入量**：正数有限数字、符合最小刻度、不超库存；固体 0.01 g、溶液 1 mL、气体 0.005 mol、非物质 1 张；仅统一结算成功后扣除。
7. **容器与溢出**：开放容器 1 L；按浓度比例溢出 `n_lost = c × V_overflow`；固体不计体积；未反应气体当轮逸出。
8. **任务维持**：首次全条件满足 `achieved`（进度 0），之后每次维持 +1；达到 `hold_rounds` 进攻方胜；失效清零；20 回合上限，防守方阻止获胜。展示回合数钳制为 `min(round_no, 20)`。
9. **风险标签**：`forbidden` 阻止；`high_risk` 触发下一轮禁用操作卡；无污染值。
10. **初始烧杯**：100 mL 纯水（25 °C、pH 7.00），不是玩家卡牌；溶液卡的 100 mL 是卡牌单次摸牌量，二者不同。
11. **操作卡自带过程（V0.1.1）**：蒸发 / 蒸馏 / 结晶自带加热或冷却过程，不再要求条件卡，不永久改变温度，不留条件标记。
12. **热条件互斥（V0.1.1）**：加热与冷却冲突时相互抵消并回到常温 25 °C，与提交顺序和身份无关。

---

## 6. 测试与验收结果

### 6.1 自动化测试

```bash
python -m unittest discover -s tests -v     # 79 passed, 0 failed
python -m compileall -q src run.py tests    # 无输出（通过）
node --check src/web/static/app.js          # 无输出（通过）
```

| 套件 | 用例数 | 结果 |
| --- | --- | --- |
| `test_beaker_project.py`（V0.1 原有用例） | 20 | 全部通过（test_18 按新规则更新期望） |
| `test_inventory_and_draw.py`（V0.1 原有用例） | 17 | 全部通过 |
| `test_v01_fixes.py`（V0.1 回归用例） | 17 | 全部通过 |
| `test_v011_fixes.py`（V0.1.1 新增） | 25 | 全部通过 |
| **合计** | **79** | **79 通过 / 0 失败** |

原有用例全部保留，仅 `test_18_other_operation_rules` 的两处断言按已确认的规则变更更新，未放宽任何断言。

### 6.2 API 对局测试

`python -m src.web.server <port>` 启动后用 HTTP 接口实测：

- 5 个任务 × 玩家进攻 / 机器人进攻 × 多个种子，均能正常开局、结算、结束；
- **正常胜利**：T01 白色屏障，玩家进攻方在第 4 轮完成目标并维持 1 回合获胜；
- **防守成功**：机器人防守时打断玩家目标并获胜；
- **回合上限结束**：`winner = 防守方`，`win_reason = 达到最大回合数 20…`，界面回合数为 `20 / 20`；
- **操作卡执行失败**：对空烧杯使用过滤卡返回 HTTP 400 与「操作对象不存在：烧杯内没有可过滤的固体颗粒」；
- **反应循环触发**：T02 局内出现 `terminated_by = "cycle"`，回合数始终不超过 `max_rounds`；
- **结束后提交**：返回 HTTP 400「对局已结束，请开始新对局」；
- **结算异常回滚**：由 `AtomicSettlementTests` 的故障注入覆盖（核心层）。

### 6.3 浏览器验收

**未完成真实浏览器鼠标操作与视觉验收。** 本次运行环境的内置浏览器工具返回
「The Agents window that started this turn has been closed」，无法打开页面、点击或截图，
因此浏览器交互项（真实点击抽牌/出牌、视觉布局确认、控制台报错检查）**没有实际执行，未虚报通过**。

已完成的替代验收（自动化、真实数据）：

- `node tests/ui_smoke_test.js http://127.0.0.1:8792` → 18 项检查全部通过。该脚本在最小 DOM 桩中
  执行真实 `app.js`，使用真实服务端状态断言：静态资源可访问且内容正确、回合显示为钳制后的
  「第 N / 20 回合」、烧杯三区（溶液 n/c、沉淀 n、未反应固体 n）渲染、循环终止提示在结算区与
  反应抽屉中显示、结束态显示「第 20 / 20 回合（已结束）」且提交按钮禁用。
- `node --check src/web/static/app.js` 通过，无语法错误。

**需在具备浏览器的环境中补做**：真实鼠标点击抽牌 / 选牌 / 提交、视觉布局与配色确认、
浏览器控制台无 JS 报错（`BrowserConsole` 检查）。

---

## 7. 当前已知问题

**已修复（V0.1 轮）**：高风险惩罚同轮清零、固体卡刻度不对齐、对手摸牌信息泄露、机器人 `opponent_id` 反转与不出牌、`app.js` `if (err)` 歧义、`_describe_action` 异常未回滚、R22/R23 缺失、主界面烧杯物质不可见、显示精度不统一。

**已修复（V0.1.1 轮）**：反应引擎循环反应、联合出牌校验顺序、蒸发/蒸馏/结晶前置条件、加热冷却冲突、结算失败回滚不完整、回合结束显示、机器人候选统计口径。

**仍存在（低优先级）**：
1. `GET /api/new` 是 `/api/state` 的别名（语义易误解；只有 POST `/api/new` 建新局）。
2. `src/core/cards.py` 仍保留遗留未使用的 `CardInstance`。
3. 真实浏览器验收未完成（见 6.3）；已有 Node 渲染冒烟测试作为替代。
4. 循环检测只识别「周期重复 + 自持闭合」；更复杂的非周期振荡会以 `wave_limit` 终止（同样有明确提示）。
5. 默认端口 8765 可能残留旧 `python run.py` 进程；改动后界面未更新时先停旧进程再重启。

---

## 8. 仅计划、尚未实现

抽卡翻牌视觉动画（不得影响库存计算时机）；守恒检查与计算过程详情抽屉；对手暂存区物种摘要展示；
真实浏览器自动化回归（Playwright 等）；完整数值平衡求解（Ka/Kb/Kw/Ksp/水解）、气体溶解平衡、
密闭容器、精馏、PvP 与持久化、污染值、有机化学模式。

---

## 9. 运行命令

```bash
cd v0.1/v0.1.1

python -m unittest discover -s tests -v          # 79 项
python -m compileall -q src run.py tests         # 语法检查
node --check src/web/static/app.js               # JS 语法检查
python run.py [port]                             # 默认 http://127.0.0.1:8765
python -m src.web.server [port]
node tests/ui_smoke_test.js http://127.0.0.1:8765   # 需先启动服务
```

HTTP API（单局全局状态，线程锁保护）：
- `GET /api/state`、`GET /api/catalog`（`GET /api/new` 仅为别名）
- `POST /api/new`：`{"task_id":"T01","difficulty":"normal","human_role":"attacker","seed":2026}`
- `POST /api/draw`：`{}`
- `POST /api/submit`：`{"substance_card_id":...,"substance_amount":...,"substance_unit":...,"operation_card_id":...,"operation_type":...,"operation_params":{},"condition_card_ids":[...]}`
- 所有状态响应均含 `bot_debug`（机器人最近一次决策原因）与 `draw_pool_excluded`。

---

## 10. V0.1.2 克隆说明

- 位置：`v0.1/v0.1.2/`，由 `v0.1/v0.1.1/` 完整克隆而来（含 `run.py`、`README.md`、`HANDOFF.md`、
  `玩家规则.md`、`src/`、`tests/`，以及 `src/data/*.json`、`src/web/static/*`）。
- 用途：作为下一阶段开发的初始副本。克隆后**未**在 v0.1.2 中实现任何新功能或修改规则，
  其内容与已验收通过的 v0.1.1 完全一致。
- 两个版本的路径相互独立，均以自身文件位置解析资源与数据目录，不会互相读取。

---

## 11. 交接自检清单

- [x] 已核对所有文件路径、类名、函数名与接口路径。
- [x] 已区分【已实现】【已测试】【仅计划】。
- [x] 已记录最新测试结果 79/79 与运行命令。
- [x] 已记录 7 项修复的根本原因、修改文件与对应测试。
- [x] 已如实记录浏览器验收未完成及替代验收方式。
- [x] 新会话可直接从第 1、2、3、5、6、9 节接手，无需历史聊天记录。
