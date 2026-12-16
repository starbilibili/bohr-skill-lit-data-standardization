from contract_compiler import *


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

    def gate(n, fn):
        try:
            fn()
            gates[n] = "PASS"
        except Exception as e:
            gates[n] = "FAIL"
            errors.append(f"{n}: {str(e)[:250]}")

    def first():
        nonlocal candidate, valid
        m = reconcile(w)
        actual = load(w / "candidate.json")
        candidate, _, _ = compile_case(w, m, actual["append"])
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
        require(
            snapshot(Path(inv["input"]))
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
        history = lines(w / "tool_trace.jsonl")
        require(
            rows
            and rows[-1]["tool"] == "contract_compiler"
            and rows == history[: len(rows)]
            and all(
                x["tool"] in ("read_only", "inspect", "consistency_auditor")
                for x in history[len(rows) :]
            ),
            "trace prefix",
        )
        require(
            all(
                '"' + "$S" + '"' in x["replay_cmd"]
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
                        r"\b(?:not|never|cannot|can't)(?: yet)?\s+complete\b", "", s, flags=re.I
                    ),
                    re.I,
                ),
                "false completion",
            )
        require(not overclaim_scan(s), "unsupported brief")
        require(not verify_cleaning_numbers(s, metrics), "brief number drift")

    gate("8", final)
    if candidate is None:
        candidate = optional(
            w / "candidate.json", {"result": optional(path, {}), "partial_required": True}
        )
    result = candidate["result"]
    state = "partial" if errors or candidate["partial_required"] else "complete"
    write(path, downgrade(result, schema, errors) if errors else result)
    report = dict(
        gates=gates,
        status=state,
        blocking_issues=errors,
        candidate_sha256=digest(candidate),
        downgrade_sha256=sha(path) if errors and valid else None,
    )
    write(w / "gate_report.json", report)
    trace(w, "consistency_auditor", candidate, report)
    print(state, "gates", list(gates.values()).count("PASS"), str(errors)[:350])
    return 2 if errors else 0


def main():
    a = parser("output").parse_args()
    sys.exit(inspect_candidate(a.work))


if __name__ == "__main__":
    run(main)
