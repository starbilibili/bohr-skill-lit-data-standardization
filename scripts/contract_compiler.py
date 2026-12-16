from cleaning_reconciler import *

BRIEF = "final_reply_brief.md"


def brief_fits(s):
    return bool(s.strip()) and len(s) <= 2500 and estimate_tokens(s) <= 400


def brief(items):
    out = ""
    for item in items:
        for sentence in re.split(r"(?<=[。！？!?])|(?<=\.)\s+(?=[A-Z])|\n", item):
            if not sentence.strip():
                continue
            candidate = out + sentence.strip() + "\n"
            if brief_fits(candidate):
                out = candidate
    return out


def csv_text(rows, cols):
    buf = io.StringIO()
    keys = cols + sorted(set().union(*(r.keys() for r in rows)) - set(cols))
    writer = csv.DictWriter(buf, fieldnames=keys, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: dump(v) if isinstance(v, (dict, list)) else v for k, v in r.items()})
    return buf.getvalue()


def compile_case(w, m, append):
    inv = inventory(w)
    payload = m["payload"]
    schema = inv["schema"]
    r = load(w / "cleaning_results.json")
    b = r["conservation_summary"]
    ok = not m["partial_required"]
    message = f"输入 {b['total_input_rows']} 行，合并 {b['dedup_merged_rows']} 行，输出 {b['total_output_rows']} 行，待复核 {b['total_review_items']} 项。"
    specs = list(property_specs(schema, "summary"))
    summary = b
    if any(
        not validate_against_contract(message, s, root=schema)
        and any(
            t.get("type") == "string" or isinstance(t.get("type"), list) and "string" in t["type"]
            for group in schema_choices(s, schema)
            for t in group
        )
        for s in specs
    ):
        summary = message
    claims = payload["claims"]
    draft = m["draft"]
    for x in claims:
        label = "[" + x["claim_id"] + "]"
        if label not in draft:
            require(append, "uncited claim " + label)
            draft += "\n" + x["text"] + " " + label
    sources = [x["evidence_anchor"] for x in load(w / "aligned_tables.json")]
    obj = {
        **payload["contract_values"],
        **r,
        "summary": summary,
        "case_id": inv["case_id"],
        "sources": sources,
        "change_records": r["row_change_log"],
        "uncertainty": payload["uncertainty"] + m["blocking_issues"],
        "limitations": payload["limitations"],
        "claims": claims,
        "workflow_responses": payload["workflow_responses"],
        "advisory_issues": inv["advisory_issues"],
        "core_sha256": m["core_sha256"],
    }
    result = prune_closed(with_status(obj, schema, ok), schema, schema)
    state = "complete" if ok else "partial"
    report = "\n\n".join(
        [
            "# 文献数据清洗审计 · " + state,
            "## 1 输入与范围\n" + message + "\n" + dump(m["blocking_issues"]),
            "## 2 规则与关联\n" + draft,
            "## 3 数值与单位\n" + dump(r["batch_statistics"]),
            "## 4 重复抽取\n"
            + "\n".join(
                dump(x)
                for x in r["dedup_and_merge_decisions"]
                if x["decision"] == "duplicate_extraction"
            ),
            "## 5 冲突与人工复核\n" + "\n".join(dump(x) for x in r["human_review_queue"]),
            "## 6 行账与证据\n"
            + m["snippet"]
            + "\n"
            + "\n".join(
                "[" + x["claim_id"] + "] " + x["text"] + " " + compact(x["row_ids"]) for x in claims
            ),
            "## 7 局限与复算\n"
            + dump(obj["uncertainty"] + obj["limitations"])
            + "\npython3 -B repro_cleaning_audit.py\n"
            + m["core_sha256"],
        ]
    )
    rows = [{**x["fields"], **x} for x in r["standardized_records"]]
    events = [
        dict(type=t, **x)
        for t, key in [
            ("change", "row_change_log"),
            ("review", "human_review_queue"),
            ("decision", "dedup_and_merge_decisions"),
        ]
        for x in r[key]
    ]
    files = {
        "cleaning_audit_report.md": report,
        "standardized_records.csv": csv_text(
            rows,
            [
                "row_id",
                "disposition",
                "material",
                "metric",
                "raw_value",
                "raw_unit",
                "standardized_value",
                "target_unit",
            ],
        ),
        "change_and_review_log.csv": csv_text(
            events,
            ["type", "row_id", "rule_id", "reason", "field", "raw_value", "standardized_value"],
        ),
    }
    text = brief(
        [
            state + " · " + message,
            "结果见 result.json、cleaning_audit_report.md、standardized_records.csv、change_and_review_log.csv、tool_trace.json、final_reply_brief.md。",
            *map(str, obj["uncertainty"]),
            draft,
        ]
    )
    return (
        dict(
            result=result,
            full_result=obj,
            partial_required=not ok,
            append=append,
            artifact_hashes={k: digest(v.encode()) for k, v in files.items()},
        ),
        files,
        text,
    )


def main():
    p = parser("output")
    p.add_argument("--append-missing-claims", action="store_true")
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    out = Path(inv["output"])
    require(not a.output or out == a.output, "output drift")
    m = load(w / "reconciled_cleaning.json")
    require(reconcile(w) == m, "reconcile drift")
    candidate, files, text = compile_case(w, m, a.append_missing_claims)
    write(w / "candidate.json", candidate)
    for k, v in files.items():
        write(out / k, v)
    for name in ("cleaning_snapshot.json", "repro_cleaning_audit.py"):
        write(out / name, readable(w / name).read_bytes())
    write(out / BRIEF, text)
    write(out / "result.json", with_status(candidate["result"], inv["schema"], False))
    trace(w, "contract_compiler", m, candidate)
    write(out / "tool_trace.json", lines(w / "tool_trace.jsonl"))
    print("candidate", m["core_sha256"])


if __name__ == "__main__":
    run(main)
