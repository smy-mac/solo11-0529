# 市政堆肥隧道通风、翻堆与腐熟去向实绩账

适用于一座虚构单场的离线交班。使用 Python 3.11+ 标准库、SQLite 和仓内合成判据。

```bash
ledger_dir=$(mktemp -d)
python3 -B -m compost_ledger --help
python3 -B -m compost_ledger --db "$ledger_dir/shift.sqlite" init
python3 -B -m compost_ledger --db "$ledger_dir/shift.sqlite" demo
python3 -B -m compost_ledger --db "$ledger_dir/shift.sqlite" audit
python3 -B -m unittest
```

`fixture blend`、`fixture tunnel`、`fixture product` 可分别在新库独立办理。`fixture linked` 走补料、翻堆、通风和出场，`fixture return` 走筛上返料回配，`fixture bag` 走分袋筛分、合称见证、来源限额提货与复测挡下的完整数值回归。`demo` 办理全部夹具并展示各步回执和审计。夹具使用固定身份，重复运行会复用原回执。`init` 只建立表；登记进料或独立期初份额才会入量。期初凭证 `source` 全场唯一。

## 输入和回执

写命令使用 `--file PATH`，文件为一个 UTF-8 JSON 对象。共有字段 `request_key`、`at`（默认 0）、可选 `version`。物理实绩和撤检使用全场唯一 `action_id`。对象或证据编号用 `id`；`portion` 引用份额。时间用合成交班纪元起的整数秒，范围 0 至 10¹²。质量用 g、气量与体积用 L、能量用 kJ、温度用 m°C。温度观测范围 −100000 至 200000 m°C。其他量值输入为 JSON 整数或无指数十进制字符串，绝对值最多 10¹²，小数最多九位。量值输出为约分的 `numerator` 和 `denominator`。质量向量用 `{"b":520,"i":80,"w":500}` 表示可降解干质、惰性干质和水。`witness` 为非空见证标识。

回执字段包括 `request_key`、`action_id`、`decision`、`reasons`、`version`、`seq`、`changes`。`accepted` 表示受理，`restricted` 表示带限制、待证或争议的受理，`reference` 引用已提交的同一实作，三者退出码均为 0。`rejected` 退出码为 2，`retry` 为 3。原样重试复用原回执；请求键或实作编号异文冲突。存储错误可用原键重试。

## 配料和配置

| 命令 | 字段 |
| --- | --- |
| `blend register` | `id, source, position, witness, mass, moisture, degradable, c, n`。独立混合料用 `amounts` 代替 `mass, moisture, degradable`。|
| 任一组 `register` | `id, rules, effective` 登记不可变的配置版本。`effective` 默认 `at`。|
| `blend plan` | `id, sources, volume`。`sources` 为 `[{"id":"料号","mass":100}]`。|
| `blend charge` | `id, sources, position, witness`，可选 `volume, plan_id`。`id` 可引用当前位置已有混合堆。|
| `blend survey` | `id, portion, volume, witness`，可选 `generation`。|

规则键 `water, cn, volume, porosity, temperature` 为闭区间。其余键为 `dry_density, water_density`（g/L），`oxygen_rate`（L/g），`oxygen_min`（L），`heat_rate, latent`（kJ/g），`capacity`（kJ/°C），`respiration, spacing, temperature_band, foreign_a, foreign_b`。未提供的键沿用合成默认值。水率、C/N、实测体积和孔隙分开判定。实际入堆会保存来源与称量，受限实料仍可查。增加负荷前应有适用配置、适用世代的结构证据。

## 通风和补证

| 命令 | 字段 |
| --- | --- |
| `tunnel register` | `id, position, temperature`，可选 `interlock`。`load` 可带 `id, source, amounts, c, n, witness` 和可选的 `volume` 作为独立台架期初。|
| `tunnel authorize` | `id, tunnel, portion, start, end, witness`。停机或限制后使用 `recovery: true`。|
| `tunnel settle` | `segment, status, air, energy, heat_loss, degraded, witness, oxygen, water`。`at` 为实结束，`status` 为 `complete` 或 `interrupted`。|
| `tunnel observe` | `id, tunnel, portion, generation, observed, temperature, witness`。迟到氧证据用 `id, segment, observed, oxygen, witness`。|
| `tunnel reconcile-water` | `segment, witness, water`。提交补齐或更正的水腿，可引用本段已有水腿记录。|

