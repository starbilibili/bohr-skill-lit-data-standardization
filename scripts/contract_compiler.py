from cleaning_reconciler import *

BRIEF = "final_reply_brief.md"
COMP_BUDGET_BYTES = RESULT_MAX_BYTES - 400


def brief(items):
    # Legacy compatible helper retained without dump() calls.
    text = " ".join(x.strip() for x in items if str(x).strip())
    parts = re.findall(r"[^。!?\n]+[。!?]?|\S+", text)
    out = ""
    for part in parts:
        candidate = (out + " " + part).strip() if out else part
        if brief_fits(candidate):
            out = candidate
        else:
            break
    if not out:
        for ch in text:
            if brief_fits(out + ch):
                out += ch
            else:
                break
    return (out or "partial · 请查验结果。").strip() + "\n"


def render_brief(candidate, m, state):
    r = candidate["full_result"]
    cs = r.get("conservation_summary", {})
    findings = [
        "输入 "
        + str(cs.get("total_input_rows", 0))
        + " 行、输出 "
        + str(cs.get("total_output_rows", 0))
        + " 行、合并 "
        + str(cs.get("dedup_merged_rows", 0))
        + " 行、待复核 "
        + str(cs.get("total_review_items", 0))
        + " 项。",
    ]
    for cl in as_list(candidate["result"].get("claims"))[:3]:
        if isinstance(cl, dict) and cl.get("text"):
            findings.append("[" + str(cl.get("claim_id", "C")) + "] " + str(cl["text"]))
    gaps = list(as_list(candidate["result"].get("uncertainty")))
    next_cmd = (
        ""
        if state == "complete"
        else "python3 -B \"$S/scripts/skill_runner.py\" status --work \"$W\""
    )
    return compile_final_reply_brief(
        status=state,
        deliverables=[
            "result.json",
            "cleaning_audit_report.md",
            "standardized_records.csv",
            "change_and_review_log.csv",
            "tool_trace.json",
            "final_reply_brief.md",
        ],
        findings=findings,
        warnings_or_gaps=gaps,
        next_cmd=next_cmd,
        max_tokens=BRIEF_MAX_TOKENS,
        max_chars=BRIEF_MAX_CHARS,
    )


def csv_text(rows, columns):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for x in rows:
        row = {
            k: ("\x27" + str(v) if str(v).startswith(("=", "+", "-", "@")) else v)
            for k, v in x.items()
        }
        writer.writerow(row)
    return buf.getvalue()


def _render_stats_section(batch_statistics):
    rows = []
    for key, stats in sorted(as_dict(batch_statistics).items()):
        st = as_dict(stats)
        rows.append(
            [
                key,
                st.get("n", 0),
                st.get("mean"),
                st.get("median"),
                st.get("sd"),
                st.get("iqr"),
                st.get("min"),
                st.get("max"),
            ]
        )
    return md_table(["组别", "n", "mean", "median", "sd", "iqr", "min", "max"], rows)


def _render_dedup_section(decisions):
    rows = []
    for x in as_list(decisions):
        if x.get("decision") == "duplicate_extraction":
            rows.append(
                [
                    ", ".join(as_list(x.get("row_ids"))),
                    x.get("kept_row_id"),
                    x.get("decision"),
                    x.get("rule_id"),
                    x.get("reason") or "context_match",
                ]
            )
    return md_table(["row_ids", "kept_row_id", "decision", "rule_id", "reason"], rows)


def _render_review_section(queue):
    rows = []
    for x in as_list(queue):
        rows.append(
            [
                ", ".join(as_list(x.get("row_ids"))),
                x.get("reason"),
                x.get("rule_id"),
                x.get("review_note") or "",
            ]
        )
    return md_table(["row_ids", "reason", "rule_id", "review_note"], rows)


def _item_required_keys(schema, prop_name):
    req = set()
    for sp in property_specs(schema, prop_name):
        for grp in schema_choices(sp, schema):
            for s in grp:
                if isinstance(s, dict) and "items" in s:
                    item_sp = deref(s["items"], schema)
                    for igrp in schema_choices(item_sp, schema):
                        for ispec in igrp:
                            if isinstance(ispec, dict):
                                req.update(as_list(ispec.get("required")))
    return req


