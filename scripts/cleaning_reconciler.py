from dedup_and_conflict_adjudicator import *
from lit_data_inventory import build, snapshot

TAG = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
P_VALUE = re.compile(
    r"(?<![A-Za-z_])(p(?:_raw|_adj(?:_holm|_fdr_bh)?)?)\s*=\s*"
    r"([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)",
    re.I,
)
_S18_YEAR_RANGE_RX = re.compile(r"(?i)(?<!\d)(?:19|20)\d{2}\s*(?:[-–—至]|vs\.?)\s*(?:19|20)\d{2}(?!\d)")
_S18_LIST_RX = re.compile(r"(?m)(?:^|(?<=[;；\s]))\d{1,3}[.)][ \t]+")
_S18_RATIO_RX = re.compile(r"(?<![A-Za-z0-9_])(?:OR|RR|HR|AUC)[ \t]+(?:\d+(?:\.\d+)?|\.\d+)(?![\d.])")
_S18_MODEL_RX = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]{2,}(?:(?:-[A-Za-z0-9]+)*-\d+[A-Za-z0-9_-]*|\d+[A-Za-z0-9_-]*)(?![A-Za-z0-9_])"
)
_S18_DURATION_RX = re.compile(
    r"(?i)\d+(?:\.\d+)?\s*(?:days?|mg/L|ug/mL|mmol/L|mg/g|g/L|weeks?|hours?|h|mins?|minutes?|secs?|seconds?|s|kg|degC|°C|K|天|小时|分钟)\b"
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

    row_scopes = {}
    for rec in as_list(counts.get("standardized_records")):
        rid = str(rec.get("row_id") or "")
        if not rid:
            continue
        rvals = defaultdict(set)
        for fk in (
            "standardized_value",
            "raw_value",
            "uncertainty_value",
            "detection_limit_value",
            "range_low",
            "range_high",
            "interval_midpoint",
        ):
            val = rec.get(fk)
            if val is not None and "," not in str(val) and re.fullmatch(NUM, str(val)):
                rvals[fk].add(D(str(val)))
        row_scopes[rid] = rvals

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
    scope_id_keys = sorted(set(local) | set(row_scopes), key=len, reverse=True)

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
            c = re.sub(r"(?<=\d)–(?=\d{2}–|\d{2}日)", "-", c)
            c = re.sub(TAX["citation_pattern"], " ", c, flags=re.I)
            for m in P_VALUE.finditer(c):
                if D(m[2]) not in pvals[m[1].lower()]:
                    errors.append(m[0])

            split_pat = (
                r"[,，](?=\s*(?:" + "|".join(re.escape(k) for k in scope_id_keys) + r")\b)"
                if scope_id_keys
                else None
            )
            c_id_hits = (
                [
                    k
                    for k in scope_id_keys
                    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", c)
                ]
                if scope_id_keys
                else []
            )
            sub_clauses = (
                re.split(split_pat, c)
                if split_pat and len(c_id_hits) > 1 and not re.search(r"\bvs\b|/|–|—", c, re.I)
                else [c]
            )
            for sub_c in sub_clauses:
                hits = [
                    k
                    for k in local
                    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", sub_c)
                ]
                rhits = [
                    k
                    for k in row_scopes
                    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", sub_c)
                ]
                aggregate = len(hits) > 1 or re.search(
                    r"合计|总计|汇总|比较|对比|\b(?:vs|combined|overall)\b",
                    sub_c[sub_c.rfind(hits[0]) :] if hits else sub_c,
                    re.I,
                )
                for m in re.finditer(
                    r"(?:合并(?:重复)?(?:抽取|记录)?|重复抽取|提取|抽取|共计?|合计|总计|输入|输出|extracted|total|(?<=[A-Za-z0-9_])\s*保留)\s*(\d+)\s*(?:行|条|rows?|records?)",
                    sub_c,
                    re.I,
                ):
                    prefix_c = sub_c[: m.start()]
                    hits_before = [
                        k
                        for k in local
                        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(k) + r"(?![A-Za-z0-9_])", prefix_c)
                    ]
                    if m[0].startswith(("合并", "重复抽取")):
                        allowed = {totals.get("dedup_merged_rows")}
                    elif m[0].startswith("输出") and not hits_before:
                        allowed = {totals.get("total_output_rows")}
                    elif m[0].startswith("输入") and not hits_before:
                        allowed = {totals.get("total_input_rows")}
                    elif len(hits) == 1 and not aggregate:
                        allowed = {local[hits[0]]}
                    else:
                        allowed = {totals.get("total_input_rows"), totals.get("total_output_rows")}
                        if not hits:
                            if m[0].startswith(("提取", "抽取")):
                                allowed = {totals.get("total_input_rows")}
                        if len(hits) > 1:
                            allowed.add(sum(local[k] for k in hits))
                    if re.search(r"\b(?:T\d+|DOC_\w+|RULE-\w+)\b", sub_c) and not hits:
                        allowed = set()
                    if int(m[1]) not in allowed:
                        errors.append(m[0])

                stripped = sub_c
                for pat in TAX["STRIP_PATTERNS"]:
                    stripped = re.sub(pat, " ", stripped, flags=re.I | re.M)
                for rx in (_S18_YEAR_RANGE_RX, _S18_LIST_RX, _S18_RATIO_RX, _S18_DURATION_RX, _S18_MODEL_RX):
                    stripped = rx.sub(" ", stripped)

                for m in re.finditer(
                    r"(?<![A-Za-z_])(standardized_value|raw_value|range_low|range_high|uncertainty_value|detection_limit_value|interval_midpoint|mean|median|n)\s*=\s*("
                    + NUM
                    + ")",
                    stripped,
                    re.I,
                ):
                    k = m[1].lower()
                    if k == "min" and re.search(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?\s+$", stripped[: m.start()]):
                        continue
                    if k == "n":
                        values = (
                            {local[hits[0]]}
                            if len(hits) == 1 and not aggregate
                            else pvals[k] | {totals.get("total_input_rows")}
                        )
                    elif len(rhits) == 1 and k in row_scopes[rhits[0]]:
                        values = row_scopes[rhits[0]][k]
                    else:
                        values = pvals[k]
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
        t for t in read_trace(w) if t["tool"] == "dedup_and_conflict_adjudicator"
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
    cp = chunks_path(w, write_mode=False)
    require(digest(lines(cp)) == inv["blocks_sha256"], "evidence drift")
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


def reconcile_with_accumulator(w, acc=None):
    local_acc = acc if acc is not None else ErrorAccumulator("reconcile")
    inv = inventory(w)
    r, rows = recompute(w)
    metrics = {**r, **r["conservation_summary"], "scopes": scopes(r, rows)}
    payload_path = w / "cleaning_payload.json"
    if not payload_path.is_file():
        local_acc.add("PAYLOAD_MISSING", "Missing $W/cleaning_payload.json", path="$")
        if acc is None:
            require(False, "; ".join(local_acc.blocking_issues(limit=5)))
        return None
    payload = load(payload_path)
    for k in ("workflow_responses", "limitations", "contract_values"):
        if not payload.get(k):
            payload[k] = {} if k == "contract_values" else []
    if not rows:
        payload.update(claims=[], uncertainty=payload.get("uncertainty") or ["No usable rows"])
    else:
        validate_against_contract(payload, load(ROOT / "schemas/cleaning_payload.schema.json"), accumulator=local_acc)
    claims = as_list(payload.get("claims"))
    ids = {x["claim_id"] for x in claims if isinstance(x, dict) and x.get("claim_id")}
    if rows and (len(ids) != len(claims) or not (set(RULES["claims_categories"]) <= {x.get("category") for x in claims if isinstance(x, dict)})):
        local_acc.add(
            "CLAIM_COVERAGE",
            "claim coverage incomplete or duplicate claim_id",
            path="$.claims",
            fix_hint="Cover all 6 claims_categories with unique claim_id C1..C6.",
        )
    valid_rids = {row["row_id"] for row in rows}
    cp = chunks_path(w, write_mode=False)
    chunk_index = {}
    if cp.is_file():
        for ch in lines(cp):
            for key_name in ("anchor", "evidence_anchor"):
                k = ch.get(key_name)
                if k:
                    chunk_index[k] = ch
    for idx, x in enumerate(claims):
        if not isinstance(x, dict):
            continue
        if not re.fullmatch(r"C[1-9]\d*", str(x.get("claim_id", ""))):
            local_acc.add("INVALID_CLAIM_ID", "invalid claim label", path=f"$.claims[{idx}].claim_id")
        if not (set(as_list(x.get("row_ids"))) <= valid_rids):
            local_acc.add("UNKNOWN_CLAIM_SOURCE", "unknown claim source", path=f"$.claims[{idx}].row_ids")
        if x.get("evidence_anchor") or x.get("anchor") or x.get("anchors") or x.get("anchor_quotes") or x.get("sources"):
            for ce in cite_errors(x, chunk_index):
                local_acc.add("CLAIM_CITATION", ce, path=f"$.claims[{idx}]")

    for idx, wr in enumerate(as_list(payload.get("workflow_responses"))):
        if isinstance(wr, dict) and (wr.get("evidence_anchor") or wr.get("anchor") or wr.get("anchors") or wr.get("anchor_quotes") or wr.get("sources")):
            for ce in cite_errors(wr, chunk_index):
                local_acc.add("WORKFLOW_CITATION", ce, path=f"$.workflow_responses[{idx}]")

    draft_path = w / "draft.md"
    if not draft_path.is_file():
        local_acc.add("DRAFT_MISSING", "Missing $W/draft.md", path="$.draft")
        draft = ""
    else:
        draft = readable(draft_path).read_text("utf8")
        if rows and not (set(re.findall(r"\[(C\d+)\]", draft)) <= ids | {"C1", "C13"}):
            local_acc.add("UNKNOWN_CLAIM_CITATION", "unknown claim citation", path="$.draft")

    snippet = "\n".join(f"{k}={v}" for k, v in r["conservation_summary"].items())
    if not local_acc.has_errors:
        payload = template_backfill(payload, metrics)
        draft = template_backfill(draft, metrics)
        num_errs = verify_cleaning_numbers(
            [payload, draft, snippet], metrics, [x["evidence_quote"] for x in r["standardized_records"]]
        )
        for ne in num_errs[:10]:
            local_acc.add("NUMERIC_MISMATCH", ne, path="$.claims")
        oc_errs = overclaim_scan([payload, draft])
        for oe in oc_errs[:10]:
            local_acc.add("OVERCLAIM", str(oe), path="$.claims")

    if acc is None and local_acc.has_errors:
        require(False, "; ".join(local_acc.blocking_issues(limit=5)))
    if local_acc.has_errors:
        return None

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


def reconcile(w):
    return reconcile_with_accumulator(w, acc=None)


def main():
    a = parser().parse_args()
    w = a.work
    acc = ErrorAccumulator("reconcile")
    try:
        v = reconcile_with_accumulator(w, acc=acc)
    except Exception as exc:
        acc.add("RECONCILE_EXCEPTION", str(exc)[:300], path="$")
        v = None
    if acc.has_errors or v is None:
        write_json(w / "reconcile_errors.json", acc.to_dict())
        raise AccumulatedValidationError(acc)
    write(w / "verified_cleaning_snippet.md", v["snippet"])
    publish(w, "reconciled_cleaning.json", v, v["core_sha256"])


if __name__ == "__main__":
    run(main)
