from schema_entity_and_table_cleaner import *
from value_locale_and_unit_standardizer import *

# BEGIN PORTABLE
CORE = "standardized_records row_change_log dedup_and_merge_decisions unmapped_and_unknown_units conflict_and_review_queue conservation_summary".split()


def fingerprint(result):
    return digest({k: result[k] for k in CORE})


def context(r, c):
    f = r["fields"]
    ctx = {}
    for k in set(RULES["context_dedup_keys"] + c["context_dedup_keys"]):
        v = f.get(k)
        if v in (None, ""):
            continue
        if k in ("pH", "catalyst_loading", "initial_conc", "temperature", "time"):
            target = dict(
                pH="1", catalyst_loading="g/L", initial_conc="g/L", temperature="K", time="s"
            )[k]
            z = parse_value(v, "1" if k == "pH" else "", target, r["number_locale"], {}, c)
            if z["standardized_value"] is not None:
                v = str(D(z["standardized_value"]).normalize()) + " " + target
        ctx[k] = v
    return ctx


def bounded(r, c):
    f = r["fields"]
    metric = f.get("metric")
    ctx = r["context_signature"]
    for k in ("pH", "temperature", "initial_conc", "catalyst_loading"):
        if k in ctx and re.fullmatch(NUM + " (?:1|K|g/L)", str(ctx[k])):
            x = D(ctx[k].split()[0])
            if x < 0 or k == "pH" and x > 14 or k == "temperature" and x == 0:
                return False
    for name in ("standardized_value", "range_low", "range_high"):
        if r.get(name) is None:
            continue
        v = D(r[name])
        u = r["target_unit"]
        if u == "fraction":
            v *= 100
        if u == "degC" and not truth(f.get("delta")):
            v += D("273.15")
        if u in ("degC", "K") and not truth(f.get("delta")) and v <= 0:
            return False
        lo, hi = c["physical_bounds"].get(metric, [None, None])
        if lo is not None and v < D(str(lo)) or hi is not None and v > D(str(hi)):
            return False
    return True


def ledger(rows, records, log, decisions, queue):
    counts = Counter(r["disposition"] for r in rows)
    pairs = Counter(d["decision"] for d in decisions)
    cells = sum(len(r["raw"]) for r in rows)
    unmapped = sum(len(r["unmapped_fields"]) for r in rows)
    unchanged = sum(
        len(set(r["raw"]) - set(r["changes"]) - set(r["unmapped_fields"])) for r in rows
    )
    vals = Counter(r["value_status"] for r in rows if "value_key" in r)
    bad = sum(
        v
        for k, v in vals.items()
        if k
        not in (
            "missing_value",
            "censored_nd_blod",
            "interval",
            "mean_plus_minus_error",
            "exact_unit_converted",
        )
    )
    q = Counter(x["bucket"] for x in queue)
    b = dict(
        total_input_rows=len(rows),
        clean_kept_rows=counts["kept"],
        dedup_merged_rows=counts["merged"],
        censored_or_missing_retained_rows=counts["retained"],
        quarantined_conflict_or_unconvertible_rows=counts["quarantined"],
        total_output_rows=len(records),
        total_input_cells=cells,
        unchanged_cells=unchanged,
        rule_transformed_cells=len(log),
        unmapped_or_ambiguous_cells=unmapped,
        total_value_cells=sum(vals.values()),
        exact_unit_converted_count=vals["exact_unit_converted"],
        interval_or_error_parsed_count=vals["interval"] + vals["mean_plus_minus_error"],
        nd_blod_censored_count=vals["censored_nd_blod"],
        unconvertible_or_unknown_unit_count=bad,
        missing_value_count=vals["missing_value"],
        zero_imputed_on_missing_or_unknown=sum(
            r.get("standardized_value") is not None
            for r in rows
            if r["value_status"] not in ("exact_unit_converted", "mean_plus_minus_error")
        ),
        unit_recalculation_mismatches_count=0,
        total_candidate_dup_pairs=len(decisions),
        merged_duplicate_pairs_count=pairs["duplicate_extraction"],
        distinct_experiment_blocked_count=pairs["distinct_experiment_or_replicate"],
        ambiguous_dup_review_count=pairs["ambiguous_duplicate_context"],
        total_review_items=len(queue),
    )
    for k in (
        "unknown_unit_review_count",
        "unmapped_field_review_count",
        "ambiguous_locale_review_count",
        "suspected_conflict_review_count",
        "physical_out_of_bounds_count",
    ):
        b[k] = q[k]
    verify_ledger(b, records, log, queue)
    return b


