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

`fixture blend`、`fixture tunnel`、`fixture product` 可分别在新库独立办理。`fixture linked` 走补料、翻堆、通风和出场，`fixture return` 走筛上返料回配，`fixture basket` 复做四筐交班（搬 B 开风、再搬 A、C+D 留场），`fixture measure`、`fixture measure-pass`、`fixture measure-split` 复做复测派单与两种实测回报。`demo` 办理全部夹具并展示各步回执和审计。夹具使用固定身份，重复运行会复用原回执。`init` 只建立表；登记进料或独立期初份额才会入量。期初凭证 `source` 全场唯一。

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
| `product register` | `id, kind, source, position, amounts, c, n, witness`，`kind` 为 `pile` 或 `product`。带 `baskets` 时另给 `basket_group` 与至多六只筐，每只筐给 `id, mass, volume:[下界,上界], witness`，筐组合计质量须与该单一来源堆料逐分量相符。|
| `product turn` | `id, portion, position, amounts, witness`，可用 `source_amounts` 按来源给向量，或 `plan: true` 登记计划。整筐移堆改给 `baskets:[筐号...]`，`amounts` 为所列整筐称量合计，须逐分量恰好相等。|
| `product measure-plan` | `id, sides, threshold, policy, witness`。`sides` 为两个 `{portion, baskets}`，`policy` 为 `at_least_one`（派单筐侧测）或 `both`（派联检治具）。|
| `product measure` | `id, measurement, witness`，实测回报。`measurement.kind` 须与派单一致（`side` 或 `joint`），回报后按同一套筐证据重新裁决候选堆位。|
| `product screen` | `id`（工次）、`portion, outputs`，可选 `input`。`outputs` 的 `product, return, loss` 均给质量向量与 `witness`，可指定 `id, position`。有损失填 `loss_reason`。更正填 `corrects`（上次争议实作编号），使用原工次。|
| `product observe` | `id, portion, generation, observed, temperature, ambient, witness`。|
| `product test` | `id, portion, generation, observed, respiration, foreign, witness`。可附 `observations` 数组，同时登记测温。化验见证独立于实作见证。|
| `product dispatch` | `portion, use, recipient, amounts, witness`，按现存组成同比。`use` 为 `A, B, rework`；返工还需新份额 `id, position`。|
| `product withdraw-test` | `evidence`（检测编号）、`witness`。|

翻堆后的旧堆余料和新堆分别复测。筛分争议锁定原份额，闭合修正才生成各去向。成品检测依据两条适用的温度观察、呼吸活性及异物率。出场改变余料世代；后续放行使用当前世代证据。撤检冻结相关现存量并保留既交付去向。返料和返工份额可按现存质量参加重新配料。

### 硬框筐与体积证据

硬框筐在搬运中不松料、不压实，筐体体积在整筐移堆间保持不变。登记时每只筐只有松散的总体积上下界，精确体积由 `blend survey` 的合计读数恢复：一次可登记多笔读数，允许覆盖交叠筐组；读数是筐体积的固定等式，登记前用仓内精确线性规划（`compost_ledger/baskets.py` 的两阶段单纯形，全部 `Fraction` 运算）校验整组系统仍可行，无解则整笔退回，此前证据与已签实绩不动。

- 整筐移堆只移动 `baskets` 显式列出的筐；计划态只登记拟移筐，实作才交接筐号并核对 `amounts` 恰好等于所列整筐称量合计。少一克、重搬已离场的筐都被拒绝，两堆物料与筐归属不变。读数随筐在两个堆位间继续有效，评估某一堆位时取通过读数相连的整个筐组件作变量，只对本堆筐子集求体积包络。
- 普通翻堆和其他改变堆料组成的实作（筛分、出场等）会清空 `basket_group`，旧读数不能再作为任一新堆的结构凭据。
- `tunnel authorize` 对带筐堆不再要求单点实测体积，而是在所有与读数相容的体积下核对当班的体积与孔隙门槛：体积包络的最小值须越过门槛下界、最大值不越上界。证据冲突（系统无解）与“体积确实可能不达标”（包络内存在不过门槛的体积）以不同原因区分；回执与授权行都记录支撑读数、现存筐、单筐界和包络。单筐界仅供交班人查看，不能单凭它判定一组筐的体积。
- 复测派单：`at_least_one` 原则下派单筐侧测，达标即开本侧、不足则借合计读数证明另一侧；`both` 原则下派联检，阳性可同时放行两侧。联检阴性是“至少一侧不足”的析取，绝不记成两侧都不足，也不凭派单建议本身开风——实测回报后对每个候选堆位重跑同一套资格裁决。

## 查账

组内 `show ID` 展示当前对象和依据，可选 `--table` 查询专用记录（如 `aeration_intervals`、`screening_lots` 或 `withdrawals`）。省略 `ID` 列出该表。`audit --as-of SEQ` 和 `show --as-of SEQ` 重建指定提交时已知状态。当前审计独立重放原请求与实绩，核对物化状态、氧与热湿证据、份额、出场依赖及三分量总账，列出差异、争议和未知。