def _fits_budget(cand, schema, budget):
    return serialized_bytes(cand) + 2 <= budget


def _salience_order_records(recs, claims, queue):
    claim_rids = {rid for cl in as_list(claims) if isinstance(cl, dict) for rid in as_list(cl.get("row_ids"))}
    review_rids = {rid for q in as_list(queue) if isinstance(q, dict) for rid in as_list(q.get("row_ids"))}
    seen_buckets = set()
    cat_counts = Counter()
    scored = []
    for idx, rec in enumerate(recs):
        if not isinstance(rec, dict):
            scored.append((0, idx, rec))
            continue
        score = 0
        issues = set(as_list(rec.get("issues")))
        vs = str(rec.get("value_status") or "")
        fields = as_dict(rec.get("fields"))
        mat = str(fields.get("material") or "")
        raw_v = str(rec.get("raw_value") if rec.get("raw_value") is not None else "").strip()
        if "physical_out_of_bounds" in issues:
            cat_counts["oob"] += 1
            score += 25000 if cat_counts["oob"] <= 10 else 10000
        if "suspected_conflict" in issues:
            cat_counts["conflict"] += 1
            score += 22000 if cat_counts["conflict"] <= 10 else 9000
        if vs in (
            "unknown_unit",
            "unconvertible_missing_mw",
            "incompatible_dimension",
            "ppm_basis_required",
            "fraction_scale_required",
            "ambiguous_number_locale",
            "invalid_value",
        ) or any("unmapped" in s or "join" in s or "ambiguous" in s for s in issues):
            cat_counts["unit_err"] += 1
            score += 24000 if cat_counts["unit_err"] <= 10 else 8000
        if mat in ("Na", "Na+", "NaCl") or raw_v == "Na":
            cat_counts["na_prot"] += 1
            score += 26000 if cat_counts["na_prot"] <= 10 else 7000
        if vs in ("censored_nd_blod", "missing_value", "interval", "mean_plus_minus_error"):
            cat_counts["cens_int"] += 1
            score += 23000 if cat_counts["cens_int"] <= 10 else 6000
        if len(as_list(rec.get("merged_from_row_ids"))) > 1 or rec.get("joined_from_table_id") or rec.get("continuation_rule_id"):
            cat_counts["merged_join"] += 1
            score += 21000 if cat_counts["merged_join"] <= 10 else 5000
        rid = rec.get("row_id")
        if rid in review_rids:
            score += 2000
        if rid in claim_rids:
            score += 1000
        bucket = (rec.get("source_document_id"), fields.get("metric"), rec.get("disposition"), vs)
        if bucket not in seen_buckets:
            seen_buckets.add(bucket)
            score += 3000
        scored.append((score, idx, rec))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return scored


def _trim_record_fields(recs, req_keys, drop_raw=False):
    out = []
    for rec in recs:
        if not isinstance(rec, dict):
            out.append(rec)
            continue
        item = dict(rec)
        if "evidence_quote" in item and "evidence_quote" not in req_keys and isinstance(item["evidence_quote"], str) and len(item["evidence_quote"]) > 96:
            item["evidence_quote"] = item["evidence_quote"][:93] + "..."
        if "provenance_links" in item and "provenance_links" not in req_keys and isinstance(item["provenance_links"], list) and len(item["provenance_links"]) > 1:
            item["provenance_links"] = item["provenance_links"][:1]
        if drop_raw and "raw" in item and "raw" not in req_keys:
            item.pop("raw", None)
        if drop_raw and "metadata" in item and "metadata" not in req_keys:
            item.pop("metadata", None)
        out.append(item)
    return out


def _trim_change_items(items, req_keys, compact_details=True):
    out = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        d = dict(it)
        if compact_details and "details" in d and "details" not in req_keys and isinstance(d["details"], dict):
            d["details"] = {
                k: d["details"][k]
                for k in ("value_status", "rule_id", "standardized_value")
                if k in d["details"]
            }
        out.append(d)
    return out