def verify_ledger(b, records, log, queue):
    def total(keys):
        return sum(b[k] for k in keys.split())

    require(
        b["total_input_rows"]
        == len(records) + b["dedup_merged_rows"]
        == total(
            "clean_kept_rows dedup_merged_rows censored_or_missing_retained_rows quarantined_conflict_or_unconvertible_rows"
        ),
        "row conservation",
    )
    require(
        b["total_input_cells"]
        == total("unchanged_cells rule_transformed_cells unmapped_or_ambiguous_cells")
        and len(log) == b["rule_transformed_cells"],
        "cell conservation",
    )
    require(
        b["total_value_cells"]
        == total(
            "exact_unit_converted_count interval_or_error_parsed_count nd_blod_censored_count unconvertible_or_unknown_unit_count missing_value_count"
        )
        and not total("zero_imputed_on_missing_or_unknown unit_recalculation_mismatches_count"),
        "value conservation",
    )
    require(
        b["total_candidate_dup_pairs"]
        == total(
            "merged_duplicate_pairs_count distinct_experiment_blocked_count ambiguous_dup_review_count"
        )
        and len(queue)
        == total(
            "unknown_unit_review_count unmapped_field_review_count ambiguous_locale_review_count suspected_conflict_review_count ambiguous_dup_review_count physical_out_of_bounds_count"
        ),
        "pair/review conservation",
    )


