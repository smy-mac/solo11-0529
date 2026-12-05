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

`fixture blend`、`fixture tunnel`、`fixture product` 可分别在新库独立办理。`fixture linked` 走补料、翻堆、通风和出场，`fixture return` 走筛上返料回配。`demo` 办理全部夹具并展示各步回执和审计。夹具使用固定身份，重复运行会复用原回执。`init` 只建立表；登记进料或独立期初份额才会入量。期初凭证 `source` 全场唯一。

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
| `product screen` | `id`（工次）、`portion, outputs`，可选 `input`。挂复筛安排时附 `plan, grade`。`outputs` 的 `product, return, loss` 均给质量向量与 `witness`，可指定 `id, position`；分量缺项按零计。有损失填 `loss_reason`。更正填 `corrects`（上次争议实作编号），使用原工次。|
| `product rescreen-plan` | `id, portion, floor, grades`，可选 `second_grades`（默认同 `grades`），`scenarios` 最多六套。安排本身不占量；无安排能保住 `floor` 时回执 `RESCREEN_FLOOR_UNATTAINABLE`，返回可保住的最大净得量且不签安排、不扣料。|
| `product rescreen` | `id, plan, lot, grade, outputs`，争议更正附 `corrects`。只处理第一遍实际留下、尚未动用的整份筛上料。|
| `product rescreen-status` | `id`（安排编号）。返回首选筛档、保底/最高净得量，以及已取得 A、待检和仅 B 的实称分量。|
| `product observe` | `id, portion, generation, observed, temperature, ambient, witness`。|
| `product test` | `id, portion, generation, observed, respiration, foreign, witness`。可附 `observations` 数组，同时登记测温。化验见证独立于实作见证。|
| `product dispatch` | `portion, use, recipient, amounts, witness`，按现存组成同比。`use` 为 `A, B, rework`；返工还需新份额 `id, position`。|
| `product withdraw-test` | `evidence`（检测编号）、`witness`。|

翻堆后的旧堆余料和新堆分别复测。筛分争议锁定原份额，闭合修正才生成各去向。成品检测依据两条适用的温度观察、呼吸活性及异物率。出场改变余料世代；后续放行使用当前世代证据。撤检冻结相关现存量并保留既交付去向。返料和返工份额可按现存质量参加重新配料。

## 复筛安排

一份安排只处理一堆现存料、最多两遍，第二遍仅处理第一遍留下的筛上料。`scenarios` 为具名试筛情形，每套按可用筛档给出逐遍的三分量称量与化验条件（用途、呼吸、异物），逐分量守恒：第一遍对全堆守恒，第二遍对该档第一遍的筛上料守恒。情形名仅留在安排内，操作员现场只能凭第一遍实际可见的 Time、成品称量和有效用途裁决分支；两套情形在第一遍可见结果相同时，安排强制共用同一个后续动作，无法据情形名分开选档。

安排按最大最小（maximin）策略给出每个首选筛档下可执行的决策规则、该规则能保住的最低 A 类净得量和可能达到的最高净得量，并标出默认首选与所有可签筛档。默认取舍为先最大化保底净得量，再比总产出和上限；因此当另一开局同样能保底下限时，班组仍可从回执查出它为何可签。净得量只计本工次新出、经有效化验取得 A 用途的两遍成品实称；筛上料、待检成品和仅获 B 的成品均不计入，状态查询分别列示 `secured_a`、`pending`、`b_only`。

第一遍照 `product screen` 现行规则过账并附 `plan, grade`；称量不合走现有争议更正，争议未结清没有可供复筛的料。`product test` 对实际第一遍成品作出的有效用途裁决（含仅 B）才会缩小情形范围，别堆报告、过期世代、撤检或无有效用途的检测均不能解锁第二遍。第二遍经 `product rescreen` 领取整份现存筛上料，同一份返料不能重复领取、不能用别工次同重料替换或配料后再筛。实际称量与试筛预测不符时保留已发生实绩，按实际化验结算，并以 `RESCREEN_COMMITMENT_UNVERIFIABLE` 标明原得量承诺无法凭试筛资料核定。第二遍入账后再给第一遍余货重测，不改写当时选档，也不能使同一筛上料重新可复筛。所有复筛表随 `audit` 独立重放核对。

## 查账

组内 `show ID` 展示当前对象和依据，可选 `--table` 查询专用记录（如 `aeration_intervals`、`screening_lots` 或 `withdrawals`）。省略 `ID` 列出该表。`audit --as-of SEQ` 和 `show --as-of SEQ` 重建指定提交时已知状态。当前审计独立重放原请求与实绩，核对物化状态、氧与热湿证据、份额、出场依赖及三分量总账，列出差异、争议和未知。
