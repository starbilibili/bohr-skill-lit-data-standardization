from common import *


def _paginate_mapping(obj, key_label="section"):
    if not isinstance(obj, dict):
        return [obj]
    items = []
    for k, v in obj.items():
        if isinstance(v, list) and len(v) > 5 and k in ("documents", "tables"):
            for idx, elem in enumerate(v):
                items.append({key_label: k, "index": idx, "item": elem})
        elif isinstance(v, dict) and len(v) > 8 and k in ("properties", "$defs", "definitions"):
            for sk, sv in v.items():
                items.append({key_label: f"{k}.{sk}", "value": sv})
        else:
            items.append({key_label: k, "value": v})
    return items or [obj]


def main():
    p = parser()
    for flag in "list rules tables rows joins units anomalies faults skeleton-hints contract state case task".split():
        p.add_argument("--" + flag, action="store_true")
    for flag in "doc para search regex cursor".split():
        p.add_argument("--" + flag)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", CLI_MAX_CHARS)]:
        p.add_argument("--" + k, type=int, default=n)
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    data = load(w / "raw_records_index.json")
    if a.skeleton_hints:
        hp = w / "skeleton_hints.json"
        data = _paginate_mapping(load(hp), "hint") if hp.is_file() else [{"warning": "skeleton_hints.json not emitted yet"}]
    elif a.contract:
        data = _paginate_mapping(inv["schema"], "contract") + [{"contract": "advisory_issues", "value": inv.get("advisory_issues", [])}]
    elif a.state:
        sp = w / "state.json"
        data = _paginate_mapping(load(sp), "state") if sp.is_file() else [{"status": "not_initialized"}]
    elif a.case:
        data = _paginate_mapping(inv["case"], "case")
    elif a.task:
        task_p = Path(inv["task_path"]) if inv.get("task_path") else (Path(inv["input"]) / "task.md")
        txt_lines = decode(readable(task_p).read_bytes())[0].splitlines() if task_p.is_file() else []
        data = [dict(task_line=ln) for ln in txt_lines if ln.strip()]
    elif a.list:
        data = inv["assets"]
    elif a.rules:
        data = [{k: v} for k, v in inv["rules"].items()] + [
            r for r in inv["assets"] if r.get("instructions")
        ]
    elif a.tables:
        data = inv["tables"]
    elif a.faults:
        data = inv["faults"]
    elif a.joins:
        data = optional(w / "aligned_tables.json", data)
    elif a.units:
        data = optional(w / "standardized_values.json", data)
    elif a.anomalies:
        data = optional(w / "cleaning_results.json", {}).get(
            "human_review_queue",
            [r for r in data if re.search(r"ND|NA|BLOD|[<>±]|CUSTOM|\d,\d", dump(r))],
        )
    elif a.para or ((a.doc or a.search or a.regex) and not a.rows):
        cp = chunks_path(w, write_mode=False)
        data = data + (lines(cp) if cp.is_file() else [])
    start = max(0, a.offset)
    if a.cursor and start == 0:
        try:
            start = max(0, int(a.cursor))
        except ValueError:
            pass
    cap = max(80, min(CLI_MAX_CHARS, a.max_chars))
    n = max(1, min(a.limit, 50))
    rows = [
        dump(x)
        for x in data
        if all(not s or s in dump(x) for s in [a.doc, a.para, a.search])
        and (not a.regex or re.search(a.regex, dump(x)))
    ]
    out = ""
    for i, r in enumerate(rows[start : start + n], start):
        chunk = r[: max(1, cap - 56)]
        if out and len(out) + len(chunk) + 1 > cap - 48:
            break
        out += chunk + "\n"
    msg = out + "--offset " + str(start + out.count("\n")) + " / " + str(len(rows))
    trace(w, "inspect", inv["rows_sha256"], msg)
    print(msg[: cap - 1])


if __name__ == "__main__":
    run(main)
