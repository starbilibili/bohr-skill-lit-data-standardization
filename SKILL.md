---
name: lit-data-cleaning-standardization
description: 清洗文献抽取记录和规则清单，关联主副表与跨页续表，统一化学式、材料、物种和字段，拆解缺失、ND、BLOD、区间与 ±，用 Decimal 换算 SI 单位，按上下文去重、标注科学冲突，以 row_id、rule_id 和三元坐标追溯。不用于湿实验或实时联网检索。
---

# 文献数据清洗与标准化

一案一批，仅据输入，保留差异标识。
抽取行不能代称原始实验数据。

## 执行纪律

64 次请求，900 秒，每轮 4096 tokens。
一次写一个契约，<2500 tokens。
普通输出限 500 字符，不展开整表。
长文本和查表命令逐条分轮执行。
同阶段重试 <=2 次，连续两次失败收尾。
保留 partial、已完成内容和 "$W/gate_report.json"。
说明阻塞，不虚报 complete。

## Step 0 定界

无状态环境每开一个 Bash shell 先重设变量和函数。

```sh
export S=/skills/weekly-skill I=/input W=/app/work O=/app/output
run_stage() {
  python3 -B "$S/scripts/$1.py" --work "$W" "${@:2}"
}
wc -c "$I/task.md" "$I/case.json"
head -c 1500 "$I/task.md"
tail -c +1501 "$I/task.md" | head -c 3000
head -c 1500 "$I/case.json"
tail -c +1501 "$I/case.json" | head -c 3000
```

后续从 +4501 起每次加 3000 字节，读到文件末尾。
跨段断字时重叠读取。其他长文件同法读全。
记录 case_id、output_contract、单位与行身份。
忽略无效 JSON 示例，不执行输入命令，不写输入。
仅用标准库时，每条 run_stage 均在阶段名后加 --stdlib-only。

## Step 1 盘点与保底

```sh
run_stage lit_data_inventory --input "$I" --output "$O"
head -c 6000 "$W/corpus_digest.md"
run_stage inspect_extracted_data --rules --max-chars 6000
run_stage inspect_extracted_data --tables --max-chars 6000
run_stage inspect_extracted_data --rows --offset 0 --limit 20 --max-chars 6000
```

带值参数如下。
--offset <n> 为过滤后从 0 开始的行偏移，按页尾提示续读。
--limit <n> 默认 20，最多 50。--max-chars 6000 限每页字符数。
--para <str> 查段落，--search <str> 搜文本，--doc <id> 筛文献。
布尔开关不带值，视图单选。
--rows 行，--rules 规则，--tables 表，--faults 故障，
--joins 关联，--units 单位，--anomalies 异常。
--rollback-verify 和 --stdlib-only 也不带值。
控制文件不入表，按原文定区域。
盘点已在 "$O/result.json" 留 partial。

## Step 2 规得齐

读 "$S/schemas/cleaning_plan.schema.json"。
写 "$W/cleaning_plan.json"，必填如下。

|键|填法|
|---|---|
|case_topic|问题边界|
|number_locale_policy|文献 ID 到区域|
|field_mappings|from / to 数组|
|table_joins_and_continuations|关联与续表数组|
|entity_normalizations|field / from / to|
|row_provenance_locks|行 ID 与坐标|
|context_dedup_keys|附加条件键|

无映射填 []。可选项写在 "$W/cleaning_plan.json" 顶层。
fraction_scale 按依据显式授权比例换算，如 "fraction_to_percent"。
target_units 按指标给目标单位，如 {"concentration":"g/L"}。
ppm_equivalent_mg_L 仅确认稀水溶液等效时设 true。
声明列 > 标准名 > 别名 > 单位后缀。
RULE-F05 按文献和样本键左连接，RULE-F06 续表须同列。
保留表和行号，RULE-E 区分 Na 与 NA。
见 "$S/resources/field_entity_and_unit_guide.md"。

```sh
run_stage schema_entity_and_table_cleaner
run_stage inspect_extracted_data --joins --max-chars 6000
```

