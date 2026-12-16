from common import *

# BEGIN PORTABLE
D = Decimal
NUM = r"[+-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)(?:[eE][+-]?\d+)?"


def number(s, locale=None):
    if not locale and ("," in s or re.fullmatch(r"[+-]?[1-9]\d{0,2}\.\d{3}", s)):
        raise ValueError("ambiguous_number_locale")
    if locale in ("EU_comma_decimal", "EU", "de"):
        s = s.translate(str.maketrans(".,", ",."))
    elif locale not in (None, "", "US_dot_decimal", "US", "en"):
        raise ValueError("ambiguous_number_locale")
    if not re.fullmatch(r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?", s):
        raise ValueError("ambiguous_number_locale")
    v = D(s.replace(",", ""))
    if abs(v.adjusted()) > 500:
        raise ValueError("unsupported_exponent")
    return v


def unit(s):
    s = (
        str(s or "")
        .strip()
        .replace("μ", "u")
        .replace("µ", "u")
        .replace("°C", "degC")
        .replace("℃", "degC")
        .replace("％", "%")
        .replace("−", "-")
        .replace("⁻¹", "^-1")
    )
    s = re.sub(r"^(h|min|s)-1$", r"\1^-1", s)
    s = re.sub(r"^(.*?)[ ·]([mLu]?L?|g|mol)\^?-1$", r"\1/\2", s)
    s = re.sub(r"\s+", "", s)
    return {
        "1/h": "h^-1",
        "1/min": "min^-1",
        "1/s": "s^-1",
        "mg/l": "mg/L",
        "g/l": "g/L",
        "mg/(g*h)": "mg/(g·h)",
        "ug/(g*min)": "ug/(g·min)",
    }.get(s, s)


def dimension(s, c):
    units = c["unit_dimensions_and_conversions"]
    if s in units:
        kind, ratio = units[s]
        a, _, b = str(ratio).partition("/")
        return kind, D(a), D(b or 1)
    m = re.fullmatch(r"([kmunp])(g|m|g/L|mol/L|J/mol|g/mL|g/g)", s)
    if m:
        base = {"g/mL": (3, 1000), "g/g": (13, 1000)}.get(m[2])
        k, a, b = (*base, 1) if base else dimension(m[2], c)
        return k, D(a) * D(10) ** dict(k=3, m=-3, u=-6, n=-9, p=-12)[m[1]], D(b)
    raise ValueError("unknown_unit")


def transform(src, dst, f, c):
    i, a, b = dimension(src, c)
    j, x, y = dimension(dst, c)
    if "ppm" in (src, dst) and src != dst and not truth(c.get("ppm_equivalent_mg_L", False)):
        raise ValueError("ppm_basis_required")
    if i != j:
        if {i, j} != {3, 4}:
            raise ValueError("incompatible_dimension")
        mw = f.get("mw") or f.get("molecular_weight")
        if not mw or D(str(mw)) <= 0:
            raise ValueError("unconvertible_missing_mw")
        if i == 3:
            b *= D(str(mw))
        else:
            a *= D(str(mw))
        i = 19
    if (
        i == 7
        and src != dst
        and (f.get("fraction_scale") or c.get("fraction_scale")) in (None, False, "false", "0", "")
    ):
        raise ValueError("fraction_scale_required")
    if i == 8 and truth(f.get("delta")):
        i = 9
    off = D("273.15") * ((src == "degC") - (dst == "degC")) if i == 8 else D(0)
    return a * y, b * x, off, f"RULE-U{i:02}"


def parse_value(raw, src, dst, locale, f, c):
    z = dict(
        raw_value=raw,
        raw_unit=src,
        target_unit=unit(dst),
        numeric_central=None,
        standardized_value=None,
        zero_imputed=False,
        conversion_rule_id=None,
        conversion_formula=None,
        precision_sigfigs=None,
    )
    s = (
        ("" if raw is None else str(raw))
        .strip()
        .replace("−", "-")
        .replace("≤", "<=")
        .replace("≥", ">=")
    )

    def finish(state, rule):
        z.update(value_status=state, value_parse_status=state, rule_id=rule)
        return z

    if s in c["missing_sentinels"] and s != "Na":
        return finish("missing_value", "RULE-V05")
    try:
        vals = {}
        suffix = ""
        status = "exact_unit_converted"
        rule = "RULE-V11"
        cens = re.fullmatch(
            r"(N\.?D\.?|BLOD|BLOQ|<\s*LO[QD]|>\s*ULOQ)?\s*\(?\s*([<>]=?)?\s*("
            + NUM
            + r")?\s*\)?\s*(.*?)",
            s,
            re.I,
        )
        if cens and (cens[1] or cens[2]):
            tag, op, bound, suffix = cens.groups()
            tag = (tag or "").upper()
            status = "censored_nd_blod"
            rule = "RULE-V06"
            z.update(
                censored_flag="not_detected"
                if tag.startswith("N")
                else "above_uloq"
                if (op or tag).startswith(">")
                else "below_loq"
                if "LOQ" in tag
                else "below_lod",
                bound_operator=op or (">" if tag.startswith(">") else "<"),
            )
            if bound:
                vals["detection_limit_value"] = number(bound, locale)
            else:
                if suffix:
                    z["raw_unit"] = suffix
                return finish(status, rule)
        else:
            bracket = re.fullmatch(r"\[\s*(" + NUM + r")\s*[,;]\s*(" + NUM + r")\s*\]\s*(.*)", s)
            pair = re.fullmatch(
                "(" + NUM + r")\s*(±|\+/-|\(|-|–|—|to)\s*(" + NUM + r")\)?\s*(.*)", s
            )
            one = re.fullmatch("(" + NUM + r")\s*(.*)", s)
            if bracket or pair and pair[2] in ("-", "–", "—", "to"):
                lo, hi, suffix = bracket.groups() if bracket else (pair[1], pair[3], pair[4])
                vals = dict(range_low=number(lo, locale), range_high=number(hi, locale))
                if vals["range_low"] > vals["range_high"]:
                    raise ValueError("reversed_interval")
                status = "interval"
                rule = "RULE-V08"
            elif one:
                suffix = one[2]
                center = number(one[1], locale)
                z.update(
                    numeric_central=str(center), precision_sigfigs=len(center.as_tuple().digits)
                )
                vals["standardized_value"] = center
                if pair:
                    suffix = pair[4]
                    status = "mean_plus_minus_error"
                    rule = "RULE-V10" if pair[2] == "(" else "RULE-V09"
                    vals["uncertainty_value"] = number(pair[3], locale)
                    if vals["uncertainty_value"] < 0:
                        raise ValueError("negative_uncertainty")
                    basis = re.search(r"\b(SD|SE|CI)\b", suffix)
                    z["uncertainty_basis"] = f.get("uncertainty_basis") or (
                        basis[1] if basis else "unreported_error_basis"
                    )
                    if basis:
                        suffix = suffix.replace(basis[1], "").strip(" ()")
            else:
                raise ValueError("invalid_value")
        suffix = suffix.strip().rstrip(")")
        if "(" in suffix and not ")" in suffix:
            suffix += ")"
        if suffix and src and unit(suffix) != unit(src):
            raise ValueError("unit_conflict")
        src = suffix or src
        dst = unit(dst or src)
        z.update(raw_unit=src, target_unit=dst)
        if status == "censored_nd_blod":
            z["raw_detection_limit"] = str(vals["detection_limit_value"])
        if status == "interval":
            z["raw_interval"] = [str(vals[k]) for k in ("range_low", "range_high")]
        if status == "mean_plus_minus_error":
            z["raw_uncertainty"] = str(vals["uncertainty_value"])
        a, b, off, uid = transform(unit(src), dst, f, c)
        z.update(
            conversion_rule_id=uid,
            conversion_formula=f"x * {a} / {b} + {off} (error offset 0)",
            precision=28,
        )
        converted = {
            k: v * a / b + (0 if k == "uncertainty_value" else off) for k, v in vals.items()
        }
        if "range_low" in converted:
            converted["interval_midpoint"] = (converted["range_low"] + converted["range_high"]) / 2
        z.update({k: str(v) for k, v in converted.items()})
        return finish(status, rule)
    except (ValueError, DecimalException) as e:
        msg = str(e) if isinstance(e, ValueError) else "invalid_value"
        return finish(
            msg,
            {
                "unknown_unit": "RULE-U10",
                "incompatible_dimension": "RULE-U12",
                "unconvertible_missing_mw": "RULE-U11",
                "fraction_scale_required": "RULE-U20",
                "ambiguous_number_locale": "RULE-V04",
            }.get(msg, "RULE-V12"),
        )


def standardize(rows, c):
    rows = copy.deepcopy(rows)
    for r in rows:
        f = r["fields"]
        doc = r["source_document_id"]
        m = f.get("metric")
        policy = c.get("number_locale_policy") or c.get("number_locale") or {}
        locale = f.get("number_locale") or (
            policy.get(doc, policy.get(r["asset"], policy.get("default")))
            if isinstance(policy, dict)
            else policy
        )
        r["number_locale"] = locale
        if "value" not in f:
            r.update(value_status="context_only", standardized_value=None)
            if not r.get("supplement"):
                r["issues"].append("no_value_mapping")
            continue
        src = (
            f.get("unit")
            or r.get("header_units", {}).get("value")
            or (
                None
                if re.search(r"\d\s*(?![eE][+-]?\d)[a-zA-Z%μ°]", str(f.get("value", "")))
                else r["metadata"].get("unit")
            )
        )
        dst = f.get("target_unit") or c.get("target_units", {}).get(m)
        raw = r["raw"][r["value_key"]]
        z = parse_value(raw, src, dst, locale, f, c)
        if z["conversion_rule_id"] and z["standardized_value"] is not None:
            a, b, offset, _ = transform(unit(z["raw_unit"]), z["target_unit"], f, c)
            recomputed = D(z["numeric_central"]) * a / b + offset
            require(
                abs(D(z["standardized_value"]) - recomputed) <= D("1e-9"),
                "unit recalculation mismatch",
            )
        r.update(z)
        if r["value_status"] not in ("exact_unit_converted", "mean_plus_minus_error", "interval"):
            r["issues"].append(r["value_status"])
        r["changes"][r["value_key"]] = ["value", z, z["conversion_rule_id"] or z["rule_id"]]
    return rows


# END PORTABLE


def main():
    a = parser().parse_args()
    w = a.work
    inventory(w)
    lock = load(w / "cleaning_plan_lock.json")
    rows = load(w / "aligned_tables.json")
    publish(w, "standardized_values.json", standardize(rows, lock["settings"]), lock)


if __name__ == "__main__":
    run(main)
