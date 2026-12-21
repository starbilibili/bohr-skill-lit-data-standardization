"""Read-only inventory. Control documents never enter row accounting."""

from common import *


def role(p):
    if p.name.lower() in ("case.json", "task.md"):
        return "control"
    if p.suffix.lower() in (".md", ".txt", ".yaml", ".yml") and re.fullmatch(
        r"(?:rubric|checklist|policy|scale)", p.stem, re.I
    ):
        return "rules"
    if (
        p.suffix.lower() in (".json", ".yaml", ".yml", ".md", ".txt")
        and not re.match(r"^(?:paper|doc|article|study)[_-]", p.stem, re.I)
        and re.search(
            r"(?:^|[_-])(?:rules?|manifest|locale|constraints?|schema|unit_map|data_dictionary)(?:[_-]|$)",
            p.stem,
            re.I,
        )
    ):
        return "rules"
    return "material"


IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "work",
    "output",
    "_index",
}
IGNORE_FILES = {
    ".DS_Store",
    "gate_report.json",
    "partial_diagnostics.json",
    "state.json",
    "runner_trace.json",
    "corpus_inventory.json",
    "raw_records_index.json",
    "result_full.json",
}


def _should_ignore(rel_parts, is_file):
    dir_parts = rel_parts[:-1] if is_file else rel_parts
    if any(part in IGNORE_DIRS or part.startswith(("work_", "output_")) for part in dir_parts):
        return True
    if is_file and rel_parts:
        name = rel_parts[-1]
        if name in IGNORE_FILES or name.endswith(".pyc") or name.startswith("._"):
            return True
    return False


def snapshot(root):
    assets = []
    for p in sorted(root.rglob("*")):
        is_dir = p.is_dir() and not p.is_symlink()
        rel_parts = p.relative_to(root).parts
        if _should_ignore(rel_parts, not is_dir):
            continue
        if is_dir:
            continue
        row = dict(path=p.relative_to(root).as_posix(), role=role(p))
        try:
            row["sha256"] = sha(p)
        except (ValueError, OSError):
            row.update(status="file_unreadable", sha256=None)
        assets.append(row)
    return assets


def _find_upward_case(root, explicit=None):
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    for cand in (root / "case.json", root.parent / "case.json", root.parent.parent / "case.json"):
        if cand.is_file() and not cand.is_symlink():
            try:
                obj = json.loads(decode(cand.read_bytes())[0])
                if isinstance(obj, dict) and (
                    any(k in obj for k in ("case_id", "output_contract", "materials_dir", "corpus_dir"))
                    or cand.parent.resolve() == root.resolve()
                ):
                    return cand
            except Exception:
                continue
    return None


def _find_upward_task(root, case_p=None, explicit=None):
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    cands = [root / "task.md"]
    if case_p is not None:
        cands.append(case_p.parent / "task.md")
    cands.extend([root.parent / "task.md", root.parent.parent / "task.md"])
    for cand in cands:
        if cand.is_file() and not cand.is_symlink():
            return cand
    return None


def _parse_task_rules(text, rules):
    for s in re.findall(r"(?s)" + chr(96) * 3 + r"json\s*(.*?)" + chr(96) * 3, text):
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rules.update(as_dict(obj.get("rules")))
            rules.update(
                {
                    k: v
                    for k, v in obj.items()
                    if k
                    in (
                        "number_locale",
                        "number_locale_policy",
                        "target_units",
                        "fraction_scale",
                        "ppm_equivalent_mg_L",
                    )
                }
            )


def matrix(rows):
    if not rows:
        return []
    keys = [str(x).strip() or f"column_{i}" for i, x in enumerate(rows[0])]
    require(len(set(keys)) == len(keys), "duplicate columns")
    return [
        dict(
            zip(
                keys + ["extra_" + str(i) for i in range(len(r) - len(keys))],
                r + [""] * (len(keys) - len(r)),
            )
        )
        for r in rows[1:]
        if r
    ]


def tabular(text, ext):
    body = "\n".join(x for x in text.split("\n") if not x.lstrip().startswith(("#", "%")))
    header = body.strip().partition("\n")[0]
    sep = "\t" if ext == ".tsv" else max("\t;,|", key=header.count)
    if sep not in header and ext in (".txt", ".dat"):
        return [re.split(r"\s+", x.strip()) for x in body.splitlines() if x.strip()]
    return list(csv.reader(io.StringIO(body), delimiter=sep))


