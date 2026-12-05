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
| `tunnel settle` | `segment, status, air, energy, heat_loss, degraded, witness, oxygen, water`。`at` 为实结束，`status` 为 `complete` 或 `interrupted`。可选 `fragments` 收存具名记录器的见证片段。|
| `tunnel observe` | `id, tunnel, portion, generation, observed, temperature, witness`。迟到氧证据用 `id, segment, observed, oxygen, witness`。|
| `tunnel reconcile-water` | `segment, witness, water`。提交补齐或更正的水腿，可引用本段已有水腿记录。|
| `tunnel treat` | `portion, claim, fragments, pings, witness`。`claim` 为 `temperature, seconds`；`fragments` 各项给 `fragment, offsets`；`pings` 各项给 `readings` 与 `witness`。|

`oxygen` 使用 `id, segment, fraction, out, observed, witness`，迟到记录在外层提供编号、段和见证。缺失证据保留未知。闭段氧见证缺失或空白时，回执标记 `OXYGEN_WITNESS_MISSING`，保留风机实量、降解声称和有效水腿，释放占用。实际降解量和温升为未知。`water` 中 `added, returned, evaporated` 各有 `mass, witness`（零也须见证）；有量的回流及蒸发须带 `reservoir`。水腿合并核对后一次入账。争议段仍保存实际电耗和气量。新测温可支持恢复，旧争议热结余继续留档。持续段使用半开区间，须在配置切换处拆段。

## 翻堆、筛分、检测和出场

| 命令 | 字段 |
| --- | --- |
| `product register` | `id, kind, source, position, amounts, c, n, witness`，`kind` 为 `pile` 或 `product`。|
| `product turn` | `id, portion, position, amounts, witness`，可用 `source_amounts` 按来源给向量，或 `plan: true` 登记计划。|
| `product screen` | `id`（工次）、`portion, outputs`，可选 `input`。`outputs` 的 `product, return, loss` 均给质量向量与 `witness`，可指定 `id, position`。有损失填 `loss_reason`。更正填 `corrects`（上次争议实作编号），使用原工次。|
| `product observe` | `id, portion, generation, observed, temperature, ambient, witness`。|
| `product test` | `id, portion, generation, observed, respiration, foreign, witness`。可附 `observations` 数组，同时登记测温。化验见证独立于实作见证。|
| `product dispatch` | `portion, use, recipient, amounts, witness`，按现存组成同比。`use` 为 `A, B, rework`；返工还需新份额 `id, position`。|
| `product withdraw-test` | `evidence`（检测编号）、`witness`。|

翻堆后的旧堆余料和新堆分别复测。筛分争议锁定原份额，闭合修正才生成各去向。成品检测依据两条适用的温度观察、呼吸活性及异物率。出场改变余料世代；后续放行使用当前世代证据。撤检冻结相关现存量并保留既交付去向。返料和返工份额可按现存质量参加重新配料。

## 热处理开筛核定

只有 `tunnel register` 的 `load` 里显式给出 `treatment: true` 的期初台架料才办理开筛核定。门槛与连续秒数由配置键 `treatment_temperature, treatment_seconds` 给出（闭区间，默认 55000 m°C 与 3600 秒）。

`tunnel settle` 的 `fragments` 每片给 `recorder, start, end, minimum, witness`：`start, end` 是该记录器本地钟上的半开秒区间，`minimum` 是见证人确认整片都达到的下限。片归入闭段所属风段，闭段只结到实际停机的 `at`。记录器在同一堆的整次处理里只用一套整数秒偏移。

`tunnel treat` 为一份堆料开出有条件凭据。每片在 `fragments` 中给出至多三个候选偏移（`offsets`），一单至多六个记录器；`pings` 可提交两台记录器看见同一次打点时各自读到的秒数。只有同时满足全部打点与候选偏移的整套对时关系才计入。每套关系把达标片（`minimum` 不低于门槛）换算到场内钟，再与所属风段授权的实际运行区间取交；首尾相接可连算，交叠只计一次，空一秒即重新起算。闭段的计算温度与片内最低温无关，不能替代见证。

- 无任何一套合法关系：回执 `reasons` 为 `TREATMENT_CONFLICT`，凭据 `status` 为 `conflict`，不得当作无条件通过。
- 有合法关系但某套的 `longest` 不足要求秒数：`TREATMENT_INSUFFICIENT`，`status` 为 `insufficient`。
- 每套都够长：受理，凭据 `status` 为 `conditional`，逐套列明 `offsets`、合并后的 `windows` 与 `longest`。这是附对时条件的签法：交班人须保留两种时钟解释，不能把其中一段冒写成已知时刻。

`show ID --table heat_certificates` 可复核凭据所依据的 `relations` 与 `windows`；`--table heat_fragments` 可复核见证片段。

## 开筛门禁

`product screen` 只对 `treatment` 为真的份额设门。它不接受 `tunnel treat` 给出的 `tunnel`/`blend`/`bench` 以外的任何实作来源，也不把 `generation` 推进当作重做热处理的理由：

- 同一热处理世代里先筛一部分、再筛余料，第二次沿用原凭据（`signature` 为 `inherited`），不要求重做。
- `product turn` 实际搬走一部分后，余料与新堆各自进入新的热处理世代，两处都要重新取得证据才能再筛。搬运本身不需要先取消通风占用。
- 被拒的开筛不扣料、不锁份额、不生成各去向；计划性搬运（`plan: true`）只登记、不推进世代。
- 已筛出的成品和返料按各自份额独立留存，后续翻堆不得改动其账面。

`demo` 与 `fixture treatment` 离线演示上述补证、中断和先筛后翻，`audit` 可核对裁判、实际领取量与各去向。

## 查账

组内 `show ID` 展示当前对象和依据，可选 `--table` 查询专用记录（如 `aeration_intervals`、`screening_lots` 或 `withdrawals`）。省略 `ID` 列出该表。`audit --as-of SEQ` 和 `show --as-of SEQ` 重建指定提交时已知状态。当前审计独立重放原请求与实绩，核对物化状态、氧与热湿证据、份额、出场依赖及三分量总账，列出差异、争议和未知。