def adjudicate(rows, c, overlay=None):
    rows, c, overlay = copy.deepcopy((rows, c, overlay or {}))
    groups = defaultdict(list)
    log = []
    queue = []
    decisions = []
    conflicts = []
    merged = {}
    stats = defaultdict(list)

    def flag(kind, rs, rule, bucket="unmapped_field_review_count"):
        item = dict(
            reason=kind,
            rule_id=rule,
            bucket=bucket,
            row_ids=[x["row_id"] for x in rs],
            sources=[x["evidence_anchor"] for x in rs],
            conditions=[x["context_signature"] for x in rs],
            raw_units=[x.get("raw_unit") for x in rs],
            values=[x.get("standardized_value") for x in rs],
        )
        queue.append(item)
        if kind in ("suspected_conflict", "physical_out_of_bounds"):
            conflicts.append(item)
            for x in rs:
                x["issues"].append(kind)

    for r in rows:
        f = r["fields"]
        r["context_signature"] = context(r, c)
        r["merged_from_row_ids"] = [r["row_id"]]
        for k, (key, val, rule) in sorted(r["changes"].items()):
            log.append(
                dict(
                    **r["evidence_anchor"],
                    field=k,
                    canonical_field=key,
                    raw_value=r["raw"][k],
                    standardized_value=val.get("standardized_value")
                    if k == r.get("value_key")
                    else val,
                    details=val,
                    rule_id=rule,
                )
            )
        for issue in r["issues"]:
            bucket = "unmapped_field_review_count"
            if issue == "ambiguous_number_locale":
                bucket = "ambiguous_locale_review_count"
            elif issue == r["value_status"]:
                bucket = "unknown_unit_review_count"
            flag(
                issue,
                [r],
                r.get("rule_id", "RULE-F07")
                if issue == r["value_status"]
                else "RULE-F05"
                if "join" in issue
                else "RULE-E06"
                if "species" in issue or "entity" in issue
                else "RULE-F07",
                bucket,
            )
        if not bounded(r, c):
            flag("physical_out_of_bounds", [r], "RULE-C02", "physical_out_of_bounds_count")
        if "value_key" in r:
            groups[
                dump(
                    [
                        f.get("material") or f.get("species") or f.get("sample_id"),
                        f.get("metric"),
                        r["target_unit"],
                    ]
                )
            ].append(r)
    for group in groups.values():
        group.sort(
            key=lambda r: bool(r["fields"].get("duplicate_of") or r.get("continuation_rule_id"))
        )
        for a, b in itertools.combinations(group, 2):
            f, g = a["fields"], b["fields"]
            x, y = a["context_signature"], b["context_signature"]
            left, right = a["row_id"], b["row_id"]
            identity = all(
                a.get(k, f.get(k)) == b.get(k, g.get(k))
                for k in set(
                    RULES["identity_keys"]
                    + c["identity_keys"]
                    + ["species", "material", "source_location", "source_row_id"]
                )
            )
            comparable = (
                x == y
                and bool(x)
                and bool(f.get("material") or f.get("species") or f.get("sample_id"))
                and bool(f.get("metric"))
                and f.get("species") == g.get("species")
            )
            comparable = comparable and all(k in x for k in (c.get("required_conditions") or []))
            if not all(
                k in RULES["identity_keys"] or f.get(k) == g.get(k)
                for k in ("stage", "paragraph_context", "source_context", "operator", "delta")
            ):
                identity = False
            explicit = (
                g.get("duplicate_of") == left
                or f.get("duplicate_of") == right
                or any(
                    truth(h.get(k))
                    for h in (f, g)
                    for k in ("duplicate_extraction", "is_duplicate")
                )
                or any(
                    f.get(k) and f.get(k) == g.get(k)
                    for k in ("duplicate_group_id", "duplicate_group")
                )
            )
            continued = (
                a["table_id"] != b["table_id"]
                and a["logical_table_id"] == b["logical_table_id"]
                and (a.get("continuation_rule_id") or b.get("continuation_rule_id"))
            )
            tol = min(D("1e-4"), D(str(c["duplicate_tolerance"])))
            values = [r.get("standardized_value") for r in (a, b)]
            same = False
            if None not in values:
                u, v = map(D, values)
                diff = abs(u - v)
                same = (
                    diff <= tol
                    and a.get("uncertainty_basis") == b.get("uncertainty_basis")
                    and D(a.get("uncertainty_value", "-1")) == D(b.get("uncertainty_value", "-1"))
                )
                opposite = {f.get("trend"), g.get("trend")} in (
                    {"up", "down"},
                    {"increase", "decrease"},
                )
                if (
                    comparable
                    and left not in merged
                    and right not in merged
                    and (opposite or diff > max(abs(u), abs(v)) * D(str(c["conflict_threshold"])))
                ):
                    flag(
                        "suspected_conflict",
                        [a, b],
                        "RULE-C03" if opposite else "RULE-C01",
                        "suspected_conflict_review_count",
                    )
            choice = "distinct_experiment_or_replicate"
            reason = "context_or_replicate_mismatch"
            rule = "RULE-D02"
            if (
                identity
                and not any(x[k] != y[k] for k in x.keys() & y.keys())
                and right not in merged
                and left not in merged
            ):
                if (
                    comparable
                    and same
                    and (explicit or continued)
                    and (not g.get("duplicate_of") or g["duplicate_of"] == left)
                    and (not f.get("duplicate_of") or f["duplicate_of"] == right)
                    and not any(set(r["issues"]) - {"suspected_conflict"} for r in (a, b))
                ):
                    choice = "duplicate_extraction"
                    reason = "verified_repeat"
                    rule = "RULE-D01"
                    merged[right] = left
                    a["merged_from_row_ids"].append(right)
                    a["provenance_links"].extend(
                        x for x in b["provenance_links"] if x not in a["provenance_links"]
                    )
                elif not comparable or explicit or (same and not continued):
                    choice = "ambiguous_duplicate_context"
                    reason = "insufficient_or_inconsistent_evidence"
                    rule = "RULE-D03"
                    flag(choice, [a, b], rule, "ambiguous_dup_review_count")
                else:
                    reason = "independent_observation"
            decisions.append(
                dict(
                    row_ids=[left, right],
                    decision=choice,
                    merge_blocked_reason=None if rule == "RULE-D01" else reason,
                    rule_id=rule,
                    conditions=[x, y],
                )
            )
    records = []
    for r in rows:
        rid = r["row_id"]
        r["disposition"] = (
            "merged"
            if rid in merged
            else "retained"
            if set(r["issues"]) in ({"missing_value"}, {"censored_nd_blod"})
            else "quarantined"
            if r["issues"]
            else "kept"
        )
        if rid not in merged:
            records.append({k: v for k, v in r.items() if k not in ("changes", "metadata")})
            if r["disposition"] == "kept" and r["standardized_value"] is not None:
                stats[dump([r["fields"].get("metric"), r["target_unit"]])].append(
                    D(r["standardized_value"])
                )
    review = overlay.get("reviews", [])
    for item in review:
        hits = [
            q for q in queue if item["row_id"] in q["row_ids"] and item["reason"] == q["reason"]
        ]
        require(hits and item.get("note"), "unmatched review")
        for q in hits:
            q["review_note"] = item["note"]
    summaries = {}
    for key, vs in stats.items():
        avg = sum(vs) / len(vs)
        qt = statistics.quantiles(vs, method="inclusive") if len(vs) > 1 else None
        summaries[key] = dict(
            n=len(vs),
            mean=str(avg),
            median=str(statistics.median(vs)),
            sd=str(statistics.stdev(vs)) if qt else None,
            iqr=str(qt[2] - qt[0]) if qt else None,
            heterogeneity_range=str(max(vs) - min(vs)),
        )
    return dict(
        standardized_records=records,
        row_change_log=log,
        dedup_and_merge_decisions=decisions,
        unmapped_and_unknown_units=[
            q
            for q in queue
            if q["bucket"] in ("unknown_unit_review_count", "unmapped_field_review_count")
        ],
        conflict_and_review_queue=queue,
        human_review_queue=queue,
        conflict_records=conflicts,
        unmatched_join_rows=[q for q in queue if "join" in q["reason"]],
        conservation_summary=ledger(rows, records, log, decisions, queue),
        batch_statistics=summaries,
    )


