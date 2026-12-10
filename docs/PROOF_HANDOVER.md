# 换版校样交接

磨坊街道把 12 张公告校样全部换了编号，正文一字未动；按编号比对的换版摘要却报
“新增 12 张、撤下 12 张”。本模块在既有照明公告服务上增加**换版校样交接**：
以正文句为单位重新对齐新旧校样、把只有一联的纸质校签做一对一派单，给出
“沿用旧校签 / 必须再校”的逐句结论，并在错勾晚到、分批付印时保留批号快照、
生成精确补正单、用余下有效勾为重排未付印部分。

实现：`service/domain/proof_matching.py`（纯算法，无 IO）与
`service/domain/proof_handover.py`（SQLite 状态与动作），动作挂在
`service/domain/workflow.py`，CLI 子命令与 `/v1/actions/{action}` 自动可用。

## 业务规则

1. **正文差与编号差分开**。换版摘要的 `reported_added/reported_removed` 是按
   校样编号的 naive 结果（本批 12/12）；服务对全部新旧句子做文本多重集差，
   输出 `summary.body_added/body_removed` 与 `renumber_only`。整批只换号时
   两者都是 0；真换了字，对应句子在配对结论中为 `recheck`，原因
   `changed_text`。
2. **校签一联、一对一**。12 张旧样各有一张纸质校签（每联），一张旧样只能随
   一张新样交印，每张新样只收一张旧样的签。排单是旧签→新样的**双射**；
   已随某个付印批号交走的 `(old_proof,new_proof)` 永久锁定，重排只在剩余
   新旧集合上进行，数据库对 `(handover,old_proof)`、`(handover,new_proof)`
   各有唯一约束。
3. **逐句打勾、同文才抵、一处一勾**。勾挂在旧样的具体句子出现位置（sid）上；
   只有归一化后文字完全相同的旧句勾才能抵新句。同一文字在一张样上印两处，
   必须有两个不同的有效勾分别抵两处（按文本类内做出现级最大匹配，顺序稳定）。
   缺勾、勾被晚到错勾记录作废时，该新句为 `recheck`，原因 `missing_check`。
4. **两个优化目标**（对任意双射可加计算）：
   - `R` 全批重读句数 = 未被有效勾覆盖的新句总数，印厂希望最少（`reread_min`）；
   - `U` 可整张付印的急件数 = `urgent=true` 且每句都有有效勾的新样数，
     居民窗口希望最多（`urgent_max`）。
   子集 DP（`2^n`，n=12）给出完整 `(R,U)` 帕累托前沿与两张规范单：
   `reread-first`（R 最小，并列取 U 最大）与 `urgent-first`（U 最大，并列取
   R 最小）。
5. **同时最优就照单交接**。若 `reread-first` 的 U 等于全局 `urgent_max`
   （`joint_optimum=true`），服务选定该单。
6. **两头顾不上时服务定单并暴露增量**。默认服务策略为 `reread-first`
   （可用 `policy:"urgent-first"` 改选）。响应 `plan.tradeoff` 与中文 `notice`
   明确给出：换急件优先单可**多赶上 `more_urgent_if_urgent_first` 张急件**、
   但要**多重读 `more_reread_if_urgent_first` 句**（反向即少重读/少赶上）。
   `plan.frontier` 列出全部帕累托点及配对。接班人据此能看出换一种安排的代价。
7. **分批付印与批号快照**。`issue-print-batch` 从当前服务单中选取配对：
   缺省签发剩余全部；`urgent_only=true` 只发“急件且句句有勾”的整张可付印
   样；`pairs` 可给新样 id 或 `{old_proof,new_proof}`（必须在当前单上）。
   每个批号保存不可变快照：随纸交走的每张校签全部勾记录（含当时是否有效）、
   新旧原句、逐句沿用链接。印厂用 `get-print-batch` 或
   `GET /v1/print-batches/{batch_no}` 查当时状态，后续更正只做标注、不改快照。
8. **晚到错勾与补正单**。`record-proof-correction` 指到
   `(old_proof, old_sid)`（也支持 `checks` 多条或 1-based `old_position`）。
   记录在同一事务内作废旧勾、对未付印剩余集重排并追加计划版本；返回的
   `printed_sheet`/`build-correction-sheet` 只列**曾用该勾链接付印**的句处
   （批号、新旧样/sid、原句），未付印或该勾未被使用的一律不列。批号查询的
   `later_corrections` 反向标注哪些链接后来被错勾命中。
9. **并发与重试**。HTTP 为 `ThreadingHTTPServer`，每个动作在
   `BEGIN IMMEDIATE` 事务内完成读-算-写，SQLite WAL 串行化写者；窗口签发与
   校对收更正并发不会重复消耗同一联。`batch_no` 与 `correction` id 是领域
   幂等键：同号同内容重放返回原记录，同号不同内容返回 409。
10. **性能**。12+12 批次的规划为毫秒级；实测进程内接单 p95 约 70ms、
    CLI 端到端（含解释器启动）p95 约 100ms，满足 95% 接单 ≤200ms。

## 动作一览

规范名与等价别名都注册在 `workflow.ACTIONS`，`python3 -m service actions`
可查；每个动作都是 `python3 -m service <action> --json '{...}'` 或
`--input file.json`，HTTP 为 `POST /v1/actions/<action>`。

