from contract_compiler import *
from harness_core.skill_runner import STEPS as HC_STEPS, StateManager


def _refresh_diagnostics_and_state(w, inv, out, candidate, gates, errors, state):
    ok = not errors
    passed_cnt = list(gates.values()).count("PASS")
    diag = dict(
        stage="audit",
        case_id=inv["case_id"],
        status=state if ok else "partial",
        pipeline_status="complete" if ok else "partial",
        audit_passed=ok,
        gates_passed=passed_cnt,
        gates_total=len(gates),
        blocking_issues=[] if ok else list(errors),
        advisory_issues=list(inv.get("advisory_issues") or [])[:20],
        uncomputed_required_fields=[],
        bootstrap_only=False,
        bootstrap_placeholder_only=False,
        result_fallback=False,
        next_cmd=(
            ""
            if (ok and state == "complete")
            else "python3 -B \"$S/scripts/skill_runner.py\" status --work \"$W\""
        ),
        timestamp=now(),
    )
    write_json(w / "partial_diagnostics.json", diag)
    mgr = StateManager(w)
    if not mgr.exists():
        mgr.init_or_load(
            skill_dir=ROOT,
            input_dir=Path(inv["input"]),
            output_dir=out,
            case_id=inv["case_id"],
        )
    if ok:
        st = mgr.load()
        st["case_id"] = inv["case_id"]
        st["completed_steps"] = list(HC_STEPS)
        st["current_step"] = "audit"
        st["failed_step"] = None
        st["blocking_issues"] = []
        st["advisory_issues"] = diag["advisory_issues"]
        st["status"] = state
        st["resume_from_hint"] = "audit"
        st["next_cmd"] = diag["next_cmd"]
        st.setdefault("step_artifacts", {})["audit"] = {
            "files": {
                "gate_report": "gate_report.json",
                "partial_diagnostics": "partial_diagnostics.json",
            },
            "updated_at": now(),
        }
        st.setdefault("history", []).append(
            {"step": "audit", "outcome": "ok", "timestamp": now()}
        )
        mgr.save(st)
    else:
        acc = ErrorAccumulator("audit")
        for msg in errors:
            acc.add(
                "AUDIT_GATE_FAILED",
                msg,
                path="$.audit",
                fix_hint="Inspect $W/gate_report.json and resolve blocking gates.",
            )
        mgr.record_step_fail(
            "audit",
            acc,
            next_cmd="python3 -B \"$S/scripts/skill_runner.py\" audit --work \"$W\"",
        )


