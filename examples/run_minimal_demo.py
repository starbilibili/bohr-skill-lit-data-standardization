"""Synthetic, disposable, offline run."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import *


def execute(stage, w, *args, stdlib=True, code=0):
    cmd = [sys.executable, "-B", ROOT / "scripts" / (stage + ".py"), "--work", w, *args]
    if stdlib:
        cmd.append("--stdlib-only")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    require(r.returncode == code, stage + " " + r.stdout + " " + r.stderr)
    return r.stdout


def demo(tmp, stdlib=True, extra=False):
    x = Path(tmp) / "batch with spaces"
    i = x / "input files"
    w = x / "work files"
    o = x / "output files"
    shutil.copytree(ROOT / "examples/minimal_case", i)
    if extra:
        write(i / "broken.pdf", b"bad")
    q = load(ROOT / "examples/minimal_case_replay.json")

    def step(stage, *args):
        return execute(stage, w, *args, stdlib=stdlib)

    step("lit_data_inventory", "--input", i, "--output", o)
    for k in ("cleaning_plan", "review_overlay", "cleaning_payload"):
        write(w / (k + ".json"), q[k])
    write(w / "draft.md", q["draft"])
    step("inspect_extracted_data", "--rows")
    step("schema_entity_and_table_cleaner")
    step("value_locale_and_unit_standardizer")
    step(
        "dedup_and_conflict_adjudicator",
        "--review-overlay",
        w / "review_overlay.json",
        "--rollback-verify",
    )
    step("cleaning_reconciler")
    step("contract_compiler", "--append-missing-claims")
    step("consistency_auditor")
    r = load(w / "cleaning_results.json")
    snap = load(o / "cleaning_snapshot.json")
    require(
        r["rollback_verify"] == 1.0
        and load(w / "gate_report.json")["gates"] == {str(n): "PASS" for n in range(1, 9)},
        "failed audit",
    )
    require(
        subprocess.check_output([sys.executable, "-B", o / "repro_cleaning_audit.py"])
        .decode()
        .strip()
        == "OK " + snap["core_sha256"],
        "replay mismatch",
    )
    return i, w, o, r


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--stdlib-only", action="store_true")
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        i, w, o, r = demo(Path(tmp).resolve(), a.stdlib_only)
        b = r["conservation_summary"]
        print(
            dump(
                dict(
                    example=True,
                    inputs=b["total_input_rows"],
                    outputs=b["total_output_rows"],
                    review=b["total_review_items"],
                    rollback=r["rollback_verify"],
                    gates=8,
                    core_sha256=load(o / "cleaning_snapshot.json")["core_sha256"],
                    scipy_crosscheck_max_diff=r.get("scipy_crosscheck_max_diff"),
                )
            )
        )


if __name__ == "__main__":
    run(main)