def json_tables(x, name, meta=None):
    if isinstance(x, list):
        if x and all(isinstance(z, list) for z in x):
            yield name, matrix(x)
        elif all(isinstance(z, dict) for z in x):
            if any(isinstance(d.get("rows"), list) for d in x):
                for i, d in enumerate(x):
                    yield from json_tables(d, name + str(i), meta)
            else:
                yield name, [{**(meta or {}), **z} for z in x]
        else:
            raise ValueError("non-record array")
    elif isinstance(x, dict):
        fields = {k: v for k, v in x.items() if not isinstance(v, (dict, list))}
        if "row_id" in x or any(k in x for k in ("value", "raw_value")):
            yield name, [x]
        else:
            for k, v in x.items():
                if isinstance(v, (list, dict)) and k not in (
                    "metadata",
                    "references",
                    "sources",
                    "columns",
                    "rules",
                ):
                    yield from json_tables(
                        v,
                        x.get("table_id") or (name if k in ("records", "data", "rows") else k),
                        {**(meta or {}), **fields},
                    )


def xml_content(text, stem):
    root = parse_xml(text)
    for e in root.iter():
        for child in list(e):
            if child.tag.lower() in ("ref-list", "referencelist", "references"):
                e.remove(child)
    pages = []
    tables = []
    for n, art in enumerate(
        list(root.iter("PubmedArticle")) or list(root.iter("article")) or [root], 1
    ):
        doc = art.get("source_document_id") or art.get("id") or content(art.find(".//PMID")) or stem
        ls = []
        for e in art.iter():
            if e.tag in ("title", "ArticleTitle", "AbstractText", "p", "article-title"):
                ls.append((e.get("id") or "") + " " + content(e))
            if e.tag in ("record", "measurement", "row") and e.find("td") is None:
                r = {**e.attrib, **{v.tag: content(v) for v in e}}
                if r:
                    tables.append(
                        (r.get("table_id", stem), [dict({"source_document_id": doc}, **r)])
                    )
            if e.tag == "table":
                wrap = next((x for x in art.iter("table-wrap") if e in x.iter()), e)
                rows = matrix(
                    [[content(c) for c in tr if c.tag in ("td", "th")] for tr in e.iter("tr")]
                )
                tables.append(
                    (
                        e.get("id") or wrap.get("id") or stem,
                        [{"source_document_id": doc, **r} for r in rows],
                    )
                )
        pages.append((n, [doc] + ls))
    return tables, pages


def parse(p, a, stdlib=False):
    ext = p.suffix.lower()
    stem = p.stem
    tables = []
    pages = []
    issues = a.setdefault("issues", [])
    text = ""
    if ext == ".pdf":
        z = extract_pdf(p, stdlib)
        pages = z.pop("pages")
        a.update(z)
    elif ext == ".xlsx":
        tables = [(k, matrix(m)) for k, m, _ in xlsx(p)]
    elif ext in (".sqlite", ".sqlite3", ".db"):
        tables = [(k, matrix(m)) for k, m in sqltables(p)]
    elif ext == ".docx":
        with office(p) as z:
            xml = parse_xml(z.read("word/document.xml").decode())
            pages = [(1, [content(e) for e in xml.iter("p")])]
            tables = [
                (
                    stem + str(i),
                    matrix([[content(c) for c in tr.iter("tc")] for tr in e.iter("tr")]),
                )
                for i, e in enumerate(xml.iter("tbl"))
            ]
    else:
        text, a["encoding"] = decode(p.read_bytes())
        require("\x00" not in text, "unexpected binary")
        if (
            ext in (".csv", ".tsv", ".dat")
            or ext == ".txt"
            and re.search(r"(?im)^(?![#%]).*(?:row_id|sample_id|metric)[,\t; ]", text)
        ):
            a["metadata"] = dict(
                re.findall(
                    r"(\w+)\s*=\s*([^,;\s]+)",
                    "\n".join(x for x in text.splitlines() if x.startswith(("#", "%"))),
                )
            )
            head = None
            for n, part in enumerate(text.split("\f"), 1):
                m = tabular(part, ext)
                if not m:
                    continue
                if head and head != m[0] and not set(head).intersection(m[0]):
                    require(len(m[0]) == len(head), "continuation width")
                    m.insert(0, head)
                head = m[0]
                tables.append((stem if n == 1 else stem + "_continued" + str(n), matrix(m)))
        elif ext in (".json", ".jsonl", ".ndjson"):
            obj = (
                json.loads(text)
                if ext == ".json"
                else [json.loads(x) for x in text.splitlines() if x.strip()]
            )
            tables = list(json_tables(obj, stem))
            if not tables:
                pages = [(1, text.splitlines())]
        elif ext == ".xml":
            tables, pages = xml_content(text, stem)
        elif ext in (".html", ".htm"):
            h = HTMLTables()
            h.feed(text)
            tables = [(stem + str(i), matrix(m)) for i, m in enumerate(h.tables)]
            pages = [(1, html.unescape(re.sub("<[^>]+>", "\n", text)).splitlines())]
        elif ext in (".bib", ".ris"):
            records = list(bib_entries(text, issues) if ext == ".bib" else ris_entries(text))
            if (
                not records
                or ext == ".ris"
                and (not all("TY" in r for r in records) or "ER  -" not in text)
            ):
                issues.append("corrupt_bibliography")
            pages = [(1, [dump(r) for r in records])]
        else:
            pages = [(i, s.splitlines()) for i, s in enumerate(text.split("\f"), 1)]
    blocks = paragraph_chunks(a["path"], pages, ext)
    if ext in (".md", ".pdf", ".txt"):
        tables.extend((stem + str(i), matrix(m)) for i, m in enumerate(md_tables(blocks)))
    if not tables and not any(b["text"].strip() for b in blocks):
        issues.append("no_text")
    return tables, blocks


