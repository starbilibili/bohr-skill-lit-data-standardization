from dedup_and_conflict_adjudicator import *
from lit_data_inventory import build, snapshot

TAG = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
P_VALUE = re.compile(
    r"(?<![A-Za-z_])(p(?:_raw|_adj(?:_holm|_fdr_bh)?)?)\s*=\s*"
    r"([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)", re.I
)


def template_backfill(v, metrics):
    def lookup(key):
        x = metrics
        for k in key.split("."):
            x = x[int(k)] if isinstance(x, list) else x[k]
        return x

    if isinstance(v, str):
        m = TAG.fullmatch(v)
        return lookup(m[1]) if m else TAG.sub(lambda m: str(lookup(m[1])), v)
    if isinstance(v, list):
        return [template_backfill(x, metrics) for x in v]
    if isinstance(v, dict):
        return {k: template_backfill(x, metrics) for k, x in v.items()}
    return v


def scopes(result, rows):
    ids = defaultdict(set)
    for r in rows:
        for k in ("source_document_id", "table_id"):
            if r.get(k):
                ids[str(r[k])].add(r["row_id"])
    for r in result["row_change_log"]:
        ids[r["rule_id"]].add(r["row_id"])
    return {k: len(v) for k, v in ids.items()}


def numbers(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k not in TAX["skip"]:
                if (
                    isinstance(v, (int, float, str))
                    and "," not in str(v)
                    and re.fullmatch(NUM, str(v))
                ):
                    yield k, D(str(v))
                else:
                    yield from numbers(v)
    if isinstance(obj, list):
        for x in obj:
            yield from numbers(x)


def verify_cleaning_numbers(text, counts, quotes=(), verified=()):
    errors = []
    totals = counts.get("conservation_summary", counts)
    local = dict(counts.get("scopes", {}))
    for k in ("doc_counts", "table_counts", "rule_counts", "document_counts"):
        local.update(as_dict(counts.get(k)))
    for k in TAX["LOCAL_SUBJECT_PREFIXES"]:
        if k in counts:
            local[k] = counts[k]
    pvals = defaultdict(set)
    for key, v in numbers(counts):
        pvals[key].add(v)
    pvals["p"].update(*(pvals[k] for k in ("p_raw", "p_adj", "p_adj_holm", "p_adj_fdr_bh")))
    slots = {
        "清洗输入总行数|输入总行数|总输入行数|输入行数": "total_input_rows",
        "输出总行数|输出行数": "total_output_rows",
        "合并行数": "dedup_merged_rows",
        "待确认总数": "total_review_items",
    }
    slots.update({re.escape(k): k for k in totals if isinstance(totals[k], int)})
    for s in prose(text):
        for q in quotes:
            if len(q) > 3 and not q.isdigit():
                s = s.replace(q, " ")
        s = TAG.sub(" ", s)
        for label, key in slots.items():
            for m in re.finditer("(?:" + label + r")\s*[=:：为]?\s*(\d+)", s, re.I):
                if int(m[1]) != totals.get(key):
                    errors.append(m[0])
        for c in clauses(re.sub(r"(?<=[IVX\d])-(?=[IVX\d])", "–", s)):
            hits = [
                k
                for k in local
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", c)
            ]
            aggregate = len(hits) > 1 or re.search(
                r"合计|总计|汇总|比较|对比|\b(?:vs|combined|overall)\b",
                c[c.rfind(hits[0]) :] if hits else c,
                re.I,
            )
            for m in re.finditer(
                r"(?:提取|抽取|共计?|合计|总计|输入|输出|合并|extracted|total|(?<=[A-Za-z0-9_])\s*保留)\s*(\d+)\s*(?:行|条|rows?|records?)",
                c,
                re.I,
            ):
                allowed = (
                    {local[hits[0]]}
                    if len(hits) == 1 and not aggregate
                    else {totals.get("total_input_rows"), totals.get("total_output_rows")}
                )
                if not hits:
                    if m[0].startswith("合并"):
                        allowed = {totals.get("dedup_merged_rows")}
                    elif m[0].startswith("输出"):
                        allowed = {totals.get("total_output_rows")}
                    elif m[0].startswith(("输入", "提取", "抽取")):
                        allowed = {totals.get("total_input_rows")}
                if len(hits) > 1:
                    allowed.add(sum(local[k] for k in hits))
                if re.search(r"\b(?:T\d+|DOC_\w+|RULE-\w+)\b", c) and not hits:
                    allowed = set()
                if int(m[1]) not in allowed:
                    errors.append(m[0])
            c = re.sub(r"(?<=\d)–(?=\d{2}–|\d{2}日)", "-", c)
            # Check decimals before stripping years (e.g. the digits in p=0.2024).
            c = re.sub(TAX["citation_pattern"], " ", c, flags=re.I)
            for m in P_VALUE.finditer(c):
                if D(m[2]) not in pvals[m[1].lower()]:
                    errors.append(m[0])
            for pat in TAX["STRIP_PATTERNS"]:
                c = re.sub(pat, " ", c, flags=re.I | re.M)
            for m in re.finditer(
                r"(?<![A-Za-z_])(standardized_value|range_low|range_high|uncertainty_value|n)\s*=\s*("
                + NUM
                + ")",
                c,
                re.I,
            ):
                k = m[1].lower()
                values = pvals[k]
                if k == "n":
                    values = (
                        {local[hits[0]]}
                        if len(hits) == 1 and not aggregate
                        else values | {totals.get("total_input_rows")}
                    )
                if not any(v is not None and abs(D(m[2]) - v) <= D("1e-12") for v in values):
                    errors.append(m[0])
    return errors


def recompute(w):
    inv = inventory(w)
    snap = load(w / "cleaning_snapshot.json")
    lock = load(w / "cleaning_plan_lock.json")
    require(lock["inventory_hash"] == inventory_hash(inv), "inventory drift")
    require(snap["assets"] == strip_private_raw_fields(inv["assets"]), "snapshot source drift")
    require(
        portable(snap) == readable(w / "repro_cleaning_audit.py").read_text("utf8"),
        "snapshot replay drift",
    )
    stages = [
        t for t in lines(w / "tool_trace.jsonl") if t["tool"] == "dedup_and_conflict_adjudicator"
    ]
    require(stages and stages[-1]["input_sha256"] == digest(snap), "rollback lock drift")
    require(
        lock["settings"] == settings(lock["plan"], inv["rules"]) == snap["settings"], "rule drift"
    )
    rows = load(w / "raw_records_index.json")
    require(
        digest(rows) == inv["rows_sha256"] and strip_private_raw_fields(rows) == snap["rows"],
        "source drift",
    )
    require(digest(lines(w / "paragraph_chunks.jsonl")) == inv["blocks_sha256"], "evidence drift")
    aligned = align(rows, lock["settings"])
    require(aligned == load(w / "aligned_tables.json"), "aligned table drift")
    expected = standardize(aligned, lock["settings"])
    require(expected == load(w / "standardized_values.json"), "unit recalculation mismatch")
    result = load(w / "cleaning_results.json")
    fresh = compute(snap)
    require(
        set(result) <= set(fresh) | {"rollback_verify", "scipy_crosscheck_max_diff"},
        "unverified cleaning metrics",
    )
    for k, v in fresh.items():
        require(digest(v) == digest(result[k]), "audit mismatch " + k)
    require(fingerprint(fresh) == snap["core_sha256"], "fingerprint mismatch")
    verify_ledger(
        result["conservation_summary"],
        result["standardized_records"],
        result["row_change_log"],
        result["human_review_queue"],
    )
    return result, rows


def reconcile(w):
    inv = inventory(w)
    r, rows = recompute(w)
    metrics = {**r, **r["conservation_summary"], "scopes": scopes(r, rows)}
    payload = load(w / "cleaning_payload.json")
    for k in ("workflow_responses", "limitations", "contract_values"):
        if not payload.get(k):
            payload[k] = {} if k == "contract_values" else []
    if not rows:
        payload.update(claims=[], uncertainty=payload.get("uncertainty") or ["No usable rows"])
    else:
        check_schema(payload, "cleaning_payload")
    claims = payload["claims"]
    ids = {x["claim_id"] for x in claims}
    require(
        not rows
        or len(ids) == len(claims)
        and set(RULES["claims_categories"]) <= {x["category"] for x in claims},
        "claim coverage",
    )
    for x in claims:
        require(re.fullmatch(r"C[1-9]\d*", x["claim_id"]), "invalid claim label")
        require(set(x["row_ids"]) <= {r["row_id"] for r in rows}, "unknown claim source")
    draft = readable(w / "draft.md").read_text("utf8")
    require(
        not rows or set(re.findall(r"\[(C\d+)\]", draft)) <= ids | {"C1", "C13"},
        "unknown claim citation",
    )
    snippet = "\n".join(f"{k}={v}" for k, v in r["conservation_summary"].items())
    payload = template_backfill(payload, metrics)
    draft = template_backfill(draft, metrics)
    problems = verify_cleaning_numbers(
        [payload, draft, snippet], metrics, [x["evidence_quote"] for x in r["standardized_records"]]
    ) + overclaim_scan([payload, draft])
    require(not problems, str(problems[:5]))
    blocking = [a["path"] for a in inv["faults"]]
    if not rows or any("no_value_mapping" in x["issues"] for x in r["standardized_records"]):
        blocking.append("incomplete mapping")
    return dict(
        payload=payload,
        draft=draft,
        snippet=snippet,
        blocking_issues=blocking,
        partial_required=bool(blocking),
        core_sha256=fingerprint(r),
    )


def main():
    a = parser().parse_args()
    w = a.work
    v = reconcile(w)
    write(w / "verified_cleaning_snippet.md", v["snippet"])
    publish(w, "reconciled_cleaning.json", v, v["core_sha256"])


if __name__ == "__main__":
    run(main)