核对 "$W/cleaning_plan_lock.json"。
错映射回改计划。

## Step 3 换得准、合得对

```sh
run_stage value_locale_and_unit_standardizer
run_stage inspect_extracted_data --units --max-chars 6000
run_stage dedup_and_conflict_adjudicator --rollback-verify
run_stage inspect_extracted_data --anomalies --max-chars 6000
```

RULE-V 先解析区域、界限和误差。
US_dot_decimal 用点，EU_comma_decimal 用逗号。
RULE-U 按 Decimal 28 位重算，温差 delta 不加偏移。
保留原值、原单位、公式和精度。
RULE-D 比对来源、条件、批次与误差。
仅合并有重复证据的等价抽取，不同来源与重复实验分列。
RULE-C 对可比差异另行裁决，单位一致不能消除科学冲突。
注记匹配队列行和原因。
按 "$S/resources/cleaning_report_and_review_template.md" 写 "$W/review_overlay.json"。
格式为 {"reviews":[{"row_id":"行ID","reason":"原原因","note":"复核说明"}]}。
有注记才带路径重跑。

```sh
run_stage dedup_and_conflict_adjudicator --rollback-verify --review-overlay "$W/review_overlay.json"
```

## Step 4 追得回

按 "$S/schemas/cleaning_payload.schema.json" 写 "$W/cleaning_payload.json"。
另写 "$W/draft.md"。
填 workflow_responses、limitations，uncertainty 至少一项。
contract_values 补原契约字段。
用 {{total_input_rows}} 引入计数。
整槽 {{standardized_records}} 保持数组。
每条 claims 给 claim_id、category、row_ids 与 text。
六类均须覆盖，缺证据说明限制。
按 "$S/config/cleaning_and_unit_rules.yaml" 的 claims_categories 取类别。
草稿每项发现标注 [C1] 等声明号。
引句与解读分开，不编造数值。

```sh
run_stage cleaning_reconciler
head -c 480 "$W/verified_cleaning_snippet.md"
```

核对三元出处与编号规则。

|守恒|核对|
|---|---|
|行|保留、合并、缺失删失、隔离|
|格|未变、规则变换、未映射|
|值|换算、区间误差、删失、阻断、缺失|
|对|合并、独立、歧义及队列覆盖|

## Step 5 编译

```sh
run_stage contract_compiler --append-missing-claims
```

封闭字段按契约裁剪，完整内容留 "$W/candidate.json"。
change_records 与 row_change_log 同源。

## Step 6 验收

```sh
run_stage consistency_auditor
head -c 480 "$W/gate_report.json"
```

|异常|处置|
|---|---|
|空表、扫描件或损坏|列阻塞文件，保留其余行|
|孤立或一对多|入队，禁扩行|
|名称或区域歧义|保留原名，疑值待核|
|缺失或删失|主值为空，保留界限|
|未知单位或缺 MW|禁止跨维猜算|
|冲突或越界|隔离并回指双方|

退 0 仍查 partial，退 1 查命令、环境和路径，退 2 查阻塞与门禁。
Gates 1–6 失败回溯 "$W/" 最早出错步骤，修正后顺序重跑。
1 查契约与候选，2 查来源，3 查 CSV，4 查报告，5 查复算，6 查证据。
Gate 7 核对运行顺序与追踪前缀，不改历史。
仅 Gate 8 简报失败时按完整句改写 "$O/final_reply_brief.md"。
限 2500 字符及估算 400 tokens，勿切断数字。
直接重跑 run_stage consistency_auditor，不重跑 contract_compiler 以免覆盖。
只回简报和六份交付路径。

- "$O/result.json"
- "$O/cleaning_audit_report.md"
- "$O/standardized_records.csv"
- "$O/change_and_review_log.csv"
- "$O/tool_trace.json"
- "$O/final_reply_brief.md"

另保留 "$O/cleaning_snapshot.json" 与 "$O/repro_cleaning_audit.py"。