def inspect_candidate(w):
    inv = inventory(w)
    out = Path(inv["output"])
    schema = inv["schema"]
    path = out / "result.json"
    old = optional(w / "gate_report.json", {})
    gates = {}
    errors = []
    metrics = {}
    valid = False
    candidate = None
    reconciled_m = None

    def gate(n, fn):
        try:
            fn()
            gates[n] = "PASS"
        except Exception as e:
            gates[n] = "FAIL"
            errors.append(f"{n}: {str(e)[:250]}")

    def first():
        nonlocal candidate, valid, reconciled_m
        m = reconcile(w)
        reconciled_m = m
        actual = load(w / "candidate.json")
        candidate, _, _ = compile_case(
            w, m, actual["append"], projection=actual.get("projection")
        )
        require(
            candidate == actual and load(w / "reconciled_cleaning.json") == m, "candidate drift"
        )
        valid = True
        expected = candidate["result"]
        partial = with_status(expected, schema, False)
        require(
            load(path) in (expected, partial)
            or (
                old.get("candidate_sha256") == digest(candidate)
                and old.get("downgrade_sha256") == sha(path)
            ),
            "result drift",
        )
        cur_assets = snapshot(Path(inv["input"]))
        for er in inv.get("extra_asset_roots") or []:
            for ea in snapshot(Path(er)):
                cur_assets.append(dict(ea, path="_materials/" + ea["path"]))
        require(
            cur_assets
            == [
                {k: x[k] for k in ("path", "role", "sha256")}
                if x["sha256"]
                else {k: x[k] for k in ("path", "role", "sha256", "status")}
                for x in inv["assets"]
            ],
            "input drift",
        )
        problems = validate_against_contract(expected, schema)
        require(not problems, str(problems[:4]))

    gate("1", first)

    def second():
        r, rows = recompute(w)
        metrics.update(r, scopes=scopes(r, rows))
        require(
            all(
                x["rule_id"] and x["row_id"] and x["paragraph_id_or_table_id"]
                for x in r["row_change_log"]
            ),
            "lineage",
        )
        require(len(rows) == r["conservation_summary"]["total_input_rows"], "missing rows")

    gate("2", second)

    def artifacts(names):
        for name in names:
            require(sha(out / name) == candidate["artifact_hashes"][name], "artifact drift " + name)

    gate("3", lambda: artifacts(["standardized_records.csv", "change_and_review_log.csv"]))
    gate("4", lambda: artifacts(["cleaning_audit_report.md"]))

    def replay():
        snap = load(w / "cleaning_snapshot.json")
        require(
            load(out / "cleaning_snapshot.json") == snap
            and readable(out / "repro_cleaning_audit.py").read_text() == portable(snap),
            "replay file drift",
        )
        r = subprocess.run(
            [sys.executable, "-I", "-B", out / "repro_cleaning_audit.py"],
            capture_output=True,
            timeout=60,
        )
        require(r.returncode == 0 and snap["core_sha256"] in r.stdout.decode(), "replay mismatch")

    gate("5", replay)

    def evidence():
        m = load(w / "reconciled_cleaning.json")
        require(
            readable(w / "verified_cleaning_snippet.md").read_text() == m["snippet"],
            "snippet drift",
        )
        require(not overclaim_scan([m["draft"], m["payload"]]), "unsupported claim")

    gate("6", evidence)

    def log():
        rows = load(out / "tool_trace.json")
        history = read_trace(w)
        require(
            rows
            and rows[-1]["tool"] == "contract_compiler"
            and rows == history[: len(rows)]
            and all(
                x["tool"] in ("read_only", "inspect", "consistency_auditor", "audit", "rollback")
                for x in history[len(rows) :]
            ),
            "trace prefix",
        )
        require(
            all(
                "\"" + "$S" + "\"" in x["replay_cmd"]
                and not any(inv[k] + "/" in x["replay_cmd"] for k in ("input", "work", "output"))
                for x in rows
            ),
            "trace path",
        )

    gate("7", log)

    def final():
        s = readable(out / BRIEF).read_text()
        require(
            brief_fits(s) and not re.search(r"\d(?:\.|[eE][+-]?)\s*\Z", s),
            "brief length or incomplete number",
        )
        if candidate["partial_required"]:
            require(
                not re.search(
                    r"\bcomplete\b|全部完成",
                    re.sub(
                        r"\b(?:not|never|cannot|can\x27t)(?: yet)?\s+complete\b", "", s, flags=re.I
                    ),
                    re.I,
                ),
                "false completion",
            )
        quotes = [x["evidence_quote"] for x in as_list(metrics.get("standardized_records"))]
        require(not overclaim_scan(s), "unsupported brief")
        require(not verify_cleaning_numbers(s, metrics, quotes), "brief number drift")

    gate("8", final)
    if candidate is None:
        candidate = optional(
            w / "candidate.json", {"result": optional(path, {}), "partial_required": True}
        )
    result = candidate["result"]
    state = "partial" if errors or candidate["partial_required"] else "complete"
    write(path, downgrade(result, schema, errors) if errors else result)
    if candidate.get("result_compressed") and candidate.get("result_full_uncompressed") is not None:
        full_obj = candidate["result_full_uncompressed"]
        write(out / "_index" / "result_full.json", downgrade(full_obj, schema, errors) if errors else full_obj)
    if not errors:
        m_cur = reconciled_m or load(w / "reconciled_cleaning.json")
        write(out / BRIEF, render_brief(candidate, m_cur, state))
    else:
        write(out / BRIEF, "partial · " + sanitize_partial_text(errors[0])[:180] + "\n")

    error_details = [
        {
            "code": f"GATE_{idx}_FAILED",
            "path": f"$.gates.{idx}",
            "message": msg,
            "fix_hint": "Fix the failing gate issue and re-run compile + audit.",
        }
        for idx, msg in enumerate(errors, 1)
    ]
    report = dict(
        gates=gates,
        status=state,
        audit_passed=not errors,
        gates_passed=list(gates.values()).count("PASS"),
        passed=[k for k, v in gates.items() if v == "PASS"],
        blocking_issues=errors,
        error_details=error_details,
        fix_hints=[d["fix_hint"] for d in error_details],
        candidate_sha256=digest(candidate),
        downgrade_sha256=sha(path) if errors and valid else None,
    )
    write(w / "gate_report.json", report)
    _refresh_diagnostics_and_state(w, inv, out, candidate, gates, errors, state)
    trace(w, "consistency_auditor", candidate, report)
    print(state, "gates", list(gates.values()).count("PASS"), str(errors)[:350])
    return 2 if errors else 0


def main():
    a = parser("output").parse_args()
    sys.exit(inspect_candidate(a.work))


if __name__ == "__main__":
    run(main)
