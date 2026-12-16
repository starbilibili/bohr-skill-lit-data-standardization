# 文献数据清洗与标准化 1.0

从本目录运行 `python3 -B examples/run_minimal_demo.py`。离线运行只需 Python 3.9+。默认模式可使用 SciPy 复核同单位批内均值。PDF 内建解析不完整时依次尝试 fitz、pdftotext、pypdf、pdfminer、pdfplumber。每条命令可加 `--stdlib-only` 禁用扩展。指纹只覆盖六个规范数据结构，不含运行环境、临时路径、扩展统计和日志。仅在可解输入相同时比较指纹。

## 实际运行

使用 Bash，把 S 设为本目录。每案使用全新的 W 和 O，与只读 I 互不嵌套。运行前核对 case.json、task.md、规则文件及材料。先盘点，再根据真实列、条件和抽取身份编写计划。参考 examples/minimal_case_replay.json 的结构，替换其中全部示例值。

```bash
S="$PWD"
I=/input
W=/app/work
O=/app/output
python3 -B "$S/scripts/lit_data_inventory.py" --work "$W" --input "$I" --output "$O"
python3 -B "$S/scripts/inspect_extracted_data.py" --work "$W" --rows --limit 20
# 在 W 按 schemas/cleaning_plan.schema.json 写 cleaning_plan.json
python3 -B "$S/scripts/schema_entity_and_table_cleaner.py" --work "$W"
python3 -B "$S/scripts/value_locale_and_unit_standardizer.py" --work "$W"
python3 -B "$S/scripts/dedup_and_conflict_adjudicator.py" --work "$W" --rollback-verify
# 在 W 写 cleaning_payload.json 与 draft.md，使用真实行号和声明
python3 -B "$S/scripts/cleaning_reconciler.py" --work "$W"
python3 -B "$S/scripts/contract_compiler.py" --work "$W" --append-missing-claims
python3 -B "$S/scripts/consistency_auditor.py" --work "$W"
python3 -B "$O/repro_cleaning_audit.py"
```

## 交付与接管

- result.json 按案例契约投影。支持本地引用、组合分支、可空字段和封闭对象。自带校验器覆盖常用 2020-12 子集，外部引用和自定义词汇需另核。
- standardized_records.csv 保留原单元格、标准值、误差、区间和出处。统计时只选 kept 且非空的实测值。按字符串导入标识和原文列，禁用电子表格公式求值。
- change_and_review_log.csv 按 type 分为 change、review 和 decision。按行号联查规范表。
- cleaning_audit_report.md 给出七节报告，final_reply_brief.md 供最后回复，tool_trace.json 保留编译前后可重放命令。重放需同一输入和工作契约，设置并导出 S、I、W、O。
- cleaning_snapshot.json 与 repro_cleaning_audit.py 放在同一目录，离线验证快照、重算及核心指纹。快照含原始数据，按原材料授权保管。
- 退出码 2 查工作目录 gate_report.json。从受影响的最早一步重跑。只有简报超限时，可按完整句修正后直接重跑门禁。退出码 0 同时检查 status 与未决事项。

## 适用范围与维护

主路径为一行一项读数，支持 CSV、TSV、DAT、JSON 记录数组、JSONL、XLSX、SQLite、XML、HTML 和 Markdown 表。支持带 BOM 的 Unicode、GB18030 和部分西文编码。PDF、正文、BibTeX、RIS 用于查证，无文本层不做 OCR。没有明确抽取表时不得编造行。多指标宽表应先明确拆行依据和派生行标识。候选对枚举开销随组内行数平方增长。

两份 yaml 均为 JSON 子集，规则词表为包内演示维护，先遵循输入声明。添加领域别名、单位系数、上下文字段或阈值后，用小批已知记录核对并运行自检。英文与中文文本审计依赖模式匹配，仍需人工核验原句。参阅 resources 中的三份指南。代码采用 MIT 许可。