def _collect_extra_assets(root, case_obj, case_p, assets):
    seen = {a["path"]: root for a in assets}
    extra_roots = []
    for k in ("materials_dir", "corpus_dir"):
        raw_mdir = case_obj.get(k) if isinstance(case_obj, dict) else None
        if isinstance(raw_mdir, str) and raw_mdir.strip():
            base_dirs = [case_p.parent, root] if case_p is not None else [root]
            cand_dir = next((b / raw_mdir.strip() for b in base_dirs if (b / raw_mdir.strip()).is_dir()), root / raw_mdir.strip())
            if cand_dir.is_dir() and not cand_dir.is_symlink():
                res_dir = cand_dir.resolve()
                if res_dir != root.resolve() and not res_dir.is_relative_to(root.resolve()):
                    extra_roots.append(str(res_dir))
                    for ea in snapshot(res_dir):
                        ep = "_materials/" + ea["path"]
                        if ep not in seen:
                            assets.append(dict(ea, path=ep))
                            seen[ep] = res_dir
    return seen, extra_roots


def build(root, stdlib, case_path=None, task_path=None):
    case_p = _find_upward_case(root, case_path)
    task_p = _find_upward_task(root, case_p, task_path)
    assets = snapshot(root)
    rows = []
    blocks = []
    profiles = []
    rules = {}
    case = {}
    faults = []

    if case_p is not None:
        try:
            case = as_dict(json.loads(decode(readable(case_p).read_bytes())[0]))
        except Exception:
            case = {}
    if task_p is not None and not task_p.resolve().is_relative_to(root.resolve()):
        try:
            _parse_task_rules(decode(readable(task_p).read_bytes())[0], rules)
        except Exception:
            pass

    seen_assets, _ = _collect_extra_assets(root, case, case_p, assets)

    for a in assets:
        path = a["path"]
        base_r = seen_assets.get(path, root)
        rel_sub = path[len("_materials/"):] if base_r != root and path.startswith("_materials/") else path
        p = base_r / rel_sub
        try:
            require(a["sha256"], "file_unreadable")
            if a["role"] != "material":
                text = decode(p.read_bytes())[0]
                if p.name == "case.json":
                    case = as_dict(json.loads(text))
                elif p.name == "task.md":
                    _parse_task_rules(text, rules)
                else:
                    try:
                        rules.update(as_dict(json.loads(text)))
                    except ValueError:
                        a["instructions"] = text
                        if p.suffix == ".json":
                            raise
            else:
                tables, ls = parse(p, a, stdlib)
                blocks.extend(ls)
                for name, records in tables:
                    if not records:
                        a["issues"].append("empty_table")
                    for i, r in enumerate(records, 1):
                        meta = a.get("metadata", {})
                        doc = next(
                            (
                                str(r[k])
                                for k in (
                                    "source_document_id",
                                    "document_id",
                                    "doc_id",
                                    "paper_id",
                                    "source_id",
                                    "doi",
                                )
                                if r.get(k) not in ("", None)
                            ),
                            meta.get("source_document_id", path),
                        )
                        loc = r.get("table_id") or (None if r.get("paragraph_id") else name)
                        idx = r["row_index"] if r.get("row_index") not in ("", None) else i
                        rid = next(
                            (r[k] for k in ("row_id", "record_id", "extraction_id", "id")
                             if r.get(k) not in ("", None)),
                            None,
                        )
                        rows.append(
                            dict(
                                row_id=str(rid)
                                if rid not in ("", None)
                                else "R" + digest([doc, loc, r.get("paragraph_id"), idx])[:18],
                                source_document_id=doc,
                                table_id=loc,
                                paragraph_id=r.get("paragraph_id"),
                                row_index=idx,
                                asset=path,
                                raw=r,
                                metadata=meta,
                            )
                        )
                    cols = sorted(set().union(*(r.keys() for r in records)))
                    scale = (
                        "date"
                        if any("date" in k.lower() or "日期" in k for k in cols)
                        or any(r.get("scale") == "date" for r in records)
                        else "nominal"
                    )
                    profiles.append(
                        dict(
                            asset=path,
                            table_id=name,
                            columns=cols,
                            n=len(records),
                            scale=scale,
                            kind="time_series" if scale == "date" else "records",
                        )
                    )
            a.setdefault("status", "ok")
        except Exception as e:
            a.setdefault("status", "parse_failed")
            a["error"] = type(e).__name__
        if a["status"] != "ok" or a.get("issues") or a.get("error"):
            faults.append(a)
    rules = {
        **as_dict(case.get("rules")),
        **{
            k: case[k]
            for k in ("number_locale", "number_locale_policy", "target_units")
            if k in case
        },
        **rules,
    }
    return case, rules, assets, profiles, rows, blocks, faults