def compute(snapshot):
    snap = strip_private_raw_fields(copy.deepcopy(snapshot))
    c = snap["settings"]
    return adjudicate(standardize(align(snap["rows"], c), c), c, snap["overlay"])


# END PORTABLE


def portable(snap):
    source = """import unicodedata,re,json,hashlib,copy,itertools,statistics,math
from collections import Counter,defaultdict
from decimal import Decimal,DecimalException,getcontext
from pathlib import Path
getcontext().prec=28
"""
    base = (ROOT / "scripts/common.py").read_text()
    source += base[base.index("def as_dict(") : base.index("def now(")]
    source += base[base.index("def normalize(") : base.index("def compact(")]
    source += "RULES=" + repr(RULES) + "\n"
    for file in (
        "common",
        "schema_entity_and_table_cleaner",
        "value_locale_and_unit_standardizer",
        "dedup_and_conflict_adjudicator",
    ):
        source += (
            (ROOT / "scripts" / (file + ".py"))
            .read_text()
            .split("# BEGIN PORTABLE", 1)[1]
            .split("# END PORTABLE", 1)[0]
        )
    return (
        source
        + """
# Rebuild with python3 -B "$S"/scripts/lit_data_inventory.py --input "$I" --work "$W" --output "$O"
snapshot=json.loads(Path(__file__).with_name("cleaning_snapshot.json").read_text("utf8"))
require(digest(snapshot)==%r,"snapshot drift")
got=fingerprint(compute(snapshot))
require(got==snapshot["core_sha256"],"replay mismatch")
print("OK",got)
"""
        % digest(snap)
    )


def rollback_verify(snapshot):
    before = copy.deepcopy(snapshot)
    trial = copy.deepcopy(before)
    compute(trial)
    require(
        before == snapshot and fingerprint(compute(before)) == before["core_sha256"],
        "rollback failed",
    )
    return 1.0


def main():
    a = parser("review-overlay")
    a.add_argument("--rollback-verify", action="store_true")
    a = a.parse_args()
    w = a.work
    inv = inventory(w)
    lock = copy.deepcopy(load(w / "cleaning_plan_lock.json"))
    snap = strip_private_raw_fields(
        dict(
            rows=load(w / "raw_records_index.json"),
            settings=lock["settings"],
            overlay=copy.deepcopy(load(a.review_overlay)) if a.review_overlay else {},
            assets=copy.deepcopy(inv["assets"]),
        )
    )
    expected = standardize(align(snap["rows"], snap["settings"]), snap["settings"])
    require(
        expected == strip_private_raw_fields(load(w / "standardized_values.json")), "value drift"
    )
    result = compute(snap)
    snap["core_sha256"] = fingerprint(result)
    if a.rollback_verify:
        result["rollback_verify"] = rollback_verify(snap)
    if not a.stdlib_only:
        try:
            from scipy import stats

            sets = defaultdict(list)
            for r in result["standardized_records"]:
                if r["disposition"] == "kept" and r["standardized_value"] is not None:
                    sets[dump([r["fields"].get("metric"), r["target_unit"]])].append(
                        float(r["standardized_value"])
                    )
            result["scipy_crosscheck_max_diff"] = max(
                (
                    abs(float(stats.tmean(v)) - float(result["batch_statistics"][k]["mean"]))
                    for k, v in sets.items()
                ),
                default=0,
            )
        except (ImportError, ValueError, OverflowError):
            pass
    write(w / "cleaning_snapshot.json", snap)
    write(w / "repro_cleaning_audit.py", portable(snap))
    publish(w, "cleaning_results.json", result, snap)


if __name__ == "__main__":
    run(main)