| 动作（规范名） | 用途 | 关键输入 |
| --- | --- | --- |
| `open-revision-handover` | 打开换版摘要接单，落库并产出 v1 交印单 | `handover`、`old_proofs`、`new_proofs`、`summary`、`actor`、`policy?` |
| `get-revision-handover` | 读取最新视图：逐句结论、计划/前沿/权衡、更正、已发批次、锁定配对 | `handover` |
| `replan-revision-handover` | 用余下有效勾对未付印集重新排，追加计划版本 | `handover`、`policy?` |
| `issue-print-batch` | 窗口按交印单签发纸本，创建付印批号与快照 | `handover`、`batch_no?`、`actor?`、`pairs?`、`urgent_only?`、`policy?` |
| `get-print-batch` | 印厂按批号查随纸校签、原句与事后更正标注 | `batch_no` |
| `list-print-batches` | 列批号（可按 `handover` 过滤） | `handover?`、`limit?` |
| `record-proof-correction` | 登记晚到错勾，返回影响行与重排方案 | `handover`、`correction`、`old_proof`、`old_sid`（或 `checks`）、`actor?`、`note?` |
| `build-correction-sheet` | 生成只含已付印依赖处的补正单 | `handover`、`correction` |
| `list-revision-handovers` | 列交接单与进度计数 | `limit?` |

常用别名：`take-revision-order`、`open-proof-handover`、`plan-revision-proofs`、
`get-proof-handover`、`replan-proof-handover`、`issue-print-order`、
`query-print-batch`、`record-wrong-check`、`submit-proof-correction`、
`issue-correction-sheet`、`list-proof-handovers` 等。

只读 HTTP 路由：

- `GET /v1/print-batches/{batch_no}` → 批号快照（等价 `get-print-batch`）
- `GET /v1/revision-handovers/{handover}` → 交接视图（等价 `get-revision-handover`）

## 输入文档形状

```json
{
  "handover": "rev-20261210-twelve",
  "title": "12张公告校样换版交接",
  "actor": "typesetter-lin",
  "policy": "reread-first",
  "summary": {"basis": "proof-number", "reported_added": 12, "reported_removed": 12},
  "old_proofs": [
    {"proof": "O-01", "urgent": false,
     "sentences": [{"sid": "s1", "text": "……原句……"}],
     "ticks": ["s1", "s2"]}
  ],
  "new_proofs": [
    {"proof": "N-01", "urgent": true,
     "sentences": [{"sid": "n1", "text": "……原句……"}]}
  ]
}
```

容错字段别名：证明 id 可用 `proof_id/id/code`；句子可用字符串或
`{sid|id, text|content|body}`；勾可用 `ticks/checks`（sid 列表、1-based
位置整数或 `{sid|position|index}`）、`tag.checks` 或逐句 `checked:true`；
急件标记接受 `urgent/rush/express/priority`。新旧证明数量必须相等且
各 1–24 张（业务批次为 12），id 两侧不得相交。

## 输出要点（`open-revision-handover`）

- `summary`：`reported_added/removed` 与 `body_added/removed/renumber_only`；
- `plan.chosen.sentence_results[]`：每句 `status` 为 `carried`（带
  `old_proof/old_sid`）或 `recheck`（带 `reason=changed_text|missing_check`）；
- `plan.chosen.pairs[]`：配对级 `links[]`（勾抵明细）与 `rechecks[]`；
- `plan.reread_min / urgent_max / joint_optimum`、`plan.sheets`（两张规范单，
  各含完整 pairs）、`plan.frontier`、`plan.tradeoff`、`plan.notice`；
- `corrections[]`、`issued_batches[]`、`locked_pairs[]`、`version`。

## 运行与验证

```sh
python3 -m unittest tests.test_proof_handover -v     # 21 个领域/持久化/并发/CLI/HTTP 测试
python3 -m unittest                                  # 全部 104 个回归
python3 -m pytest -q

python3 scripts/make_proof_fixture.py                # 重新生成 12 张标准夹具
python3 examples/proof_handover_demo.py /tmp/demo.sqlite3 --fresh
python3 -m service --db /tmp/scen.sqlite3 demo \
  --scenario fixtures/proof_handover_scenario.json    # 8 步端到端场景
```

手动 CLI 流程：

```sh
python3 -m service --db state/proof.sqlite3 open-revision-handover \
  --input fixtures/proof_revision_intake.json
python3 -m service --db state/proof.sqlite3 issue-print-batch \
  --json '{"handover":"rev-20261210-twelve","batch_no":"PB-1","urgent_only":true}'
python3 -m service --db state/proof.sqlite3 record-proof-correction \
  --json '{"handover":"rev-20261210-twelve","correction":"C1","old_proof":"O-02","old_sid":"s1"}'
python3 -m service --db state/proof.sqlite3 build-correction-sheet \
  --json '{"handover":"rev-20261210-twelve","correction":"C1"}'
python3 -m service --db state/proof.sqlite3 get-print-batch --json '{"batch_no":"PB-1"}'
```

## 边界与退化

- 新旧张数不等、sid 重复、勾指向不存在的句子、同交接号提交不同摘要：422/409。
- 同批号已属另一交接单、同更正号内容不同：409。
- 并发重复签发同一整单：仅一个批号成功，其余在序列化后看到剩余集为空或配对
  已锁定，返回 422/409；数据库唯一约束是最后防线。
- 已付印快照不随后续更正或重排改变；更正只影响补正单、批号标注与未付印重排。
- 规划为标准库实现，无新增依赖；SQLite 仍为唯一持久化与并发边界。
