---
name: lit-data-cleaning-standardization
description: "清洗论文抽取记录与规则，关联主副表与续表，保护元素 Na 与缺失 NA，拆解 ND/BLOD/区间/±，28 位 Decimal 换算 SI，按上下文去重并隔离科学冲突，row_id/rule_id 追溯。不用于湿实验或联网。"
---

# 文献数据清洗与标准化

一案一批，仅据只读 `$I` 清洗；
抽取行不代称原始实验。
每轮先探 `$S` 导出 `S/I/W/O` 与 `R`；
禁连接符与、退出开关、切目录指令、裸读或伪造 `complete`。
CLI 输出限 `<=2800` 字符（0 截断）。

## Step 1 零摩擦主路径（2–3 cmds）

优先运行 `run-auto` 与 `status`：
- 探测 `case.json`（含向上两级与 `materials_dir`/`corpus_dir`）
- 隔离 `.git`、`work`、`output`、`_index` 与夹具
- 推断列映射与区域制式
- 识别主副表与跨页续表
- `Na` 保护与 28 位 `Decimal` 换算
- 科学冲突隔离与双向追溯
- 封闭契约补全与无占位 `draft.md`
- 超 `72,000 B` 保底非空数组落 `_index/result_full.json`

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; [ -d "$S" ] || S=/skills/lit-data-cleaning-standardization
R="$S/scripts/skill_runner.py"
python3 -B "$R" run-auto --input "$I" --work "$W" --output "$O"
python3 -B "$R" status --work "$W"
python3 -B "$O/repro_cleaning_audit.py"
```

验收：
- `status=complete`（坏件/扫描件批报 `partial`）
- `gates_passed=8`、`0` `.jsonl`
- `brief <=400` tokens
- `$O/result.json <=72,000 B`

## Step 2 盘点、检视与计划精修

需覆写或排障时按页检视并改计划：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; [ -d "$S" ] || S=/skills/lit-data-cleaning-standardization
R="$S/scripts/skill_runner.py"
python3 -B "$R" bootstrap --work "$W" --input "$I" --output "$O" --case "$I/case.json" --task "$I/task.md"
python3 -B "$R" inventory --work "$W" --input "$I" --output "$O" --bootstrap
python3 -B "$R" plan --work "$W" --emit-skeleton
python3 -B "$R" inspect --work "$W" --rows --offset 0 --limit 20 --max-chars 3200
python3 -B "$R" plan --work "$W" --plan "$W/cleaning_plan.json"
python3 -B "$R" execute --work "$W" --rollback-verify --review-overlay "$W/review_overlay.json"
```

`inspect` 选项：
- `--list`、`--tables`、`--rules`
- `--faults`、`--joins`、`--units`、`--anomalies`
- `--skeleton-hints`、`--contract`、`--state`
- `--case`、`--task`
- `--doc <id>`、`--para <str>`
- `--search <str>`、`--regex <pat>`
- `--offset <n>`、`--limit <n>`
- `--cursor <n>`、`--stdlib-only`

据 `$W/plan_skeleton.json`、`$W/skeleton_hints.json`、
`"$S/schemas/cleaning_plan.schema.json"` 与
`"$S/resources/field_entity_and_unit_guide.md"` 写 `"$W/cleaning_plan.json"`：
1. 必填：
   - `case_topic`
   - `number_locale_policy`
   - `field_mappings`（共享列省 `table_id`）
   - `table_joins_and_continuations`
     `primary_table_id`+`supplement_table_id`/`continuation_table_id`+`join_keys`
   - `entity_normalizations`
   - `row_provenance_locks`（整数 `row_index`）
   - `context_dedup_keys`
2. 授权：
   - `fraction_scale`
   - `target_units`
   - `ppm_equivalent_mg_L`

注记见 `"$S/resources/cleaning_report_and_review_template.md"`：
写 `"$W/review_overlay.json"` 为 `{"reviews":[{"row_id":"ID","reason":"原因","note":"说明"}]}`；
无注记可省 `--review-overlay`。
`plan` 落 `"$W/cleaning_plan_lock.json"`；
`execute` 完成 `1.0` 回滚校验。

## Step 3 清洗准则与八门禁

核心规则：
- 主副表按 `source_document_id` + `sample_id` 左连
- 续表核对同列，禁一对多扩行
- `RULE-E03` 护 `"Na"`/`"Na+"`/`"NaCl"`
- `NA`/`ND`/`BLOD`/`<0.05`/区间/`±` 置空禁补零
- 28 位 `Decimal` 换算 `mg/L->g/L`、`h^-1->min^-1`、`fraction->%`
- `degC<->K`（`delta` 无偏移）；缺 `mw` 阻断跨维
- 同条件重复合并；不同条件分列
- 同条件冲突双向回指 `row_id`/`rule_id`

精修按 `"$S/schemas/cleaning_payload.schema.json"` 与 `$S/config/cleaning_and_unit_rules.yaml`
写 `"$W/cleaning_payload.json"` 与 `"$W/draft.md"`：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; [ -d "$S" ] || S=/skills/lit-data-cleaning-standardization
R="$S/scripts/skill_runner.py"
python3 -B "$R" reconcile --work "$W" --scaffold-draft --payload "$W/cleaning_payload.json"
python3 -B "$R" compile --work "$W" --append-missing-claims
python3 -B "$R" audit --work "$W"
python3 -B "$O/repro_cleaning_audit.py"
```

## Step 4 交付、续跑与异常表

工作产物：
- `"$W/cleaning_plan_lock.json"`
- `"$W/cleaning_payload.json"`
- `"$W/draft.md"`
- `"$W/candidate.json"`
- `"$W/gate_report.json"`

交付产物：
- `"$O/result.json"`
- `"$O/cleaning_audit_report.md"`
- `"$O/standardized_records.csv"`
- `"$O/change_and_review_log.csv"`
- `"$O/tool_trace.json"`
- `"$O/final_reply_brief.md"`
- `"$O/cleaning_snapshot.json"`
- `"$O/repro_cleaning_audit.py"`

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"; [ -d "$S" ] || S=/skills/lit-data-cleaning-standardization
R="$S/scripts/skill_runner.py"
python3 -B "$R" run-auto --work "$W" --input "$I" --output "$O" --resume-from execute
python3 -B "$R" execute --work "$W" --rollback-to plan
python3 -B "$R" status --work "$W"
```

|异常|处置|
|---|---|
|空表/扫描件/损坏|披露故障保 `partial`|
|孤立或一对多连接|入复核队列禁扩行|
|缺失/ND/BLOD/区间|`standardized_value` 置空禁补零|
|缺分子量/未知单位|保留原值与原单位|
|同条件科学冲突|隔离并双向回指 `row_id`/`rule_id`|
|数字区域歧义|行标记优先，否则入队|
|超 `72,000 B` 语料|保非空数组写 `_index/result_full.json`|
|Gates 1–7 / Gate 8 失败|1–7 回改；仅 8 改简报重跑 `audit`|
