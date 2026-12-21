from common import *


# BEGIN PORTABLE
def settings(plan, manifest):
    conf = copy.deepcopy(RULES)
    for src in (plan, manifest):
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(conf.get(k), dict):
                conf[k].update(v)
            elif v is not None:
                conf[k] = v
    conf["context_dedup_keys"] = sorted(
        set(
            RULES["context_dedup_keys"]
            + (plan.get("context_dedup_keys") or [])
            + (manifest.get("context_dedup_keys") or [])
        )
    )
    return conf


def column(s):
    return re.sub(r"[\s_-]+", "", str(s)).casefold()


def align(rows, conf):
    rows = strip_private_raw_fields(copy.deepcopy(rows))
    aliases = conf["canonical_field_aliases"]
    names = (
        set(aliases)
        | set(conf["identity_keys"] + conf["context_dedup_keys"])
        | set(
            "paragraph_id row_index table_id target_unit duplicate_extraction duplicate_group duplicate_group_id is_duplicate fraction_scale delta mw molecular_weight scale stage notes page evidence_quote uncertainty_basis source_context trend value_status detection_limit raw_text reference in_references source_file source_row_id extraction_type source_location value_type qualifier unit_original p p_adj p_raw p_adj_holm p_adj_fdr_bh".split()
        )
    )
    lookup = {column(k): k for k in names}
    for k, v in aliases.items():
        for alias in v.split() if isinstance(v, str) else v:
            lookup[column(alias)] = k
    by_id = {}
    tables = defaultdict(list)
    for row in rows:
        rid = row["row_id"]
        raw = row["raw"]
        f = {}
        changes = {}
        issues = []
        unknown = []
        require(rid and rid not in by_id, "duplicate row_id " + rid)
        by_id[rid] = row
        maps = conf.get("field_mappings") or []
        if isinstance(maps, list):
            maps = {
                m.get("source_field") or m.get("source") or m.get("from"): m.get("canonical_field")
                or m.get("target")
                or m.get("to")
                for m in maps
                if not m.get("table_id") or m["table_id"] == row["table_id"]
            }
        for k, v in raw.items():
            suffix = re.fullmatch(r"(.+?)\s*[\[(]([^\]]+)[\])]", k)
            key = maps.get(k) or lookup.get(column(k))
            rule = "RULE-F01" if maps.get(k) else "RULE-F02" if key == k else "RULE-F03"
            if suffix and not key:
                key = lookup.get(column(suffix[1]))
                rule = "RULE-F04"
            if not key:
                unknown.append(k)
                issues.append("unmapped_field:" + k)
                continue
            if key in f:
                unknown.append(k)
                issues.append("field_collision:" + k)
                continue
            if suffix:
                row.setdefault("header_units", {})[key] = suffix[2].strip()
            val = v.strip() if isinstance(v, str) else v
            if key in ("material", "species"):
                if val in conf["missing_sentinels"] or val is None:
                    val = None
                    rule = "RULE-E07"
                    issues.append("missing_entity")
                elif key == "species":
                    val = conf["species_binomial_aliases"].get(val, val)
                    rule = "RULE-E02"
                    if re.match(r"^[A-Z]\.\s*", val):
                        issues.append("ambiguous_species")
                else:
                    tag = re.sub("[–—−]", "-", str(val)).translate(
                        str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
                    )
                    val = conf["chemical_and_material_aliases"].get(re.sub(r"\s+", "", tag), tag)
                    rule = "RULE-E01"
                for m in conf.get("entity_normalizations") or []:
                    if m.get("field", key) == key and m.get("from") == v:
                        if val != v and val != m["to"]:
                            issues.append("ambiguous_entity")
                            val = v
                            break
                        val = m["to"]
                        rule = "RULE-E09"
                if v in ("Na", "Na+", "NaCl"):
                    val = v
                    rule = "RULE-E03"
            if key == "metric":
                mapped = lookup.get(column(val))
                val = conf.get("metric_aliases", {}).get(
                    val,
                    mapped
                    if mapped in ("rate", "removal", "concentration", "temperature", "pH")
                    else val,
                )
            f[key] = val
            if k != key or val != v:
                changes[k] = [key, val, rule]
            if key == "value":
                row["value_key"] = k
        for key in ("source_document_id", "table_id", "paragraph_id", "row_index"):
            if f.get(key) not in ("", None):
                row[key] = f[key]
        loc = row["paragraph_id"] or row["table_id"]
        require(
            row["source_document_id"] and loc and re.fullmatch(r"\d+", str(row["row_index"])),
            "invalid provenance " + rid,
        )
        require(
            not truth(f.get("in_references"))
            and not re.search(
                r"ref-?list|referencelist|references\b|参考文献",
                " ".join(str(row[k]) for k in ("table_id", "paragraph_id")),
                re.I,
            ),
            "reference provenance",
        )
        row["row_index"] = int(row["row_index"])
        row["paragraph_id_or_table_id"] = loc
        require(
            not re.search(
                r"ref-?list|referencelist|references\b", str(raw.get("section", "")), re.I
            ),
            "reference provenance",
        )
        anchor = {
            k: row[k]
            for k in (
                "source_document_id",
                "paragraph_id",
                "table_id",
                "row_index",
                "asset",
                "row_id",
                "paragraph_id_or_table_id",
            )
        }
        quote = f.get("evidence_quote") or dump(raw)
        require(not re.search(r"<(?:ref-list|ReferenceList)\b", quote, re.I), "reference evidence")
        row.update(
            fields=f,
            issues=issues,
            changes=changes,
            unmapped_fields=unknown,
            provenance_links=[anchor],
            evidence_anchor=anchor,
            evidence_quote=quote,
            logical_table_id=row["table_id"],
        )
        tables[row["table_id"]].append(row)
        if "value" not in f:
            wide = [k for k in ("removal", "rate", "concentration") if k in f]
            if len(wide) == 1:
                k = wide[0]
                f.update(value=f[k], metric=k)
                row["value_key"] = next((a for a, b in changes.items() if b[0] == k), k)
            elif wide:
                issues.append("multiple_value_columns")
    for lock in conf.get("row_provenance_locks") or []:
        r = by_id[lock["row_id"]]
        for k in ("source_document_id", "paragraph_id", "table_id", "row_index"):
            if k in lock:
                require(lock[k] == r[k], "provenance drift")
        if lock.get("quote"):
            require(quote_in_text(lock["quote"], dump(r["raw"])), "quote drift")
    joins = conf.get("table_joins_and_continuations") or []
    cont = {
        j["continuation_table_id"]: j["primary_table_id"]
        for j in joins
        if j.get("continuation_table_id")
    }
    for name, group in tables.items():
        base = cont.get(name, re.sub(r"(?i)[ _(-]*continued\)?\d*", "", str(name)))
        if base != name and (base in tables or name in cont):
            require(
                base in tables and set(tables[base][0]["fields"]) == set(group[0]["fields"]),
                "continuation columns mismatch",
            )
            for r in group:
                r.update(logical_table_id=base, continuation_rule_id="RULE-F06")
    for j in joins:
        if not j.get("supplement_table_id"):
            continue
        side = tables[j["supplement_table_id"]]
        used = set()
        index = defaultdict(list)

        def key(r):
            return tuple(
                str(
                    r.get(k)
                    if k in ("source_document_id", "row_id")
                    else r["fields"].get(k, r["raw"].get(k, ""))
                )
                for k in ["source_document_id"] + list(j.get("join_keys") or ["sample_id"])
            )

        for r in side:
            r["supplement"] = True
            if all(x not in ("", "None") for x in key(r)):
                index[key(r)].append(r)
        for r in rows:
            if r["logical_table_id"] != j["primary_table_id"]:
                continue
            matches = index.get(key(r), [])
            if len(matches) != 1:
                r["issues"].append("ambiguous_join" if matches else "missing_join")
                continue
            s = matches[0]
            used.add(s["row_id"])
            for k in j.get("inherit_fields") or conf["context_dedup_keys"] + ["species"]:
                v = s["fields"].get(k)
                if v not in (None, ""):
                    if r["fields"].get(k) not in (None, "", v):
                        r["issues"].append("join_conflict:" + k)
                    else:
                        r["fields"][k] = v
            r.update(
                joined_from_table_id=s["table_id"],
                joined_row_index=s["row_index"],
                join_rule_id="RULE-F05",
            )
            r["provenance_links"].append(s["evidence_anchor"])
        for s in side:
            if s["row_id"] not in used:
                s["issues"].append("unmatched_join")
    return rows