def _select_salient_queue(queue, limit):
    if len(queue) <= limit:
        return list(queue)
    pri = {"suspected_conflict": 5, "physical_out_of_bounds": 4, "unconvertible_missing_mw": 3, "unknown_unit": 3, "censored_nd_blod": 2, "missing_value": 2}
    seen_sig = set()
    scored = []
    for idx, q in enumerate(queue):
        if not isinstance(q, dict):
            scored.append((0, idx, q))
            continue
        sig = (q.get("reason"), q.get("rule_id"))
        s = pri.get(q.get("reason"), 1) * 100 + (50 if sig not in seen_sig else 0)
        seen_sig.add(sig)
        scored.append((s, idx, q))
    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen_idx = sorted(t[1] for t in scored[:limit])
    return [queue[i] for i in chosen_idx]


def _select_salient_changes(items, kept_rids, limit):
    if len(items) <= limit:
        return list(items)
    seen_rules = set()
    scored = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            scored.append((0, idx, it))
            continue
        rule = it.get("rule_id")
        s = (100 if it.get("row_id") in kept_rids else 0) + (50 if rule not in seen_rules else 0)
        seen_rules.add(rule)
        scored.append((s, idx, it))
    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen_idx = sorted(t[1] for t in scored[:limit])
    return [items[i] for i in chosen_idx]