`oxygen` 使用 `id, segment, fraction, out, observed, witness`，迟到记录在外层提供编号、段和见证。缺失证据保留未知。闭段氧见证缺失或空白时，回执标记 `OXYGEN_WITNESS_MISSING`，保留风机实量、降解声称和有效水腿，释放占用。实际降解量和温升为未知。`water` 中 `added, returned, evaporated` 各有 `mass, witness`（零也须见证）；有量的回流及蒸发须带 `reservoir`。水腿合并核对后一次入账。争议段仍保存实际电耗和气量。新测温可支持恢复，旧争议热结余继续留档。持续段使用半开区间，须在配置切换处拆段。

## 翻堆、筛分、检测和出场

| 命令 | 字段 |
| --- | --- |
| `product register` | `id, kind, source, position, amounts, c, n, witness`，`kind` 为 `pile` 或 `product`。|
| `product turn` | `id, portion, position, amounts, witness`，可用 `source_amounts` 按来源给向量，或 `plan: true` 登记计划。|
| `product screen` | `id`（工次）、`portion, outputs`，可选 `input`。`outputs` 的 `product, return, loss` 均给质量向量与 `witness`，可指定 `id, position`。有损失填 `loss_reason`。更正填 `corrects`（上次争议实作编号），使用原工次。分袋记法改用显式 `bagging`（见下节）。|
| `product observe` | `id, portion, generation, observed, temperature, ambient, witness`。|
| `product test` | `id, portion, generation, observed, respiration, foreign, witness`。可附 `observations` 数组，同时登记测温。化验见证独立于实作见证。|
| `product dispatch` | `portion, use, recipient, amounts, witness`，按现存组成同比。`use` 为 `A, B, rework`；返工还需新份额 `id, position`。分袋成品必须带 `order` 提货单办理 A/B 类来源限额出场（见下节）。|
| `product withdraw-test` | `evidence`（检测编号）、`witness`。|

翻堆后的旧堆余料和新堆分别复测。筛分争议锁定原份额，闭合修正才生成各去向。成品检测依据两条适用的温度观察、呼吸活性及异物率。出场改变余料世代；后续放行使用当前世代证据。撤检冻结相关现存量并保留既交付去向。返料和返工份额可按现存质量参加重新配料。

## 分袋记法与来源限额提货

`product screen` 带 `bagging` 对象（或顶层 `bags` 列表）即显式进入分袋记法，旧 `outputs` 记法与全部旧工次不变。首轮只支持整堆筛成 **2–6 袋成品、无返料、无损失**：每袋给 `id`（袋编号，同时是生成的成品份额号）、`witness`（该袋三分量称重见证）、`amounts`（`b/i/w` 三分量）与可选 `position`。

`bagging.source` 是提货单要限额的原始料号，必须是入筛份额 `parts` 中已有的来源键（如合堆后的 `U-SCALE`）。`bagging.witnesses` 为若干条几袋合称见证，每条 `{id?, witness, bags:[袋编号...], grams}`，确认这些具名袋中该料号的可降解干质合计克数；多条见证允许覆盖同一袋。台账用 Fraction 精确枚举可行分配：未知量 `x_j`（第 j 袋中该来源的可降解干质）满足 `0 ≤ x_j ≤ 该袋实测 b`、`Σ x_j = 实际入筛的该来源 b`，以及每条见证的合计等式。先校验各袋三分量之和与入筛向量闭合（不闭合仍给 `SCREEN_B/I/W_IMBALANCE`、锁堆入争议、可 `corrects` 更正）；闭合后见证系统无解时给 `BAG_WITNESS_CONFLICT`，同样入 `disputes` 并锁定原堆，但不扣料、不生成袋。入账的 `screening_lots` 行保存全部称量、见证等式与每袋 `x_j` 的可行区间（`allocation.ranges`）；袋份额 `parts` 里的来源分量只是按袋重同比摊出的账面值（`contributions`），**不是实测分配**，后续出场一律按约束关系核定。

