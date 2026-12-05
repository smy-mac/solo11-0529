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
| `blend charge` | `id, sources, position, witness`，可选 `volume, plan_id`。`id` 可引用当前位置已有混合堆。另接受可选 `condensate` 冷凝水工单（见下）。|
| `blend survey` | `id, portion, volume, witness`，可选 `generation`。|

规则键 `water, cn, volume, porosity, temperature` 为闭区间。其余键为 `dry_density, water_density`（g/L），`oxygen_rate`（L/g），`oxygen_min`（L），`heat_rate, latent`（kJ/g），`capacity`（kJ/°C），`respiration, spacing, temperature_band, foreign_a, foreign_b`。未提供的键沿用合成默认值。水率、C/N、实测体积和孔隙分开判定。实际入堆会保存来源与称量，受限实料仍可查。增加负荷前应有适用配置、适用世代的结构证据。

## 分桶冷凝水

排湿蒸发腿（`water.evaporated`）在 `reservoir`（池号）之外可带 `bucket`（桶号）。带桶号的实收水按 `(池号, 桶号)` 存入 `exhaust_water` 表中独立的桶账户行（`kind:"bucket"`，含 `pool`、`bucket`、`balance` 与按原料来源的 `parts`），与只按池号归集的旧池账（键即池号、无 `kind`）完全分开；同一桶内按完全混合处理。只有水腿核对成立（见证齐全、池/桶与余量核对通过、总量守恒）时实收水才入账；核对失败按现有水腿争议写入 `disputes` 并置 `water_pending`，风机实量、电耗和气量照常落档。挂起水腿经 `tunnel reconcile-water` 补齐（证据按腿合并）后按实际桶号入账一次，成功后 `water_pending` 清除，重复补证返回 `NO_PENDING_WATER`。

回灌腿（`water.returned`）同样可带 `reservoir` 与 `bucket`：指定桶时按该桶本次扣水前的来源组成同比扣水，回灌水按原原料来源并入风段份额。桶不存在、已空或余量不足时，整组水腿暂不入量并走水腿争议，风机实绩保留；补证改成足额桶/量后可一次入账。只给池号不给桶号的回灌与旧请求一律走原池账，不能借同名池号抽走分桶水。

`blend charge` 的可选冷凝水工单字段为 `condensate`（也接受 `water`、`condensate_water` 等别名）：

```json
{"mass": 10,
 "routes": [{"reservoir": "P", "bucket": "甲"}, {"reservoir": "P", "bucket": "乙"}],
 "limits": {"U": 8, "V": 2}}
```

- `mass` 为精确用水克数（整数或至多九位小数的十进制字符串，必须大于 0）。
- `routes` 为至多六个可接池/桶：`{"reservoir":"池号","bucket":"桶号"}` 引用分桶账户；省略 `bucket` 的 `{"reservoir":"池号"}` 引用旧池账；也接受 `{"pool":...}`、裸池号字符串等别名。
- `limits` 为本次领入冷凝水中各原料料号（桶内 `parts` 的实际来源键，如 `U`、`V`）允许带入的水量上限；料号不使用桶号或闭段号。也接受 `[{"source":"U","max":8}]` 形式。

配料车对每个桶只做一次同比抽取，各来源抽出比例等于该桶本次实投前组成。求解器用精确分数两阶段单纯形（Bland 规则，结果确定）判定可行性：只要存在满足全数需求与全部上限的取法就配足，并在回执 `changes.condensate` 中列出 `routes[].take`（每桶取量）、`routes[].source_water`（该桶进入混合批的各来源水量）、`source_water`（合计来源水量）与 `bucket_takes`。冷凝水按来源并入混合批 `parts`，随即参与水率、C/N、体积与孔隙计算。凑不成时命令以 `rejected` 返回 `CONDENSATE_PLAN_INFEASIBLE`（路由引用缺失为 `UNKNOWN_EXHAUST_WATER`，路由数越界为 `CONDENSATE_ROUTES` 等），事务保存点回滚，原料、桶存与目标混合批均无半笔变动。

可行取法之间采用稳定默认取舍 `mixed-first-preserve-pure`：先最大化从多来源混合桶/旧池账的抽取（优先动用混合水，保留单来源纯桶供下一班单独使用），再按工单路由顺序逐桶最大化纯桶取量。该偏好只在可行解之间选择，不会使带硬上限的工单落空；相同输入在重放与 `audit` 重建下得到同一分配。验收见 `tests/test_condensate_buckets.py`（两只桶：甲 10 g 纯 U、乙 10 g U/V 各 5 g 的全部题目叙事、默认取舍、回灌、重送回执、`audit` 与 `--as-of` 时点）。

## 通风和补证

| 命令 | 字段 |
| --- | --- |
| `tunnel register` | `id, position, temperature`，可选 `interlock`。`load` 可带 `id, source, amounts, c, n, witness` 和可选的 `volume` 作为独立台架期初。|
| `tunnel authorize` | `id, tunnel, portion, start, end, witness`。停机或限制后使用 `recovery: true`。|
| `tunnel settle` | `segment, status, air, energy, heat_loss, degraded, witness, oxygen, water`。`at` 为实结束，`status` 为 `complete` 或 `interrupted`。|
| `tunnel observe` | `id, tunnel, portion, generation, observed, temperature, witness`。迟到氧证据用 `id, segment, observed, oxygen, witness`。|
| `tunnel reconcile-water` | `segment, witness, water`。提交补齐或更正的水腿，可引用本段已有水腿记录。|

`oxygen` 使用 `id, segment, fraction, out, observed, witness`，迟到记录在外层提供编号、段和见证。缺失证据保留未知。闭段氧见证缺失或空白时，回执标记 `OXYGEN_WITNESS_MISSING`，保留风机实量、降解声称和有效水腿，释放占用。实际降解量和温升为未知。`water` 中 `added, returned, evaporated` 各有 `mass, witness`（零也须见证）；有量的回流及蒸发须带 `reservoir`，并可带 `bucket` 指明实收/回灌桶号（见“分桶冷凝水”）。水腿合并核对后一次入账。争议段仍保存实际电耗和气量。新测温可支持恢复，旧争议热结余继续留档。持续段使用半开区间，须在配置切换处拆段。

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

## 查账

组内 `show ID` 展示当前对象和依据，可选 `--table` 查询专用记录（如 `aeration_intervals`、`screening_lots` 或 `withdrawals`）。省略 `ID` 列出该表。`audit --as-of SEQ` 和 `show --as-of SEQ` 重建指定提交时已知状态。当前审计独立重放原请求与实绩，核对物化状态、氧与热湿证据、份额、出场依赖及三分量总账，列出差异、争议和未知。