def _compress_result_to_budget(raw_result, schema, claims, queue, budget=COMP_BUDGET_BYTES):
    cand = copy.deepcopy(raw_result)
    rec_req = _item_required_keys(schema, "standardized_records")
    chg_req = _item_required_keys(schema, "row_change_log")

    # Tier-1a: trim verbose optional subfields
    if isinstance(cand.get("standardized_records"), list):
        cand["standardized_records"] = _trim_record_fields(cand["standardized_records"], rec_req, drop_raw=False)
    for ck in ("row_change_log", "change_records"):
        if isinstance(cand.get(ck), list):
            cand[ck] = _trim_change_items(cand[ck], chg_req, compact_details=True)
    if _fits_budget(cand, schema, budget):
        cand = prune_closed(cand, schema, schema)
        if _fits_budget(cand, schema, budget) and not validate_against_contract(cand, schema):
            return cand

    # Tier-1b: drop optional raw/metadata inside standardized_records
    if isinstance(cand.get("standardized_records"), list):
        cand["standardized_records"] = _trim_record_fields(cand["standardized_records"], rec_req, drop_raw=True)
    if isinstance(cand.get("dedup_and_merge_decisions"), list):
        dec_req = _item_required_keys(schema, "dedup_and_merge_decisions")
        if "conditions" not in dec_req:
            cand["dedup_and_merge_decisions"] = [
                {k: v for k, v in d.items() if k != "conditions"} if isinstance(d, dict) else d
                for d in cand["dedup_and_merge_decisions"]
            ]
    if _fits_budget(cand, schema, budget):
        cand = prune_closed(cand, schema, schema)
        if _fits_budget(cand, schema, budget) and not validate_against_contract(cand, schema):
            return cand

    # Tier-2: salience-preserving progressive budgeting of top-level arrays, never zeroing non-empty arrays
    scored_recs = _salience_order_records(as_list(cand.get("standardized_records")), claims, queue)
    orig_arrays = {k: list(v) for k, v in cand.items() if isinstance(v, list)}
    floors = {
        k: (min(len(v), max(schema_min_items(schema, k), 1)) if v else 0)
        for k, v in orig_arrays.items()
    }
    array_order = [
        "sources",
        "dedup_and_merge_decisions",
        "row_change_log",
        "change_records",
        "standardized_records",
        "conflict_and_review_queue",
        "human_review_queue",
        "unmapped_and_unknown_units",
        "conflict_records",
        "unmatched_join_rows",
        "advisory_issues",
        "limitations",
        "workflow_responses",
        "uncertainty",
    ]
    for k in sorted(orig_arrays):
        if k not in array_order and k != "claims":
            array_order.append(k)
    if "claims" in orig_arrays:
        array_order.append("claims")

    limits = {k: len(v) for k, v in orig_arrays.items()}

    def _materialize(prune=False):
        cur = dict(cand)
        if "standardized_records" in orig_arrays:
            lim_r = limits["standardized_records"]
            top_indices = sorted(t[1] for t in scored_recs[:lim_r])
            cur["standardized_records"] = [orig_arrays["standardized_records"][i] for i in top_indices]
        kept_rids = {
            x.get("row_id")
            for x in as_list(cur.get("standardized_records"))
            if isinstance(x, dict) and x.get("row_id")
        }
        for k in array_order:
            if k == "standardized_records" or k not in orig_arrays:
                continue
            lim = limits[k]
            arr = orig_arrays[k]
            if len(arr) <= lim:
                cur[k] = arr
            elif k in ("row_change_log", "change_records"):
                cur[k] = _select_salient_changes(arr, kept_rids, lim)
            elif k in ("human_review_queue", "conflict_and_review_queue", "conflict_records", "unmapped_and_unknown_units", "unmatched_join_rows"):
                cur[k] = _select_salient_queue(arr, lim)
            else:
                cur[k] = arr[:lim]
        return prune_closed(cur, schema, schema) if prune else cur

    cur = _materialize(prune=False)
    for _ in range(48):
        cur_bytes = serialized_bytes(cur)
        if cur_bytes + 2 <= budget:
            break
        aux_keys = [
            k for k in array_order
            if k not in ("standardized_records", "human_review_queue", "claims")
            and k in limits and limits[k] > floors[k]
        ]
        core_keys = [
            k for k in ("human_review_queue", "standardized_records")
            if k in limits and limits[k] > max(floors[k], 12)
        ]
        reducible = aux_keys or core_keys or [k for k in array_order if k in limits and limits[k] > floors[k]]
        if not reducible:
            break
        weights = {k: serialized_bytes(cur.get(k, [])) for k in reducible}
        reducible.sort(key=lambda k: weights[k], reverse=True)
        ratio = max(0.04, min(0.65, (budget * 0.85) / max(cur_bytes, 1)))
        changed = False
        for k in reducible[:4]:
            fl = floors[k]
            if limits[k] > fl:
                new_lim = max(fl, int(limits[k] * ratio))
                if new_lim == limits[k]:
                    new_lim = max(fl, limits[k] - 1)
                limits[k] = new_lim
                changed = True
        if not changed:
            break
        cur = _materialize(prune=False)

    cur = prune_closed(cur, schema, schema)
    if not _fits_budget(cur, schema, budget):
        for k in ("uncertainty", "limitations", "workflow_responses"):
            if isinstance(cur.get(k), list) and cur[k]:
                cur[k] = [str(x)[:160] if isinstance(x, str) else x for x in cur[k][: floors.get(k, 1)]]
        cur = prune_closed(cur, schema, schema)

    for k, arr in orig_arrays.items():
        if arr and k in cur and isinstance(cur[k], list) and not cur[k]:
            cur[k] = arr[: floors[k]]
    return cur