# END PORTABLE


def _validate_provenance_locks(w, plan, acc):
    locks = as_list(plan.get("row_provenance_locks"))
    if not locks:
        return
    cp = chunks_path(w, write_mode=False)
    if not cp.is_file():
        return
    chunk_rows = lines(cp)
    chunk_index = {}
    for ch in chunk_rows:
        for key_name in ("anchor", "evidence_anchor"):
            k = ch.get(key_name)
            if k:
                chunk_index[k] = ch
    for idx, lk in enumerate(locks):
        if isinstance(lk, dict) and (
            lk.get("evidence_anchor")
            or lk.get("anchor")
            or lk.get("anchors")
            or lk.get("evidence_anchors")
            or lk.get("anchor_quotes")
            or lk.get("sources")
        ):
            for ce in cite_errors(lk, chunk_index):
                acc.add("PROVENANCE_CITATION", ce, path=f"$.row_provenance_locks[{idx}]")


def main():
    a = parser("plan").parse_args()
    w = a.work
    inv = inventory(w)
    acc = ErrorAccumulator("plan")
    plan_path = a.plan or (w / "cleaning_plan.json")
    if not Path(plan_path).is_file():
        acc.add(
            "PLAN_MISSING",
            f"Missing cleaning plan: {plan_path}",
            path="$",
            fix_hint="Emit skeleton and write grounded $W/cleaning_plan.json.",
        )
        write_json(w / "plan_errors.json", acc.to_dict())
        raise AccumulatedValidationError(acc)
    try:
        plan = load(plan_path)
    except Exception as exc:
        acc.add("PLAN_PARSE_ERROR", str(exc)[:240], path="$", fix_hint="Fix JSON syntax in cleaning_plan.json.")
        write_json(w / "plan_errors.json", acc.to_dict())
        raise AccumulatedValidationError(acc)

    schema = load(ROOT / "schemas/cleaning_plan.schema.json")
    validate_against_contract(plan, schema, accumulator=acc)
    for idx, j in enumerate(as_list(plan.get("table_joins_and_continuations"))):
        if isinstance(j, dict) and not (j.get("supplement_table_id") or j.get("continuation_table_id")):
            acc.add(
                "PLAN_JOIN_SCHEMA",
                "Join/continuation entry missing supplement_table_id or continuation_table_id",
                path=f"$.table_joins_and_continuations[{idx}]",
                fix_hint="Use exact keys: primary_table_id + supplement_table_id (join) or primary_table_id + continuation_table_id (continuation).",
            )
    _validate_provenance_locks(w, plan, acc)
    if acc.has_errors:
        write_json(w / "plan_errors.json", acc.to_dict())
        raise AccumulatedValidationError(acc)

    rows = load(w / "raw_records_index.json")
    require(digest(rows) == inv["rows_sha256"], "row index drift")
    try:
        conf = settings(plan, inv["rules"])
        aligned = align(rows, conf)
    except Exception as exc:
        acc.add(
            "PLAN_ALIGNMENT_ERROR",
            str(exc)[:260],
            path="$",
            fix_hint="Verify table_joins_and_continuations, field_mappings (omit table_id if shared with continuation tables), and integer row_index in row_provenance_locks.",
        )
        write_json(w / "plan_errors.json", acc.to_dict())
        raise AccumulatedValidationError(acc)

    write(
        w / "cleaning_plan_lock.json",
        dict(plan=plan, settings=conf, inventory_hash=inventory_hash(inv)),
    )
    publish(w, "aligned_tables.json", aligned, plan)


if __name__ == "__main__":
    run(main)