`product dispatch` 办理来源限额提货时带提货单 `order`：首车请求给 `order: {id, source, limit, policy?}`（也接受 `order_id` 加顶层 `source/limit` 等别名），`limit` 为该来源可降解干质克数上限；首车受理后买方 `recipient`、受限来源、上限、对应筛分工次与签法即固定在 `source_orders` 表，后续车单只引用 `order.id`。重复提交带不同买方/来源/上限/签法分别报 `ORDER_RECIPIENT_CONFLICT`、`ORDER_TERMS_CONFLICT`。分袋袋份额不带单出场报 `BAG_DISPATCH_REQUIRES_ORDER`；带单仍须通过原有的当前世代检测、用途（A/B）与配置版本检查。每笔按袋领取，按该车占**原袋**称量的比例 `Δ = 本次质量 / 原袋质量` 把该袋未知 `x_j` 计入累计来源量；同一袋分几车领取的几笔共享同一个未知原袋组成。回执 `changes.quota` 含本车 `truck` 与整张单（已交车+本车）`cumulative` 的精确 `min/max`、占用与剩余，`dispatch.witness_keys` 与 `quota_basis` 列出所用合称见证和放行依据。

两种签法任选其一（请求无须带模式；首单 `policy` 缺省为 `joint`，也可显式选 `independent`）：

* `joint`（默认，整单每次重新核定）：对全部已交车与本车的联合线性量求真实最大可能 U，`cumulative.max ≤ limit` 才放行。题例中 A、B 各提半袋（各 25 g/袋 50 g）时，`A+B=20 g` 见证把两车合计钉死为恰好 10 g，12 g 上限下第二车当场放行；A 半袋单独的可证上界为 10 g。
* `independent`（每张车单可脱离其他记录单独验核）：每车按自身独立可证上界 `truck.max` 占用额度，`已占用 + truck.max ≤ limit` 才签。A 半袋签走 10 g 后，B 半袋独立上界也是 10 g，仅剩 2 g 额度，第二车暂缓并报 `SOURCE_QUOTA_INDEPENDENT`，说明缺的是可独立核验的额度；改为 B 提 5 g（独立上界 2 g）则恰好受理。

无论哪种签法，暂缓或挡下都不写领取记录、不扣额度、不记争议违约，原因码只表示证据不足以证明合规（联合重核为 `SOURCE_LIMIT_NOT_PROVEN`，独立签法为 `SOURCE_QUOTA_INDEPENDENT`），**不得解读为来源超限已被证实**。任意交付组合的真实来源上界都可由 `source_orders`/`screening_lots` 行与 `compost_ledger.bagging.evaluate_delivery` 复算（题例中 A 首车半袋 + B 5 g + A 余袋半袋三车的累计区间为 `[2, 20]` g，故 A 余袋 25 g 的申请被挡）。重新检测余料只推进袋份额世代与检测证据，不重置提货单或原袋来源依据。题给回归链由 `fixture bag` 与 `tests/test_bag_orders.py` 固定：重送原车单（同请求键）复用原回执，同实作编号换新请求键只返回 `reference`；`audit` 重放可复原当时的称量、领取与裁决。

## 查账

组内 `show ID` 展示当前对象和依据，可选 `--table` 查询专用记录（如 `aeration_intervals`、`screening_lots`、`source_orders` 或 `withdrawals`）。省略 `ID` 列出该表。`audit --as-of SEQ` 和 `show --as-of SEQ` 重建指定提交时已知状态。当前审计独立重放原请求与实绩，核对物化状态、氧与热湿证据、份额、出场依赖、来源限额单与三分量总账，列出差异、争议和未知。