def compile_case(w, m, append=False, projection=None):
    inv = inventory(w)
    schema = inv["schema"]
    r = load(w / "cleaning_results.json")
    payload = dict(m["payload"])
    if isinstance(projection, dict) and projection:
        payload_cv = {**as_dict(payload.get("contract_values")), **projection}
        payload["contract_values"] = payload_cv
    ok = not m["partial_required"]
    b = r["conservation_summary"]
    message = (
        "清洗输入总行数 "
        + str(b["total_input_rows"])
        + "，输出总行数 "
        + str(b["total_output_rows"])
        + "，合并行数 "
        + str(b["dedup_merged_rows"])
        + "，待确认总数 "
        + str(b["total_review_items"])
        + "。"
    )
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
        **as_dict(payload.get("contract_values")),
        **r,
        "summary": summary,
        "case_id": inv["case_id"],
        "sources": sources,
        "change_records": r["row_change_log"],
        "uncertainty": as_list(payload.get("uncertainty")) + as_list(m.get("blocking_issues")),
        "limitations": as_list(payload.get("limitations")),
        "claims": claims,
        "workflow_responses": as_list(payload.get("workflow_responses")),
        "advisory_issues": inv["advisory_issues"],
        "core_sha256": m["core_sha256"],
    }
    raw_result = prune_closed(with_status(obj, schema, ok), schema, schema)
    full_bytes = serialized_bytes(raw_result) + 2
    result_compressed = False
    result_full_uncompressed = None
    if full_bytes > RESULT_MAX_BYTES:
        result = _compress_result_to_budget(raw_result, schema, claims, r["human_review_queue"])
        result_compressed = True
        result_full_uncompressed = raw_result
    else:
        result = raw_result
    comp_bytes = serialized_bytes(result)

    state = "complete" if ok else "partial"
    snippet_bullets = md_bullets(ln for ln in str(m.get("snippet", "")).splitlines() if ln.strip())
    claim_bullets = md_bullets(
        "[" + x["claim_id"] + "] " + x["text"] + " " + compact(x["row_ids"]) for x in claims
    )
    comp_note = (
        f"\n\n- 分层压缩：`result.json` 已由 {full_bytes} B 显著性保真压缩至 {comp_bytes} B（<= {RESULT_MAX_BYTES} B），全量无损结果已落盘 `_index/result_full.json`。"
        if result_compressed
        else ""
    )
    report = "\n\n".join(
        [
            "# 文献数据清洗审计 · " + state,
            "## 1 输入与范围\n" + message + "\n\n" + md_bullets(m["blocking_issues"]),
            "## 2 规则与关联\n" + draft,
            "## 3 数值与单位\n" + _render_stats_section(r["batch_statistics"]),
            "## 4 重复抽取\n" + _render_dedup_section(r["dedup_and_merge_decisions"]),
            "## 5 冲突与人工复核\n" + _render_review_section(r["human_review_queue"]),
            "## 6 行账与证据\n" + snippet_bullets + "\n\n" + claim_bullets,
            "## 7 局限与复算\n"
            + md_bullets(obj["uncertainty"] + obj["limitations"])
            + comp_note
            + "\n\n`python3 -B repro_cleaning_audit.py`\n"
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
    candidate_obj = dict(
        result=result,
        full_result=obj,
        partial_required=not ok,
        append=append,
        projection=projection or {},
        result_compressed=result_compressed,
        result_full_bytes=full_bytes,
        result_bytes=comp_bytes,
        artifact_hashes={k: digest(v.encode()) for k, v in files.items()},
    )
    if result_full_uncompressed is not None:
        candidate_obj["result_full_uncompressed"] = result_full_uncompressed
    text = render_brief(candidate_obj, m, state)
    return candidate_obj, files, text


def main():
    p = parser("output", "draft-report", "projection")
    p.add_argument("--append-missing-claims", action="store_true")
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    out = Path(inv["output"])
    require(not a.output or out == a.output, "output drift")
    if a.draft_report and Path(a.draft_report).is_file():
        dp = Path(a.draft_report)
        if dp.resolve() != (w / "draft.md").resolve():
            write(w / "draft.md", readable(dp).read_text("utf-8"))
    proj = load(a.projection) if a.projection and Path(a.projection).is_file() else {}
    m = load(w / "reconciled_cleaning.json")
    require(reconcile(w) == m, "reconcile drift")
    candidate, files, text = compile_case(w, m, a.append_missing_claims, projection=proj)
    write(w / "candidate.json", candidate)
    for k, v in files.items():
        write(out / k, v)
    for name in ("cleaning_snapshot.json", "repro_cleaning_audit.py"):
        write(out / name, readable(w / name).read_bytes())
    write(out / BRIEF, text)
    if candidate.get("result_compressed") and candidate.get("result_full_uncompressed") is not None:
        write(
            out / "_index" / "result_full.json",
            with_status(candidate["result_full_uncompressed"], inv["schema"], False),
        )
    write(out / "result.json", with_status(candidate["result"], inv["schema"], False))
    trace(w, "contract_compiler", m, candidate)
    write(out / "tool_trace.json", read_trace(w))
    print("candidate", m["core_sha256"])


if __name__ == "__main__":
    run(main)
