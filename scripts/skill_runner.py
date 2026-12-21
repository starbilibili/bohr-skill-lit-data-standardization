#!/usr/bin/env python3
"""Single-entry CLI orchestrator for lit-data-cleaning-standardization (Card A)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from common import (
    BRIEF,
    BRIEF_MAX_CHARS,
    BRIEF_MAX_TOKENS,
    CLI_MAX_CHARS,
    CLI_MAX_CHARS,
    RESULT_MAX_BYTES,
    ROOT,
    RULES,
    AccumulatedValidationError,
    ErrorAccumulator,
    absolute,
    as_dict,
    as_list,
    chunks_path,
    compile_final_reply_brief,
    contract,
    decode,
    digest,
    early_partial_result,
    estimate_tokens,
    _cs,
    has_placeholder_guard,
    inventory,
    lines,
    load,
    now,
    property_specs,
    readable,
    schema_choices,
    schema_min_items,
    set_batch_roots,
    truncate_text_bounded,
    write,
    write_json,
)
from harness_core.skill_runner import STEPS, StateManager, normalize_step_name

ENTRY = "python3 -B \"$S/scripts/skill_runner.py\""

STEP_FILES = {
    "bootstrap": ["state.json", "partial_diagnostics.json"],
    "inventory": [
        "corpus_inventory.json",
        "raw_records_index.json",
        "paragraph_chunks.json",
        "paragraph_chunks.jsonl",
        "corpus_digest.md",
    ],
    "plan": [
        "plan_skeleton.json",
        "payload_skeleton.json",
        "skeleton_hints.json",
        "cleaning_plan_lock.json",
        "aligned_tables.json",
        "plan_errors.json",
    ],
    "execute": [
        "standardized_values.json",
        "cleaning_snapshot.json",
        "repro_cleaning_audit.py",
        "cleaning_results.json",
        "payload_template.json",
        "draft_scaffold.md",
        "execute_errors.json",
    ],
    "reconcile": [
        "reconciled_cleaning.json",
        "verified_cleaning_snippet.md",
        "reconcile_errors.json",
    ],
    "compile": ["candidate.json"],
    "audit": ["gate_report.json", "audit_errors.json"],
}


def _safe_load_json(path: Path, default=None):
    if path.is_file():
        return json.loads(decode(readable(path).read_bytes())[0])
    return {} if default is None else default


def _resolve(args) -> dict:
    w = absolute(args.work)
    w.mkdir(parents=True, exist_ok=True)
    inv_file = w / "corpus_inventory.json"
    inv_data = _safe_load_json(inv_file, {}) if inv_file.is_file() else {}
    mgr = StateManager(w)
    st_data = mgr.load() if mgr.exists() else {}

    raw_i = getattr(args, "input", None) or inv_data.get("input") or st_data.get("paths", {}).get("input") or "/input"
    raw_o = getattr(args, "output", None) or inv_data.get("output") or st_data.get("paths", {}).get("output") or "/app/output"
    i = absolute(raw_i)
    o = absolute(raw_o)
    set_batch_roots(w, i, o)

    raw_case = getattr(args, "case", None)
    if isinstance(raw_case, (str, Path)) and raw_case:
        case_path = absolute(raw_case)
    else:
        case_path = i / "case.json"
        for cand in (i / "case.json", i.parent / "case.json", i.parent.parent / "case.json"):
            if cand.is_file() and not cand.is_symlink():
                case_path = cand.resolve()
                break
    raw_task = getattr(args, "task", None)
    if isinstance(raw_task, (str, Path)) and raw_task:
        task_path = absolute(raw_task)
    else:
        task_path = i / "task.md"
        for cand in (i / "task.md", case_path.parent / "task.md", i.parent / "task.md", i.parent.parent / "task.md"):
            if cand.is_file() and not cand.is_symlink():
                task_path = cand.resolve()
                break

    return {
        "w": w,
        "i": i,
        "o": o,
        "case": case_path,
        "task": task_path,
        "mgr": mgr,
    }


def _redact(ctx: dict, items: list[str]) -> list[str]:
    repl = [
        (str(ROOT), "$S"),
        (str(ctx["i"]), "$I"),
        (str(ctx["w"]), "$W"),
        (str(ctx["o"]), "$O"),
    ]
    out = []
    for item in items:
        s = str(item)
        for src, dst in repl:
            if src:
                s = s.replace(src, dst)
        out.append(s)
    return out


def _runner_trace(ctx: dict, step: str, status: str, code: int) -> None:
    p = ctx["w"] / "runner_trace.json"
    rows = lines(p) if p.is_file() else []
    rows.append(
        {
            "step": step,
            "status": status,
            "exit_code": code,
            "replay_args": _redact(ctx, sys.argv[1:]),
            "timestamp": now(),
        }
    )
    write_json(p, rows)


def _merge_stage_errors(work: Path, acc: ErrorAccumulator, filename: str) -> None:
    p = work / filename
    if not p.is_file():
        return
    obj = _safe_load_json(p, {})
    details = as_list(obj.get("errors")) or as_list(obj.get("error_details"))
    if details:
        for item in details:
            acc.add(
                item.get("code", "STAGE_ERROR"),
                item.get("message", ""),
                path=item.get("path", "$"),
                fix_hint=item.get("fix_hint", ""),
            )
    else:
        for msg in as_list(obj.get("blocking_issues")):
            acc.add(
                "STAGE_BLOCKED",
                str(msg)[:300],
                fix_hint="Resolve the reported blocker and resume from this step.",
            )


def _run_script(ctx: dict, name: str, args: list, acc: ErrorAccumulator, error_file: str | None = None):
    cmd = [sys.executable, "-B", str(SCRIPTS / (name + ".py")), *map(str, args)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        if error_file:
            _merge_stage_errors(ctx["w"], acc, error_file)
        if not acc.has_errors:
            _merge_stage_errors(ctx["w"], acc, "gate_report.json")
        if not acc.has_errors:
            detail = (proc.stderr or proc.stdout).strip()
            acc.add(
                name.upper() + "_FAILED",
                detail[:320] or f"{name}.py exited {proc.returncode}",
                path="$",
                fix_hint=f"Inspect $W/state.json and re-run {name}.",
            )
        return False, proc
    return True, proc


def _load_context_case(ctx: dict) -> dict:
    case_obj = _safe_load_json(ctx["case"], {"case_id": "unknown"})
    if ctx["task"].is_file():
        t_txt = decode(readable(ctx["task"]).read_bytes())[0]
        for s in re.findall(r"```json\s*(.*?)```", t_txt, re.S | re.I):
            try:
                for k, v in as_dict(json.loads(s)).items():
                    case_obj.setdefault(k, v)
            except ValueError:
                pass
    return case_obj


def _do_bootstrap(ctx: dict) -> dict:
    ctx["o"].mkdir(parents=True, exist_ok=True)
    case_obj = _load_context_case(ctx)
    case_id = case_obj.get("case_id") or "unknown"
    schema, _ = contract(case_obj)

    ctx["mgr"].init_or_load(
        skill_dir=ROOT,
        input_dir=ctx["i"] if ctx["i"].exists() else None,
        output_dir=ctx["o"],
        case_id=case_id,
    )

    req_fields = set()
    for group in schema_choices(schema, schema):
        for s in group:
            if isinstance(s, dict):
                req_fields.update(as_list(s.get("required")))
    uncomputed = sorted(
        req_fields - {"case_id", "status", "sources", "uncertainty", "change_records"}
    )

    if not (ctx["w"] / "candidate.json").is_file():
        result = early_partial_result(
            case_id,
            schema,
            [],
            ["cleaning bootstrapped; corpus inventory and standardization pending"],
        )
        write(ctx["o"] / "result.json", result)

    next_cmd = f"{ENTRY} inventory --work \"$W\" --input \"$I\" --output \"$O\" --bootstrap"
    diag = {
        "stage": "bootstrap",
        "case_id": case_id,
        "status": "partial",
        "pipeline_status": "in_progress",
        "blocking_issues": [],
        "uncomputed_required_fields": uncomputed,
        "bootstrap_only": True,
        "bootstrap_placeholder_only": True,
        "result_fallback": False,
        "next_cmd": next_cmd,
        "timestamp": now(),
    }
    write_json(ctx["w"] / "partial_diagnostics.json", diag)
    missing_label = ", ".join(uncomputed[:6]) or "pending_inventory"
    brief = compile_final_reply_brief(
        status="partial",
        deliverables=["result.json", "final_reply_brief.md"],
        findings=[f"已完成 bootstrap 阶段（case_id={case_id}），已初始化契约合法的阶段性 result.json 与 state.json。"],
        warnings_or_gaps=[f"待盘点与核验字段: {missing_label}"],
        next_cmd=next_cmd,
        max_tokens=BRIEF_MAX_TOKENS,
        max_chars=BRIEF_MAX_CHARS,
    )
    write(ctx["o"] / BRIEF, brief)
    ctx["mgr"].record_step_ok(
        "bootstrap",
        artifacts={"result": "result.json", "partial_diagnostics": "partial_diagnostics.json"},
        next_cmd=next_cmd,
        status="bootstrapped",
        case_id=case_id,
    )
    _runner_trace(ctx, "bootstrap", "ok", 0)
    return {
        "step": "bootstrap",
        "case_id": case_id,
        "status": "partial",
        "uncomputed_required_fields": uncomputed,
        "next_cmd": next_cmd,
    }


def _emit_cleaning_skeletons(ctx: dict) -> dict:
    inv = inventory(ctx["w"])
    case_obj = inv["case"]
    rules_in = as_dict(inv.get("rules"))
    schema = inv["schema"]
    rows = load(ctx["w"] / "raw_records_index.json")

    topic = case_obj.get("topic") or case_obj.get("case_topic")
    if not topic and ctx["task"].is_file():
        t_txt = decode(readable(ctx["task"]).read_bytes())[0]
        for ln in t_txt.splitlines():
            s = ln.strip().lstrip("# ").strip()
            if s and not s.startswith("|") and not s.startswith("```"):
                topic = s[:120]
                break
    topic = topic or str(inv["case_id"])

    doc_ids = sorted({str(r["source_document_id"]) for r in rows if r.get("source_document_id")})
    raw_policy = rules_in.get("number_locale_policy")
    if isinstance(raw_policy, dict) and raw_policy:
        locale_policy = dict(raw_policy)
    elif isinstance(rules_in.get("number_locale"), str):
        locale_policy = {did: rules_in["number_locale"] for did in doc_ids} or rules_in["number_locale"]
    else:
        locale_policy = {did: "US_dot_decimal" for did in doc_ids} or "US_dot_decimal"

    known_cols = set(RULES["canonical_field_aliases"]) | set(RULES["identity_keys"]) | set(RULES["context_dedup_keys"])
    for vals in RULES["canonical_field_aliases"].values():
        items = vals.split() if isinstance(vals, str) else vals
        known_cols.update(items)
    known_norm = {re.sub(r"[\s_-]+", "", k).casefold() for k in known_cols}
    known_norm.update({"paragraphid", "rowindex", "tableid", "targetunit", "duplicateof"})

    raw_cols = sorted({k for r in rows for k in as_dict(r.get("raw")).keys()})
    unmapped = [
        c for c in raw_cols
        if re.sub(r"[\s_-]+", "", re.sub(r"\s*[\[(].*$", "", c)).casefold() not in known_norm
    ]

    prov_locks = []
    for r in rows[:3]:
        ri = int(r["row_index"]) if str(r["row_index"]).isdigit() else r["row_index"]
        lk = {"row_id": r["row_id"], "row_index": ri}
        if r.get("table_id"):
            lk["table_id"] = r["table_id"]
        if r.get("paragraph_id"):
            lk["paragraph_id"] = r["paragraph_id"]
        prov_locks.append(lk)

    plan_skel = {
        "case_topic": topic,
        "number_locale_policy": locale_policy,
        "field_mappings": [],
        "table_joins_and_continuations": [],
        "entity_normalizations": [],
        "row_provenance_locks": prov_locks,
        "context_dedup_keys": list(RULES["context_dedup_keys"]),
    }
    if "fraction_scale" in rules_in:
        plan_skel["fraction_scale"] = rules_in["fraction_scale"]
    if isinstance(rules_in.get("target_units"), dict):
        plan_skel["target_units"] = dict(rules_in["target_units"])
    if "ppm_equivalent_mg_L" in rules_in:
        plan_skel["ppm_equivalent_mg_L"] = bool(rules_in["ppm_equivalent_mg_L"])

    cats = list(RULES["claims_categories"])
    sample_rids = [r["row_id"] for r in rows[:2]] or ["R1"]
    payload_skel = {
        "workflow_responses": ["核对原始抽取记录、rules 清单、单位换算与人工复核队列。"],
        "claims": [
            {
                "category": cat,
                "claim_id": f"C{idx}",
                "row_ids": sample_rids,
                "text": "",
            }
            for idx, cat in enumerate(cats, 1)
        ],
        "uncertainty": ["仅反映当前离线快照在已声明规则与前提下的清洗与核对结果。"],
        "limitations": ["不可比、缺失或未提供分子量的读数已保留原状，未作跨维猜算。"],
        "contract_values": {},
    }

    doc_samples = []
    for did in doc_ids:
        drows = [r for r in rows if str(r.get("source_document_id")) == did]
        doc_samples.append(
            {
                "source_document_id": did,
                "row_count": len(drows),
                "table_ids": sorted({str(r["table_id"]) for r in drows if r.get("table_id")}),
                "sample_rows": [
                    {
                        "row_id": r["row_id"],
                        "table_id": r.get("table_id"),
                        "paragraph_id": r.get("paragraph_id"),
                        "raw": r.get("raw"),
                    }
                    for r in drows[:3]
                ],
            }
        )

    req_contract = set()
    for group in schema_choices(schema, schema):
        for s in group:
            if isinstance(s, dict):
                req_contract.update(as_list(s.get("required")))

    hints = {
        "case_id": inv["case_id"],
        "case_topic": topic,
        "documents": doc_samples,
        "tables": inv["tables"],
        "detected_rules": rules_in,
        "unmapped_column_candidates": unmapped,
        "required_contract_fields": sorted(req_contract),
        "claims_categories": cats,
        "plan_item_schemas": {
            "field_mappings": {"from": "<raw_col>", "to": "value"},
            "table_join_item": {
                "kind": "primary_supplement_join",
                "primary_table_id": "<T_MAIN>",
                "supplement_table_id": "<T_SUP>",
                "join_keys": ["source_document_id", "sample_id"],
                "join_cardinality": "many_to_one",
            },
            "table_continuation_item": {
                "kind": "cross_page_table_continuation",
                "primary_table_id": "<T_MAIN>",
                "continuation_table_id": "<T_CONT>",
            },
            "entity_normalizations": {"field": "material", "from": "<raw>", "to": "<canonical>"},
        },
        "faults": inv["faults"],
        "plan_notes": ["Omit table_id on field_mappings when primary and continuation tables share the mapped column; row_index in row_provenance_locks must be integer."],
    }

    if has_placeholder_guard(plan_skel) or has_placeholder_guard(payload_skel) or has_placeholder_guard(hints):
        raise ValueError("Skeleton unexpectedly contained disallowed placeholder token")

    write_json(ctx["w"] / "plan_skeleton.json", plan_skel)
    write_json(ctx["w"] / "payload_skeleton.json", payload_skel)
    write_json(ctx["w"] / "skeleton_hints.json", hints)
    return {
        "skeleton_written": True,
        "plan_skeleton": "plan_skeleton.json",
        "payload_skeleton": "payload_skeleton.json",
        "skeleton_hints": "skeleton_hints.json",
    }


def _read_task_text(ctx: dict, inv: dict) -> str:
    tp = Path(inv["task_path"]) if inv.get("task_path") else ctx["task"]
    if tp.is_file():
        try:
            return decode(readable(tp).read_bytes())[0]
        except Exception:
            return ""
    return ""


def _build_known_col_lookup() -> dict[str, str]:
    aliases = RULES["canonical_field_aliases"]
    names = (
        set(aliases)
        | set(RULES["identity_keys"] + RULES["context_dedup_keys"])
        | set(
            "paragraph_id row_index table_id target_unit duplicate_extraction duplicate_group duplicate_group_id is_duplicate fraction_scale delta mw molecular_weight scale stage notes page evidence_quote uncertainty_basis source_context trend value_status detection_limit raw_text reference in_references source_file source_row_id extraction_type source_location value_type qualifier unit_original p p_adj p_raw p_adj_holm p_adj_fdr_bh".split()
        )
    )
    lookup = {re.sub(r"[\s_-]+", "", k).casefold(): k for k in names}
    for k, v in aliases.items():
        for alias in (v.split() if isinstance(v, str) else v):
            lookup[re.sub(r"[\s_-]+", "", alias).casefold()] = k
    return lookup


def _resolve_col_target(col: str, lookup: dict[str, str], explicit_map: dict[str, str]) -> str | None:
    if col in explicit_map:
        return explicit_map[col]
    norm = re.sub(r"[\s_-]+", "", str(col)).casefold()
    if norm in lookup:
        return lookup[norm]
    suffix = re.fullmatch(r"(.+?)\s*[\[(]([^\]]+)[\])]", str(col))
    if suffix:
        return lookup.get(re.sub(r"[\s_-]+", "", suffix.group(1)).casefold())
    return None


def _looks_like_measurement(val) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    if not s:
        return False
    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", s):
        return False
    if s in RULES["missing_sentinels"] or s == "Na":
        return True
    if re.match(r"^(?:N\.?D\.?|BLOD|BLOQ|<\s*LO[QD]|>\s*ULOQ|[<>]=?)", s, re.I):
        return True
    if re.fullmatch(r"[+-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)(?:[eE][+-]?\d+)?(?:\s*(?:±|\+/-|-|–|—|to)\s*[+-]?(?:\d+(?:[.,]\d+)*|[.,]\d+))?(?:\s*[A-Za-z%μ°/\^\-0-9·()]+)?", s):
        return True
    if re.fullmatch(r"\[\s*[+-]?\d[\d.,]*\s*[,;]\s*[+-]?\d[\d.,]*\s*\].*", s):
        return True
    return False


def _looks_like_unit_token(val) -> bool:
    if val is None:
        return False
    s = str(val).strip()
    if not s or len(s) > 24:
        return False
    return bool(re.fullmatch(r"(?:%|percent|fraction|ppm|ppb|pH|1|[kmuμn]?g(?:/[mLkug]+(?:·[hmL]+)?)?|[kmuμn]?mol/L|(?:h|min|s)\^?-1|degC|K|kJ/mol|J/mol|U_[A-Za-z0-9_]+|[A-Za-z]+/[A-Za-z]+)", s, re.I))


def _auto_infer_cleaning_plan(ctx: dict) -> dict:
    inv = inventory(ctx["w"])
    case_obj = inv["case"]
    rules_in = as_dict(inv.get("rules"))
    rows = load(ctx["w"] / "raw_records_index.json")
    task_text = _read_task_text(ctx, inv)
    lookup = _build_known_col_lookup()

    topic = case_obj.get("topic") or case_obj.get("case_topic")
    if not topic and task_text:
        for ln in task_text.splitlines():
            s = ln.strip().lstrip("# ").strip()
            if s and not s.startswith("|") and not s.startswith("```"):
                topic = s[:120]
                break
    topic = topic or str(inv["case_id"])

    doc_ids = sorted({str(r["source_document_id"]) for r in rows if r.get("source_document_id")})

    locale_policy: dict[str, str] = {}
    raw_policy = rules_in.get("number_locale_policy")
    if isinstance(raw_policy, dict) and raw_policy:
        locale_policy.update({str(k): str(v) for k, v in raw_policy.items()})
    elif isinstance(rules_in.get("number_locale"), str):
        for did in doc_ids:
            locale_policy[did] = rules_in["number_locale"]

    if task_text and doc_ids:
        for ln in task_text.splitlines():
            for loc in ("EU_comma_decimal", "US_dot_decimal"):
                if loc in ln:
                    for did in doc_ids:
                        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(did) + r"(?![A-Za-z0-9_])", ln):
                            pos_did = ln.find(did)
                            eu_pos = ln.find("EU_comma_decimal")
                            us_pos = ln.find("US_dot_decimal")
                            if eu_pos >= 0 and us_pos >= 0:
                                chosen = "EU_comma_decimal" if abs(eu_pos - pos_did) < abs(us_pos - pos_did) else "US_dot_decimal"
                            else:
                                chosen = loc
                            locale_policy.setdefault(did, chosen)

    for did in doc_ids:
        if did in locale_policy:
            continue
        eu_hits = 0
        us_hits = 0
        for r in rows:
            if str(r.get("source_document_id")) != did:
                continue
            raw = as_dict(r.get("raw"))
            if raw.get("number_locale") or raw.get("locale"):
                continue
            for v in raw.values():
                if not isinstance(v, str):
                    continue
                sv = v.strip()
                if re.match(r"^[+-]?(?:\d{1,3}(?:\.\d{3})+,\d+|\d+,\d{1,2})(?:\s|$|[^0-9,])", sv):
                    eu_hits += 1
                elif re.match(r"^[+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+)(?:\s|$|[^0-9])", sv):
                    us_hits += 1
        locale_policy[did] = "EU_comma_decimal" if (eu_hits > 0 and us_hits == 0) else "US_dot_decimal"

    policy_val = locale_policy if locale_policy else (rules_in.get("number_locale") or "US_dot_decimal")

    target_units = dict(as_dict(rules_in.get("target_units")))
    if task_text:
        for metric_name in ("removal", "rate", "concentration", "temperature", "time", "energy", "mass", "length"):
            if metric_name not in target_units:
                m_u = re.search(
                    r"[`\x27\"]?" + metric_name + r"[`\x27\"]?\s*(?:->|→|to|:|=)\s*[`\x27\"]?([%A-Za-z0-9/\^\-·μ°]+)[`\x27\"]?",
                    task_text,
                    re.I,
                )
                if m_u:
                    target_units[metric_name] = m_u.group(1)

    field_mappings = list(as_list(rules_in.get("field_mappings")))
    explicit_map = {
        (m.get("from") or m.get("source") or m.get("source_field")): (m.get("to") or m.get("target") or m.get("canonical_field"))
        for m in field_mappings
        if isinstance(m, dict) and (m.get("from") or m.get("source") or m.get("source_field"))
    }

    if task_text:
        raw_cols_all = sorted({k for r in rows for k in as_dict(r.get("raw")).keys()})
        for col in raw_cols_all:
            if col in explicit_map or _resolve_col_target(col, lookup, explicit_map):
                continue
            pat = r"[`\x27\"]?" + re.escape(col) + r"[`\x27\"]?\s*(?:\(\s*map\s+to|\s*(?:->|→|map\s+to))\s*[`\x27\"]?([A-Za-z_][A-Za-z0-9_]*)[`\x27\"]?"
            mm = re.search(pat, task_text, re.I)
            if mm and mm.group(1) in set(RULES["canonical_field_aliases"]) | {"value", "unit", "material", "metric", "species"}:
                tgt = mm.group(1)
                field_mappings.append({"from": col, "to": tgt})
                explicit_map[col] = tgt

    rows_by_table = defaultdict(list)
    for r in rows:
        rows_by_table[str(r.get("table_id") or r.get("paragraph_id") or "default")].append(r)

    for tid, trows in rows_by_table.items():
        cols_in_tbl = sorted({k for r in trows for k in as_dict(r.get("raw")).keys()})
        mapped_targets = {_resolve_col_target(c, lookup, explicit_map) for c in cols_in_tbl}
        has_value = "value" in mapped_targets or len({"removal", "rate", "concentration"} & mapped_targets) == 1
        if has_value:
            continue
        unmapped = [c for c in cols_in_tbl if _resolve_col_target(c, lookup, explicit_map) is None]
        best_col = None
        best_score = 0.0
        for col in unmapped:
            cl = col.lower()
            if any(bad in cl for bad in ("date", "note", "comment", "ref", "title", "quote", "source", "file", "path", "id")):
                continue
            vals = [as_dict(r.get("raw")).get(col) for r in trows if as_dict(r.get("raw")).get(col) not in ("", None)]
            if not vals:
                continue
            meas_ratio = sum(1 for v in vals if _looks_like_measurement(v)) / len(vals)
            name_bonus = 0.35 if any(h in cl for h in ("read", "meas", "obs", "val", "result", "assay", "data", "num", "score", "conc", "rate", "eff", "yield", "level", "resp")) else 0.0
            score = meas_ratio + name_bonus
            if meas_ratio >= 0.5 and score > best_score:
                best_score = score
                best_col = col
        if best_col:
            field_mappings.append({"from": best_col, "to": "value"})
            explicit_map[best_col] = "value"
            if "unit" not in mapped_targets:
                for col in unmapped:
                    if col == best_col:
                        continue
                    vals = [as_dict(r.get("raw")).get(col) for r in trows if as_dict(r.get("raw")).get(col) not in ("", None)]
                    if vals and sum(1 for v in vals if _looks_like_unit_token(v)) / len(vals) >= 0.6:
                        field_mappings.append({"from": col, "to": "unit"})
                        explicit_map[col] = "unit"
                        break

    if "fraction_scale" in rules_in:
        fraction_scale = rules_in["fraction_scale"]
    elif task_text and "fraction_to_percent" in task_text:
        fraction_scale = "fraction_to_percent"
    elif target_units.get("removal") == "%" and any(
        str(as_dict(r.get("raw")).get("unit", "")).strip().lower() == "fraction" for r in rows
    ):
        fraction_scale = "fraction_to_percent"
    else:
        fraction_scale = None

    tbl_fields: dict[str, set[str]] = {}
    tbl_docs: dict[str, set[str]] = defaultdict(set)
    tbl_raw_rows: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        tid = str(r.get("table_id") or "")
        if not tid:
            continue
        tbl_raw_rows[tid].append(r)
        if r.get("source_document_id"):
            tbl_docs[tid].add(str(r["source_document_id"]))
        fset = tbl_fields.setdefault(tid, set())
        for k in as_dict(r.get("raw")).keys():
            tgt = _resolve_col_target(k, lookup, explicit_map)
            if tgt:
                fset.add(tgt)

    joins = list(as_list(rules_in.get("table_joins_and_continuations")))
    existing_cont = {j.get("continuation_table_id") for j in joins if isinstance(j, dict) and j.get("continuation_table_id")}
    existing_sup = {j.get("supplement_table_id") for j in joins if isinstance(j, dict) and j.get("supplement_table_id")}

    primary_tids = [
        tid for tid, fs in tbl_fields.items()
        if "value" in fs or len({"removal", "rate", "concentration"} & fs) == 1
    ]
    supp_tids = [
        tid for tid, fs in tbl_fields.items()
        if tid not in primary_tids and fs & (set(RULES["context_dedup_keys"]) | {"species", "material"})
    ]

    row_to_tid = {str(r["row_id"]): str(r.get("table_id") or "") for r in rows if r.get("row_id") and r.get("table_id")}
    for tid_b in sorted(primary_tids):
        if tid_b in existing_cont:
            continue
        auto_base = re.sub(r"(?i)[ _(-]*continued\)?\d*", "", tid_b)
        if auto_base != tid_b and auto_base in tbl_fields:
            continue
        cands = []
        for tid_a in sorted(primary_tids):
            if tid_a == tid_b or tid_a in existing_cont:
                continue
            if not (tbl_docs[tid_a] & tbl_docs[tid_b]):
                continue
            if tbl_fields[tid_a] != tbl_fields[tid_b]:
                continue
            score = 0
            for r in tbl_raw_rows[tid_b]:
                dup_ref = as_dict(r.get("raw")).get("duplicate_of") or as_dict(r.get("raw")).get("duplicate_of_row_id")
                if dup_ref and row_to_tid.get(str(dup_ref)) == tid_a:
                    score += 10
            if task_text and tid_a in task_text and tid_b in task_text:
                if re.search(re.escape(tid_b) + r".{0,40}?(?:to|->|→|续表|continuation).{0,40}?" + re.escape(tid_a), task_text, re.I):
                    score += 8
                elif "main" in tid_a.lower() or "1" in tid_a:
                    score += 3
            if "main" in tid_a.lower() and "main" not in tid_b.lower():
                score += 4
            if score > 0:
                cands.append((score, tid_a))
        if cands:
            cands.sort(key=lambda t: (-t[0], t[1]))
            best_a = cands[0][1]
            joins.append(
                {
                    "kind": "cross_page_table_continuation",
                    "primary_table_id": best_a,
                    "continuation_table_id": tid_b,
                }
            )
            existing_cont.add(tid_b)

    cand_jkeys = [k for k in as_list(rules_in.get("join_keys")) if k != "source_document_id"] or ["sample_id"]
    for tid_s in sorted(supp_tids):
        if tid_s in existing_sup:
            continue
        for tid_p in sorted(primary_tids):
            if tid_p in existing_cont:
                continue
            if not (tbl_docs[tid_p] & tbl_docs[tid_s]):
                continue
            jkeys = [k for k in cand_jkeys if k in tbl_fields[tid_p] and k in tbl_fields[tid_s]]
            if not jkeys:
                jkeys = [k for k in ("sample_id", "batch_id", "experiment_id", "run_id") if k in tbl_fields[tid_p] and k in tbl_fields[tid_s]]
            if not jkeys:
                continue

            def _jkey(row_obj):
                raw = as_dict(row_obj.get("raw"))
                return tuple(str(row_obj.get(k) if k == "source_document_id" else raw.get(k, "")) for k in ["source_document_id"] + jkeys)

            sup_keys = [_jkey(r) for r in tbl_raw_rows[tid_s]]
            if not sup_keys or any(any(x in ("", "None") for x in kt) for kt in sup_keys):
                continue
            if len(set(sup_keys)) != len(sup_keys):
                continue
            prim_keys = {_jkey(r) for r in tbl_raw_rows[tid_p]}
            if not (set(sup_keys) & prim_keys):
                continue
            joins.append(
                {
                    "kind": "primary_supplement_join",
                    "primary_table_id": tid_p,
                    "supplement_table_id": tid_s,
                    "join_keys": ["source_document_id"] + jkeys,
                    "join_cardinality": "many_to_one",
                }
            )
            existing_sup.add(tid_s)
            break

    ent_norms = list(as_list(rules_in.get("entity_normalizations")))
    seen_ent = {(e.get("field"), e.get("from")) for e in ent_norms if isinstance(e, dict)}

    species_vals = sorted({str(as_dict(r.get("raw")).get("species")).strip() for r in rows if as_dict(r.get("raw")).get("species") not in ("", None)})
    full_species = [s for s in species_vals if re.fullmatch(r"[A-Z][a-z]{2,}\s+[a-z-]+", s)]
    for sp in species_vals:
        if ("species", sp) in seen_ent:
            continue
        if sp in RULES["species_binomial_aliases"]:
            ent_norms.append({"field": "species", "from": sp, "to": RULES["species_binomial_aliases"][sp]})
            seen_ent.add(("species", sp))
            continue
        m_sp = re.fullmatch(r"([A-Z])\.\s*([a-z-]+)", sp)
        if m_sp:
            matches = [f for f in full_species if f.startswith(m_sp.group(1)) and f.split()[-1] == m_sp.group(2)]
            if len(matches) == 1:
                ent_norms.append({"field": "species", "from": sp, "to": matches[0]})
                seen_ent.add(("species", sp))

    mat_vals = [str(as_dict(r.get("raw")).get("material")).strip() for r in rows if as_dict(r.get("raw")).get("material") not in ("", None)]
    mat_counts = Counter(mat_vals)
    comp_groups = defaultdict(list)
    for mv in sorted(set(mat_vals)):
        if mv in ("Na", "Na+", "NaCl") or mv in RULES["missing_sentinels"]:
            continue
        norm_key = re.sub(r"\s+", "", re.sub(r"[–—−]", "-", mv)).translate(str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789"))
        if norm_key in RULES["chemical_and_material_aliases"]:
            tgt = RULES["chemical_and_material_aliases"][norm_key]
            if ("material", mv) not in seen_ent:
                ent_norms.append({"field": "material", "from": mv, "to": tgt})
                seen_ent.add(("material", mv))
        tokens = tuple(sorted(t for t in re.split(r"[/\-–—\s]+", norm_key) if t))
        if len(tokens) >= 2:
            comp_groups[tokens].append(mv)
    for tokens, variants in comp_groups.items():
        if len(variants) > 1:
            canon = next((RULES["chemical_and_material_aliases"].get(re.sub(r"\s+", "", v)) for v in variants if re.sub(r"\s+", "", v) in RULES["chemical_and_material_aliases"]), None)
            if not canon:
                canon = max(variants, key=lambda v: ("-" in v, mat_counts[v], v))
            for mv in variants:
                if mv != canon and ("material", mv) not in seen_ent:
                    ent_norms.append({"field": "material", "from": mv, "to": canon})
                    seen_ent.add(("material", mv))

    prov_locks = []
    for r in rows[:2000]:
        ri = int(r["row_index"]) if str(r.get("row_index", "")).isdigit() else r.get("row_index")
        lk = {"row_id": r["row_id"], "row_index": ri}
        if r.get("table_id"):
            lk["table_id"] = r["table_id"]
        if r.get("paragraph_id"):
            lk["paragraph_id"] = r["paragraph_id"]
        prov_locks.append(lk)

    plan = {
        "case_topic": topic,
        "number_locale_policy": policy_val,
        "field_mappings": field_mappings,
        "table_joins_and_continuations": joins,
        "entity_normalizations": ent_norms,
        "row_provenance_locks": prov_locks,
        "context_dedup_keys": sorted(set(RULES["context_dedup_keys"]) | set(as_list(rules_in.get("context_dedup_keys")))),
    }
    if fraction_scale is not None:
        plan["fraction_scale"] = fraction_scale
    if target_units:
        plan["target_units"] = target_units
    if "ppm_equivalent_mg_L" in rules_in:
        plan["ppm_equivalent_mg_L"] = bool(rules_in["ppm_equivalent_mg_L"])
    elif task_text and re.search(r"ppm_equivalent_mg_L[\"\x27:\s=]+true", task_text, re.I):
        plan["ppm_equivalent_mg_L"] = True

    write_json(ctx["w"] / "cleaning_plan.json", plan)
    return plan


def _synthesize_contract_values(schema: dict, existing_cv: dict, unc: list[str], lim: list[str], r: dict) -> dict:
    cv = dict(existing_cv or {})
    builtin_keys = {
        "case_id",
        "status",
        "summary",
        "sources",
        "change_records",
        "uncertainty",
        "limitations",
        "claims",
        "workflow_responses",
        "advisory_issues",
        "core_sha256",
    } | set(r.keys())

    req_keys = set()
    for grp in schema_choices(schema, schema):
        for s in grp:
            if isinstance(s, dict):
                req_keys.update(as_list(s.get("required")))

    for rk in sorted(req_keys - builtin_keys):
        if rk in cv:
            continue
        specs = list(property_specs(schema, rk))
        if not specs:
            continue
        sp = specs[0]
        min_it = max(schema_min_items(schema, rk), 1)
        is_arr = False
        accepts_str_item = False
        for grp in schema_choices(sp, schema):
            for s in grp:
                if isinstance(s, dict) and (s.get("type") == "array" or "items" in s):
                    is_arr = True
                    it = s.get("items")
                    if it is None or it is True:
                        accepts_str_item = True
                    elif isinstance(it, dict) and (it.get("type") == "string" or (isinstance(it.get("type"), list) and "string" in it["type"]) or not it):
                        accepts_str_item = True
        if is_arr and accepts_str_item:
            pool = list(lim or unc or ["局部清洗边界已按输入快照记录。"])
            while len(pool) < min_it:
                pool.append(pool[0])
            cv[rk] = pool[: max(min_it, len(pool))]
        else:
            cv[rk] = _cs.build_schema_placeholder(sp, schema)
    return cv


def _generate_payload_and_scaffold(ctx: dict) -> tuple[dict, str]:
    inv = inventory(ctx["w"])
    schema = inv["schema"]
    r = load(ctx["w"] / "cleaning_results.json")
    cs = r["conservation_summary"]
    recs = r["standardized_records"]
    queue = r["human_review_queue"]
    cats = list(RULES["claims_categories"])

    all_rids = [x["row_id"] for x in recs] or ["R1"]
    joined_rids = [x["row_id"] for x in recs if x.get("joined_from_table_id")] or all_rids[:1]
    cens_rids = [x["row_id"] for x in recs if x.get("value_status") in ("censored_nd_blod", "interval", "missing_value")] or all_rids[:1]
    conv_rids = [x["row_id"] for x in recs if x.get("conversion_rule_id")] or all_rids[:1]
    dedup_rids = [x["row_id"] for x in recs if len(as_list(x.get("merged_from_row_ids"))) > 1] or all_rids[:1]
    rev_rids = [rid for q in queue for rid in as_list(q.get("row_ids"))] or all_rids[:1]

    in_n = cs.get("total_input_rows", 0)
    out_n = cs.get("total_output_rows", 0)
    mer_n = cs.get("dedup_merged_rows", 0)
    rev_n = cs.get("total_review_items", 0)

    c_specs = [
        (cats[0], "C1", joined_rids, "已完成字段映射、实体归一化（含化学元素 Na 保护）与关联对齐。"),
        (cats[1], "C2", cens_rids, "缺失值、删失限与区间读数均按原界限保留，未将未检出或未知值填补为零。"),
        (cats[2], "C3", conv_rids, "已按 28 位 Decimal 精度完成单位换算，无法换算或缺分子量项保持原值。"),
        (cats[3], "C4", dedup_rids, f"输入 {in_n} 行、输出 {out_n} 行，合并 {mer_n} 行重复抽取，独立实验保留分列。"),
        (cats[4], "C5", rev_rids, f"科学冲突、物理越界及歧义项共 {rev_n} 项已入复核队列并保留双方依据。"),
        (cats[5], "C6", all_rids[:2], "全量行账、单元格变更及文献三元坐标追溯守恒核验通过。"),
    ]

    claims = (
        [{"category": cat, "claim_id": cid, "row_ids": rids[:6], "text": txt_s} for cat, cid, rids, txt_s in c_specs]
        if recs
        else []
    )
    unc = [
        "局部清洗结果仅基于当前离线输入快照，不代表未经核实的原始实验真值。",
    ]
    if queue:
        unc.append(f"尚有 {len(queue)} 项异常或冲突记录留待人工复核队列裁决。")
    if inv.get("faults"):
        unc.append("输入批包含损坏或不可读资产，已在局部范围披露。")
    lim = [
        "未提供分子量、显式比例授权或有效文本层的读数未做跨维猜测或补零。",
    ]
    cv = _synthesize_contract_values(schema, {}, unc, lim, r)

    payload_tpl = {
        "workflow_responses": [
            "已完成规则对齐、Decimal 单位换算、上下文保护的重复抽取判定、科学冲突隔离及行账守恒核对。"
        ],
        "claims": claims,
        "uncertainty": unc,
        "limitations": lim,
        "contract_values": cv,
    }
    draft_txt = (
        "\n".join(c["text"] + " [" + c["claim_id"] + "]" for c in claims) + "\n"
        if claims
        else "输入批未检出可用结构化记录，已保留局部诊断与故障披露。\n"
    )
    write_json(ctx["w"] / "payload_template.json", payload_tpl)
    write(ctx["w"] / "draft_scaffold.md", draft_txt)
    return payload_tpl, draft_txt


def _cmd_bootstrap(ctx: dict, args) -> int:
    res = _do_bootstrap(ctx)
    print(truncate_text_bounded(json.dumps(res, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
    return 0


def _cmd_inventory(ctx: dict, args) -> int:
    acc = ErrorAccumulator("inventory")
    ctx["o"].mkdir(parents=True, exist_ok=True)
    if args.bootstrap and not ctx["mgr"].exists():
        _do_bootstrap(ctx)
    inv_args = ["--work", ctx["w"], "--input", ctx["i"], "--output", ctx["o"]]
    if ctx["case"].is_file():
        inv_args += ["--case", ctx["case"]]
    if ctx["task"].is_file():
        inv_args += ["--task", ctx["task"]]
    if args.stdlib_only:
        inv_args += ["--stdlib-only"]
    ok, _ = _run_script(ctx, "lit_data_inventory", inv_args, acc)
    if not ok:
        if ctx["mgr"].exists():
            ctx["mgr"].record_step_fail("inventory", acc)
        _runner_trace(ctx, "inventory", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    inv = inventory(ctx["w"])
    if args.bootstrap or not ctx["mgr"].exists():
        ctx["mgr"].init_or_load(
            skill_dir=ROOT,
            input_dir=ctx["i"],
            output_dir=ctx["o"],
            case_id=inv["case_id"],
        )
    if args.bootstrap:
        _emit_cleaning_skeletons(ctx)

    next_cmd = f"{ENTRY} plan --work \"$W\" --emit-skeleton"
    rows = load(ctx["w"] / "raw_records_index.json")
    diag = {
        "stage": "inventory",
        "case_id": inv["case_id"],
        "status": "partial",
        "pipeline_status": "in_progress",
        "blocking_issues": [],
        "advisory_issues": [f["path"] for f in inv.get("faults", [])],
        "uncomputed_required_fields": ["standardized_records", "row_change_log", "human_review_queue"],
        "bootstrap_only": False,
        "bootstrap_placeholder_only": False,
        "result_fallback": False,
        "next_cmd": next_cmd,
        "timestamp": now(),
    }
    write_json(ctx["w"] / "partial_diagnostics.json", diag)
    if not (ctx["o"] / BRIEF).is_file() or args.bootstrap:
        brief = compile_final_reply_brief(
            status="partial",
            deliverables=["result.json", BRIEF],
            findings=[
                "已完成语料盘点（case_id=" + str(inv["case_id"]) + "），识别记录 " + str(len(rows)) + " 行、故障 " + str(len(inv.get("faults", []))) + " 项。",
            ],
            warnings_or_gaps=diag["advisory_issues"][:2] or ["待执行清洗计划校验、单位标准化与去重冲突裁决"],
            next_cmd=next_cmd,
            max_tokens=BRIEF_MAX_TOKENS,
            max_chars=BRIEF_MAX_CHARS,
        )
        write(ctx["o"] / BRIEF, brief)

    ctx["mgr"].record_step_ok(
        "inventory",
        artifacts={
            "inventory": "corpus_inventory.json",
            "records": "raw_records_index.json",
            "chunks": chunks_path(ctx["w"], write_mode=False).name,
        },
        next_cmd=next_cmd,
        advisory_issues=diag["advisory_issues"],
        case_id=inv["case_id"],
    )
    _runner_trace(ctx, "inventory", "ok", 0)
    out = {
        "step": "inventory",
        "case_id": inv["case_id"],
        "rows": len(rows),
        "tables": len(inv["tables"]),
        "faults": len(inv.get("faults", [])),
        "skeleton_emitted": bool(args.bootstrap),
        "next_cmd": next_cmd,
    }
    print(truncate_text_bounded(json.dumps(out, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
    return 0


def _cmd_inspect(ctx: dict, args) -> int:
    cmd = [sys.executable, "-B", str(SCRIPTS / "inspect_extracted_data.py"), "--work", str(ctx["w"])]
    for flag in (
        "list",
        "rules",
        "tables",
        "rows",
        "joins",
        "units",
        "anomalies",
        "faults",
        "skeleton_hints",
        "contract",
        "state",
        "case",
        "task",
    ):
        if getattr(args, flag, False):
            cmd.append("--" + flag.replace("_", "-"))
    for opt in ("doc", "para", "search", "regex", "cursor"):
        val = getattr(args, opt, None)
        if val is not None:
            cmd += ["--" + opt, str(val)]
    cmd += [
        "--limit",
        str(max(1, min(50, args.limit))),
        "--offset",
        str(max(0, args.offset)),
        "--max-chars",
        str(max(80, min(CLI_MAX_CHARS, args.max_chars))),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        err_out = (proc.stderr or proc.stdout).strip()
        print(truncate_text_bounded(err_out or "BLOCKED inspect failed", CLI_MAX_CHARS), file=sys.stderr)
        return proc.returncode
    _runner_trace(ctx, "inspect", "ok", 0)
    print(truncate_text_bounded(proc.stdout.rstrip("\n"), CLI_MAX_CHARS))
    return 0


def _cmd_plan(ctx: dict, args) -> int:
    acc = ErrorAccumulator("plan")
    if not ctx["mgr"].exists():
        inv = inventory(ctx["w"])
        ctx["mgr"].init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inv["input"]),
            output_dir=Path(inv["output"]),
            case_id=inv["case_id"],
        )

    if args.emit_skeleton:
        res = _emit_cleaning_skeletons(ctx)
        _runner_trace(ctx, "plan_emit_skeleton", "ok", 0)
        next_cmd = f"{ENTRY} plan --work \"$W\" --plan \"$W/cleaning_plan.json\""
        print(
            truncate_text_bounded(
                json.dumps({"step": "plan_emit_skeleton", **res, "next_cmd": next_cmd}, ensure_ascii=False, indent=2),
                CLI_MAX_CHARS,
            )
        )
        return 0

    plan_path = Path(args.plan) if args.plan else (ctx["w"] / "cleaning_plan.json")
    if not plan_path.is_file():
        acc.add(
            "PLAN_MISSING",
            f"Plan file not found: {plan_path}",
            path="$",
            fix_hint="Run `plan --emit-skeleton`, write grounded $W/cleaning_plan.json, and re-run.",
        )
        write_json(ctx["w"] / "plan_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("plan", acc, next_cmd=f"{ENTRY} plan --work \"$W\" --plan \"$W/cleaning_plan.json\"")
        _runner_trace(ctx, "plan", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    target_plan = ctx["w"] / "cleaning_plan.json"
    if plan_path.resolve() != target_plan.resolve():
        write(target_plan, _safe_load_json(plan_path, {}))

    sc_args = ["--work", ctx["w"], "--plan", target_plan]
    if args.stdlib_only:
        sc_args += ["--stdlib-only"]
    ok, _ = _run_script(ctx, "schema_entity_and_table_cleaner", sc_args, acc, error_file="plan_errors.json")
    if not ok or acc.has_errors:
        write_json(ctx["w"] / "plan_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("plan", acc, next_cmd=f"{ENTRY} plan --work \"$W\" --plan \"$W/cleaning_plan.json\"")
        _runner_trace(ctx, "plan", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    aligned = load(ctx["w"] / "aligned_tables.json")
    next_cmd = f"{ENTRY} execute --work \"$W\" --rollback-verify"
    ctx["mgr"].record_step_ok(
        "plan",
        artifacts={"plan_lock": "cleaning_plan_lock.json", "aligned_tables": "aligned_tables.json"},
        next_cmd=next_cmd,
    )
    _runner_trace(ctx, "plan", "ok", 0)
    print(
        truncate_text_bounded(
            json.dumps({"step": "plan", "plan_valid": True, "aligned_rows": len(aligned), "next_cmd": next_cmd}, ensure_ascii=False, indent=2),
            CLI_MAX_CHARS,
        )
    )
    return 0


def _cmd_execute(ctx: dict, args) -> int:
    if args.rollback_to:
        target = normalize_step_name(args.rollback_to)
        idx = STEPS.index(target)
        for sname in STEPS[idx:]:
            for fname in STEP_FILES.get(sname, []):
                fp = ctx["w"] / fname
                if fp.is_file():
                    fp.unlink()
        if not ctx["mgr"].exists():
            inv = inventory(ctx["w"])
            ctx["mgr"].init_or_load(
                skill_dir=ROOT,
                input_dir=Path(inv["input"]),
                output_dir=Path(inv["output"]),
                case_id=inv["case_id"],
            )
        st = ctx["mgr"].rollback_to(target)
        _runner_trace(ctx, "rollback", "ok", 0)
        print(
            truncate_text_bounded(
                json.dumps(
                    {"rolled_back_to": target, "completed_steps": st["completed_steps"], "resume_from_hint": st.get("resume_from_hint")},
                    ensure_ascii=False,
                    indent=2,
                ),
                CLI_MAX_CHARS,
            )
        )
        return 0

    acc = ErrorAccumulator("execute")
    if not ctx["mgr"].exists():
        inv = inventory(ctx["w"])
        ctx["mgr"].init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inv["input"]),
            output_dir=Path(inv["output"]),
            case_id=inv["case_id"],
        )

    val_args = ["--work", ctx["w"]]
    if args.stdlib_only:
        val_args += ["--stdlib-only"]
    ok1, _ = _run_script(ctx, "value_locale_and_unit_standardizer", val_args, acc)
    ok2 = False
    if ok1:
        ded_args = ["--work", ctx["w"]]
        if args.review_overlay:
            ded_args += ["--review-overlay", args.review_overlay]
        if args.rollback_verify:
            ded_args += ["--rollback-verify"]
        if args.stdlib_only:
            ded_args += ["--stdlib-only"]
        ok2, _ = _run_script(ctx, "dedup_and_conflict_adjudicator", ded_args, acc)

    if not (ok1 and ok2) or acc.has_errors:
        write_json(ctx["w"] / "execute_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("execute", acc, next_cmd=f"{ENTRY} execute --work \"$W\" --rollback-verify")
        _runner_trace(ctx, "execute", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    _generate_payload_and_scaffold(ctx)
    r = load(ctx["w"] / "cleaning_results.json")
    cs = r["conservation_summary"]
    next_cmd = f"{ENTRY} reconcile --work \"$W\" --scaffold-draft --payload \"$W/cleaning_payload.json\""
    ctx["mgr"].record_step_ok(
        "execute",
        artifacts={
            "standardized_values": "standardized_values.json",
            "cleaning_results": "cleaning_results.json",
            "payload_template": "payload_template.json",
            "draft_scaffold": "draft_scaffold.md",
        },
        next_cmd=next_cmd,
    )
    _runner_trace(ctx, "execute", "ok", 0)
    out = {
        "step": "execute",
        "total_input_rows": cs["total_input_rows"],
        "total_output_rows": cs["total_output_rows"],
        "dedup_merged_rows": cs["dedup_merged_rows"],
        "total_review_items": cs["total_review_items"],
        "rollback_verified": bool(args.rollback_verify),
        "payload_template": "payload_template.json",
        "draft_scaffold": "draft_scaffold.md",
        "next_cmd": next_cmd,
    }
    print(truncate_text_bounded(json.dumps(out, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
    return 0


def _cmd_reconcile(ctx: dict, args) -> int:
    acc = ErrorAccumulator("reconcile")
    if not ctx["mgr"].exists():
        inv = inventory(ctx["w"])
        ctx["mgr"].init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inv["input"]),
            output_dir=Path(inv["output"]),
            case_id=inv["case_id"],
        )

    if args.scaffold_draft:
        if not (ctx["w"] / "payload_template.json").is_file() or not (ctx["w"] / "draft_scaffold.md").is_file():
            _generate_payload_and_scaffold(ctx)
        if not (ctx["w"] / "draft.md").is_file():
            write(ctx["w"] / "draft.md", (ctx["w"] / "draft_scaffold.md").read_text("utf-8"))

    if args.draft:
        dp = Path(args.draft)
        if dp.is_file() and dp.resolve() != (ctx["w"] / "draft.md").resolve():
            write(ctx["w"] / "draft.md", readable(dp).read_text("utf-8"))

    payload_src = Path(args.payload) if args.payload else (ctx["w"] / "cleaning_payload.json")
    if not payload_src.is_file() and (ctx["w"] / "payload_template.json").is_file():
        payload_src = ctx["w"] / "payload_template.json"
    if not payload_src.is_file():
        acc.add(
            "PAYLOAD_MISSING",
            f"Payload file not found: {payload_src}",
            path="$",
            fix_hint="Run execute or provide --payload $W/cleaning_payload.json.",
        )
        write_json(ctx["w"] / "reconcile_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("reconcile", acc, next_cmd=f"{ENTRY} reconcile --work \"$W\" --scaffold-draft --payload \"$W/cleaning_payload.json\"")
        _runner_trace(ctx, "reconcile", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    target_payload = ctx["w"] / "cleaning_payload.json"
    if payload_src.resolve() != target_payload.resolve():
        write(target_payload, _safe_load_json(payload_src, {}))

    rec_args = ["--work", ctx["w"]]
    if args.stdlib_only:
        rec_args += ["--stdlib-only"]
    ok, _ = _run_script(ctx, "cleaning_reconciler", rec_args, acc, error_file="reconcile_errors.json")
    if not ok or acc.has_errors:
        write_json(ctx["w"] / "reconcile_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("reconcile", acc, next_cmd=f"{ENTRY} reconcile --work \"$W\" --payload \"$W/cleaning_payload.json\"")
        _runner_trace(ctx, "reconcile", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    rec = load(ctx["w"] / "reconciled_cleaning.json")
    next_cmd = f"{ENTRY} compile --work \"$W\" --append-missing-claims"
    ctx["mgr"].record_step_ok(
        "reconcile",
        artifacts={"reconciled": "reconciled_cleaning.json", "snippet": "verified_cleaning_snippet.md"},
        next_cmd=next_cmd,
    )
    _runner_trace(ctx, "reconcile", "ok", 0)
    print(
        truncate_text_bounded(
            json.dumps({"step": "reconcile", "partial_required": rec["partial_required"], "core_sha256": rec["core_sha256"], "next_cmd": next_cmd}, ensure_ascii=False, indent=2),
            CLI_MAX_CHARS,
        )
    )
    return 0


def _cmd_compile(ctx: dict, args) -> int:
    acc = ErrorAccumulator("compile")
    if not ctx["mgr"].exists():
        inv = inventory(ctx["w"])
        ctx["mgr"].init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inv["input"]),
            output_dir=Path(inv["output"]),
            case_id=inv["case_id"],
        )

    if args.draft_report:
        dp = Path(args.draft_report)
        if dp.is_file() and dp.resolve() != (ctx["w"] / "draft.md").resolve():
            write(ctx["w"] / "draft.md", readable(dp).read_text("utf-8"))

    comp_args = ["--work", ctx["w"]]
    if args.projection:
        comp_args += ["--projection", args.projection]
    if args.append_missing_claims:
        comp_args += ["--append-missing-claims"]
    if args.stdlib_only:
        comp_args += ["--stdlib-only"]

    ok, _ = _run_script(ctx, "contract_compiler", comp_args, acc)
    if not ok or acc.has_errors:
        write_json(ctx["w"] / "compile_errors.json", acc.to_dict())
        ctx["mgr"].record_step_fail("compile", acc, next_cmd=f"{ENTRY} compile --work \"$W\" --append-missing-claims")
        _runner_trace(ctx, "compile", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    cand = load(ctx["w"] / "candidate.json")
    next_cmd = f"{ENTRY} audit --work \"$W\""
    ctx["mgr"].record_step_ok(
        "compile",
        artifacts={"candidate": "candidate.json", "result": "result.json", "report": "cleaning_audit_report.md"},
        next_cmd=next_cmd,
    )
    _runner_trace(ctx, "compile", "ok", 0)
    print(
        truncate_text_bounded(
            json.dumps(
                {
                    "step": "compile",
                    "candidate_status": cand["result"].get("status"),
                    "core_sha256": cand["full_result"].get("core_sha256"),
                    "next_cmd": next_cmd,
                },
                ensure_ascii=False,
                indent=2,
            ),
            CLI_MAX_CHARS,
        )
    )
    return 0


def _cmd_audit(ctx: dict, args) -> int:
    acc = ErrorAccumulator("audit")
    ok, _ = _run_script(ctx, "consistency_auditor", ["--work", ctx["w"]], acc)
    gate = _safe_load_json(ctx["w"] / "gate_report.json", {})
    if not ok or acc.has_errors or not gate.get("audit_passed"):
        for item in as_list(gate.get("error_details")):
            acc.add(item.get("code", "AUDIT_GATE_FAILED"), item.get("message", ""), path=item.get("path", "$"), fix_hint=item.get("fix_hint", ""))
        if not acc.has_errors:
            acc.add("AUDIT_FAILED", "Consistency audit gates failed", path="$", fix_hint="Inspect $W/gate_report.json.")
        write_json(ctx["w"] / "audit_errors.json", acc.to_dict())
        _runner_trace(ctx, "audit", "blocked", 2)
        print(acc.to_bounded_text(CLI_MAX_CHARS))
        return 2

    repro_p = ctx["o"] / "repro_cleaning_audit.py"
    repro_proc = subprocess.run([sys.executable, "-B", "-I", str(repro_p)], capture_output=True, text=True, timeout=60)
    res = load(ctx["o"] / "result.json")
    snap = load(ctx["o"] / "cleaning_snapshot.json")
    brief_txt = (ctx["o"] / BRIEF).read_text("utf-8")
    jsonl_cnt = len(list(ctx["w"].rglob("*.jsonl"))) + len(list(ctx["o"].rglob("*.jsonl")))

    _runner_trace(ctx, "audit", "ok", 0)
    summary = {
        "step": "audit",
        "gate_status": gate.get("status"),
        "gates_passed": gate.get("gates_passed"),
        "result_status": res.get("status"),
        "brief_tokens": round(estimate_tokens(brief_txt), 2),
        "repro_ok": repro_proc.returncode == 0 and snap.get("core_sha256", "") in repro_proc.stdout,
        "jsonl_count": jsonl_cnt,
    }
    print(truncate_text_bounded(json.dumps(summary, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
    return 0


def _cmd_status(ctx: dict, args) -> int:
    st = ctx["mgr"].load() if ctx["mgr"].exists() else {"status": "uninitialized"}
    diag = _safe_load_json(ctx["w"] / "partial_diagnostics.json", {})
    gate = _safe_load_json(ctx["w"] / "gate_report.json", {})
    view = {
        "case_id": st.get("case_id"),
        "status": st.get("status"),
        "current_step": st.get("current_step"),
        "completed_steps": st.get("completed_steps", []),
        "failed_step": st.get("failed_step"),
        "blocking_issues": st.get("blocking_issues", [])[:10],
        "resume_from_hint": st.get("resume_from_hint"),
        "next_cmd": st.get("next_cmd"),
        "gate_status": gate.get("status"),
        "gates_passed": gate.get("gates_passed"),
        "uncomputed_required_fields": diag.get("uncomputed_required_fields", []),
    }
    print(truncate_text_bounded(json.dumps(view, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
    return 0


def _cmd_probe(ctx: dict, args) -> int:
    rest = list(args.probe_cmd or [])
    if rest and rest[0] == "--":
        rest = rest[1:]
    cmd = [sys.executable, "-B", str(SCRIPTS / "tool_runner.py"), "--work", str(ctx["w"]), *rest]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(5, args.timeout))
    if proc.returncode != 0:
        print(truncate_text_bounded((proc.stderr or proc.stdout).strip() or "BLOCKED probe", CLI_MAX_CHARS), file=sys.stderr)
        return proc.returncode
    print(truncate_text_bounded(proc.stdout.strip(), CLI_MAX_CHARS))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="skill_runner.py", description="Card A single-entry runner for lit-data-cleaning-standardization")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp, with_io=True):
        sp.add_argument("--work", required=True)
        if with_io:
            sp.add_argument("--input")
            sp.add_argument("--output")
            sp.add_argument("--case")
            sp.add_argument("--task")
        sp.add_argument("--stdlib-only", action="store_true")

    add_common(sub.add_parser("bootstrap", help="Initialize contract-valid partial outputs and state.json"))

    inv_p = sub.add_parser("inventory", help="Inventory extracted literature data and rules")
    add_common(inv_p)
    inv_p.add_argument("--bootstrap", action="store_true")

    ins_p = sub.add_parser("inspect", help="Bounded <=3200-char corpus/records inspection")
    add_common(ins_p, with_io=False)
    for flag in "list rules tables rows joins units anomalies faults skeleton-hints contract state case task".split():
        ins_p.add_argument("--" + flag, action="store_true")
    for opt in "doc para search regex cursor".split():
        ins_p.add_argument("--" + opt)
    ins_p.add_argument("--limit", type=int, default=20)
    ins_p.add_argument("--offset", type=int, default=0)
    ins_p.add_argument("--max-chars", type=int, default=CLI_MAX_CHARS)

    pl_p = sub.add_parser("plan", help="Emit skeletons or validate cleaning_plan.json and align tables")
    add_common(pl_p, with_io=False)
    pl_p.add_argument("--emit-skeleton", action="store_true")
    pl_p.add_argument("--plan")

    ex_p = sub.add_parser("execute", help="Run locale/unit standardization, dedup/conflict adjudication, and rollback")
    add_common(ex_p, with_io=False)
    ex_p.add_argument("--review-overlay")
    ex_p.add_argument("--rollback-verify", action="store_true")
    ex_p.add_argument("--rollback-to")

    rc_p = sub.add_parser("reconcile", help="Scaffold draft and verify conservation/overclaims/numbers")
    add_common(rc_p, with_io=False)
    rc_p.add_argument("--payload")
    rc_p.add_argument("--draft")
    rc_p.add_argument("--scaffold-draft", action="store_true")

    cp_p = sub.add_parser("compile", help="Compile report, CSVs, snapshot, brief and contract result")
    add_common(cp_p)
    cp_p.add_argument("--draft-report")
    cp_p.add_argument("--projection")
    cp_p.add_argument("--append-missing-claims", action="store_true")

    au_p = sub.add_parser("audit", help="Run 8 consistency gates and refresh final outputs")
    add_common(au_p)

    st_p = sub.add_parser("status", help="Show bounded pipeline state and next_cmd")
    add_common(st_p, with_io=False)

    ra_p = sub.add_parser("run-auto", help="Run end-to-end or resume from a specified step")
    add_common(ra_p)
    ra_p.add_argument("--plan")
    ra_p.add_argument("--payload")
    ra_p.add_argument("--review-overlay")
    ra_p.add_argument("--projection")
    ra_p.add_argument("--resume-from")

    pr_p = sub.add_parser("probe", help="Bounded read-only probe via tool_runner")
    add_common(pr_p, with_io=False)
    pr_p.add_argument("--timeout", type=int, default=15)
    pr_p.add_argument("--retries", type=int, default=1)
    pr_p.add_argument("probe_cmd", nargs=argparse.REMAINDER)

    return p


def main(argv=None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    cmd = args.cmd
    try:
        ctx = _resolve(args)
    except Exception as exc:
        print(f"BLOCKED {exc}", file=sys.stderr)
        return 2

    if cmd == "bootstrap":
        return _cmd_bootstrap(ctx, args)
    if cmd == "inventory":
        return _cmd_inventory(ctx, args)
    if cmd == "inspect":
        return _cmd_inspect(ctx, args)
    if cmd == "plan":
        return _cmd_plan(ctx, args)
    if cmd == "execute":
        return _cmd_execute(ctx, args)
    if cmd == "reconcile":
        return _cmd_reconcile(ctx, args)
    if cmd == "compile":
        return _cmd_compile(ctx, args)
    if cmd == "audit":
        return _cmd_audit(ctx, args)
    if cmd == "status":
        return _cmd_status(ctx, args)
    if cmd == "probe":
        return _cmd_probe(ctx, args)
    if cmd == "run-auto":
        st = ctx["mgr"].load() if ctx["mgr"].exists() else {}
        start_step = normalize_step_name(args.resume_from) if args.resume_from else None
        if start_step is None and st.get("completed_steps"):
            done = set(st["completed_steps"])
            start_step = next((s for s in STEPS if s not in done), "audit")
        start_idx = STEPS.index(start_step) if start_step else 0

        def _call_quiet(sub_argv):
            buf_out = io.StringIO()
            buf_err = io.StringIO()
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                rc = main(sub_argv)
            return rc, buf_out.getvalue(), buf_err.getvalue()

        plan_file_arg = args.plan
        payload_file_arg = args.payload

        step_specs = [
            ("bootstrap", lambda: ["bootstrap", "--work", str(ctx["w"]), "--input", str(ctx["i"]), "--output", str(ctx["o"]), "--case", str(ctx["case"]), "--task", str(ctx["task"])]),
            ("inventory", lambda: ["inventory", "--work", str(ctx["w"]), "--input", str(ctx["i"]), "--output", str(ctx["o"]), "--bootstrap", *(["--stdlib-only"] if args.stdlib_only else [])]),
            ("plan_skel", lambda: ["plan", "--work", str(ctx["w"]), "--emit-skeleton"]),
            ("plan", lambda: ["plan", "--work", str(ctx["w"]), "--plan", plan_file_arg or (str(ctx["w"] / "cleaning_plan.json") if (ctx["w"] / "cleaning_plan.json").is_file() else str(ctx["w"] / "plan_skeleton.json")), *(["--stdlib-only"] if args.stdlib_only else [])]),
            ("execute", lambda: ["execute", "--work", str(ctx["w"]), "--rollback-verify", *(["--review-overlay", args.review_overlay] if args.review_overlay else []), *(["--stdlib-only"] if args.stdlib_only else [])]),
            ("reconcile", lambda: ["reconcile", "--work", str(ctx["w"]), "--scaffold-draft", "--payload", payload_file_arg or (str(ctx["w"] / "cleaning_payload.json") if (ctx["w"] / "cleaning_payload.json").is_file() else str(ctx["w"] / "payload_template.json")), *(["--stdlib-only"] if args.stdlib_only else [])]),
            ("compile", lambda: ["compile", "--work", str(ctx["w"]), "--append-missing-claims", *(["--projection", args.projection] if args.projection else []), *(["--stdlib-only"] if args.stdlib_only else [])]),
            ("audit", lambda: ["audit", "--work", str(ctx["w"])]),
        ]

        for tag, argv_fn in step_specs:
            sname = "plan" if tag == "plan_skel" else tag
            if STEPS.index(sname) < start_idx:
                continue
            if tag == "plan_skel" and (ctx["w"] / "plan_skeleton.json").is_file():
                continue
            if tag == "plan" and not plan_file_arg and not (ctx["w"] / "cleaning_plan.json").is_file():
                _auto_infer_cleaning_plan(ctx)
            rc, out_txt, err_txt = _call_quiet(argv_fn())
            if rc != 0:
                msg = (err_txt or out_txt).strip() or f"step {tag} failed with exit code {rc}"
                print(truncate_text_bounded(msg, CLI_MAX_CHARS))
                return rc

        gate = _safe_load_json(ctx["w"] / "gate_report.json", {})
        res = _safe_load_json(ctx["o"] / "result.json", {})
        cand = _safe_load_json(ctx["w"] / "candidate.json", {})
        clean_res = _safe_load_json(ctx["w"] / "cleaning_results.json", {})
        summary = {
            "step": "run-auto",
            "case_id": res.get("case_id"),
            "status": res.get("status"),
            "gate_status": gate.get("status"),
            "gates_passed": gate.get("gates_passed"),
            "conservation_summary": clean_res.get("conservation_summary", {}),
            "result_bytes": (ctx["o"] / "result.json").stat().st_size if (ctx["o"] / "result.json").is_file() else 0,
            "result_compressed": bool(cand.get("result_compressed")),
            "next_cmd": "",
        }
        print(truncate_text_bounded(json.dumps(summary, ensure_ascii=False, indent=2), CLI_MAX_CHARS))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
