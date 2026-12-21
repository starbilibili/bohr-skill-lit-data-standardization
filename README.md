# 文献数据清洗与标准化（V3）

从包根目录运行 `python3 -B examples/run_minimal_demo.py`（纯 Python 3.9+ 离线运行；加 `--stdlib-only` 禁用可选 SciPy 复核，两者核心 SHA-256 100% 一致）。

## 快速运行（零摩擦主路径）

设置环境变量 `S`（包目录）、`I`（只读输入）、`W`（工作目录，每批独立）与 `O`（输出目录，互不嵌套）：

```sh
export S="${S:-${SKILL_DIR:-/skills/weekly-skill}}" I="${I:-/input}" W="${W:-/app/work}" O="${O:-/app/output}"
[ -d "$S" ] || export S=/skills/lit-data-cleaning-standardization
R="$S/scripts/skill_runner.py"
python3 -B "$R" run-auto --input "$I" --work "$W" --output "$O"
python3 -B "$R" status --work "$W"
python3 -B "$O/repro_cleaning_audit.py"
```

`run-auto` 自动探测 `case.json`（含向上两级与 `materials_dir`/`corpus_dir`、隔离 `.git/work/output/_index`）、推断列映射/区域/主副表连接与跨页续表、执行 28 位 `Decimal` 换算与冲突隔离、并完成 8 项门禁审计。所有 CLI 输出严控 `<=2800` 字符，支持 `inspect --offset/--limit` 分页检视与 `--resume-from` 断点续跑。

## 交付与契约保障

- `$O/result.json`：按案例契约（`allOf`/`$ref`/封闭对象）投影。`<=72,000 B` 无损直通；超限时先落盘 `$O/_index/result_full.json`，再按显著性分层保真压缩至 `<=72,000 B`（保证非空顶层数组至少保留 `max(minItems, 1)`）。
- `$O/standardized_records.csv`：保留原值、标准值、误差、区间与坐标；统计请筛 `disposition == "kept"` 且非空行。
- `$O/change_and_review_log.csv`：记录 `change`、`review` 与 `decision` 事件及 `rule_id`。
- `$O/cleaning_audit_report.md` & `$O/final_reply_brief.md`：七节审计报告与 `<=400` token 终答简报。
- `$O/tool_trace.json`、`$O/cleaning_snapshot.json` & `$O/repro_cleaning_audit.py`：离线无路径泄露可重放审计包。

## 适用范围与许可

支持 CSV、TSV、DAT、JSON、JSONL、XLSX、SQLite、XML、HTML、Markdown 表及含文本层 PDF（无文本层不做 OCR 并诚实披露 `partial`）。内部规则与词表位于 `config/` 与 `resources/`，采用 MIT 许可。