def main():
    a = parser("input", "output", "case", "task").parse_args()
    w = a.work
    root = a.input or Path("/input")
    out = a.output or Path("/app/output")
    separate(w, root, out)
    require(root.is_dir(), "input missing")
    case_p = _find_upward_case(root, a.case)
    task_p = _find_upward_task(root, case_p, a.task)
    case, rules, assets, profiles, rows, blocks, faults = build(root, a.stdlib_only, case_path=case_p, task_path=task_p)
    _, extra_roots = _collect_extra_assets(root, case, case_p, [])
    schema, notes = contract(case)
    inv = dict(
        work=str(w),
        input=str(root),
        output=str(out),
        case_path=str(case_p.resolve()) if case_p else "",
        task_path=str(task_p.resolve()) if task_p else "",
        extra_asset_roots=extra_roots,
        case_id=case.get("case_id", root.name),
        case=case,
        rules=rules,
        schema=schema,
        advisory_issues=notes,
        assets=assets,
        tables=profiles,
        faults=faults,
        rows_sha256=digest(rows),
        blocks_sha256=digest(blocks),
        stdlib_only=a.stdlib_only,
    )
    write(w / "corpus_inventory.json", inv)
    write(w / "raw_records_index.json", rows)
    write_lines(chunks_path(w, write_mode=True), blocks)
    table_lines = [
        [t.get("asset", ""), t.get("table_id", ""), t.get("n", 0), t.get("kind", ""), ", ".join(t.get("columns", [])[:6])]
        for t in profiles[:20]
    ]
    digest_body = (
        f"# {len(rows)} rows / {len(blocks)} passages / {len(faults)} faults\n\n"
        + md_table(["asset", "table_id", "rows", "kind", "columns"], table_lines)
        + "\n"
    )
    write(w / "corpus_digest.md", truncate_text_bounded(digest_body, 2800))
    init_res = early_partial_result(
        inv["case_id"],
        schema,
        sources=[a["path"] for a in assets],
        uncertainty=["Cleaning pending"],
        summary=dict(input_rows=len(rows)),
    )
    if isinstance(init_res.get("summary"), dict):
        init_res["summary"].setdefault("input_rows", len(rows))
    write(out / "result.json", init_res)
    trace(w, "corpus_inventory", assets, inv)
    print(
        inv["case_id"][:100] if isinstance(inv["case_id"], str) else "case",
        len(rows),
        "rows",
        len(faults),
        "faults",
    )


if __name__ == "__main__":
    run(main)
