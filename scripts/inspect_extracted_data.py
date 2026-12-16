from common import *


def main():
    p = parser()
    for flag in "list rules tables rows joins units anomalies faults".split():
        p.add_argument("--" + flag, action="store_true")
    for flag in "doc para search regex".split():
        p.add_argument("--" + flag)
    for k, n in [("limit", 20), ("offset", 0), ("max-chars", 6000)]:
        p.add_argument("--" + k, type=int, default=n)
    a = p.parse_args()
    w = a.work
    inv = inventory(w)
    data = load(w / "raw_records_index.json")
    if a.list:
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
        data += lines(w / "paragraph_chunks.jsonl")
    start = max(0, a.offset)
    cap = max(1, min(6000, a.max_chars))
    n = max(1, min(a.limit, 50))
    rows = [
        dump(x)
        for x in data
        if all(not s or s in dump(x) for s in [a.doc, a.para, a.search])
        and (not a.regex or re.search(a.regex, dump(x)))
    ]
    out = ""
    for i, r in enumerate(rows[start : start + n], start):
        if out and len(out) + len(r) > cap - 40:
            break
        out += r[: max(1, cap - 44)] + "\n"
    msg = out + "--offset " + str(start + out.count("\n")) + " / " + str(len(rows))
    trace(w, "inspect", inv["rows_sha256"], msg)
    print(msg[: cap - 1])


if __name__ == "__main__":
    run(main)
