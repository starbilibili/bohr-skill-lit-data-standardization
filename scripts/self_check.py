from consistency_auditor import *
from lit_data_inventory import xml_content
import py_compile

sys.path.insert(0, str(ROOT / "examples"))
from run_minimal_demo import demo


def make_pdf(
    filters="",
    rev=0,
    bits=40,
    inline=False,
    scan=False,
    content="Evidence from readable archived literature",
):
    raw = b"BT /F1 12 Tf 40 400 Td (" + content.encode() + b") Tj ET"
    if "Flate" in filters:
        raw = zlib.compress(raw)
    if "ASCII85" in filters:
        raw = base64.a85encode(raw, adobe=True)[2:]
    extra = b""
    if rev:
        owner = b"Z" * 32
        fid = b"ABCD"
        n = bits // 8
        key = md5(PAD + owner + (-4).to_bytes(4, "little", signed=True) + fid)[:n]
        check = rc4(key, PAD)
        if rev == 3:
            for _ in range(50):
                key = md5(key)[:n]
            check = md5(PAD + fid)
            for i in range(20):
                check = rc4(bytes(x ^ i for x in key), check)
            check += bytes(16)
        raw = decrypt_stream(key, 4, 0, raw, len(raw))
        enc = f"<< /Filter /Standard /R {rev} /V {rev - 1} /O <{owner.hex()}> /P -4 /U <{check.hex()}> >>"
        extra = (
            ("" if inline else "5 0 obj " + enc + " endobj\n")
            + "trailer << /Encrypt "
            + (enc if inline else "5 0 R")
            + f" /ID [<{fid.hex()}> <{fid.hex()}>] >>"
        ).encode()
    return (
        b"""%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj
4 0 obj << """
        + (b"/Subtype /Image " if scan else b"")
        + (("/Filter " + filters + " ") if filters else "").encode()
        + b"/Length 12 0 R >>\nstream\n"
        + raw
        + b"\nendstream\nendobj\n12 0 obj "
        + str(len(raw)).encode()
        + b" endobj\n"
        + extra
        + b"\n%%EOF"
    )


def probes(tmp, stdlib=True):
    checks = []

    def test(name, ok):
        require(ok, name)
        checks.append(name)

    p = tmp / "probe.xlsx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(
            "xl/styles.xml",
            '<styleSheet><numFmts><numFmt numFmtId="170" formatCode="[Red]0.00"/></numFmts><cellXfs><xf numFmtId="170"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><row><c><v>42</v></c><c s="1" t="str"><v>43</v></c><c s="1" t="e"><v>44</v></c><c t="s"><v/></c><c s="1"><v>45000</v></c></row></worksheet>',
        )
    test("xlsx", list(xlsx(p))[0][1][0] == ["42", "43", "44", "", "2023-03-15"])
    db = tmp / "probe.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE data(id INTEGER PRIMARY KEY AUTOINCREMENT, ion TEXT)")
    con.execute("INSERT INTO data(ion) VALUES ('Na')")
    con.commit()
    con.close()
    h = sha(db)
    test("sqlite", list(sqltables(db)) == [("data", [["id", "ion"], ["1", "Na"]])] and h == sha(db))
    test("sodium", "Na" not in MISSING and "NA" in MISSING)
    p = tmp / "probe.pdf"
    for rev, bits in ((2, 40), (3, 40), (3, 128)):
        for inline in (True, False):
            write(p, make_pdf(rev=rev, bits=bits, inline=inline))
            x = extract_pdf(p, stdlib)
            test(
                f"encrypted {rev}/{bits}/{inline}",
                x["encrypted"] and "readable" in txt(x["pages"]),
            )
    for filters in ("/ASCII85Decode", "[/ASCII85Decode /FlateDecode]"):
        write(p, make_pdf(filters))
        test(filters, "readable" in txt(extract_pdf(p, stdlib)["pages"]))
    write(p, make_pdf(content="Literal in text trailer << /Encrypt 9 0 R >>"))
    test("trailer", not extract_pdf(p, stdlib)["encrypted"])
    write(p, make_pdf(content="Visible evidence with enough readable symbols (cid:12)"))
    test("glyph", "partial_glyph_loss" in extract_pdf(p, stdlib)["issues"])
    write(p, make_pdf(scan=True))
    test("scan", extract_pdf(p, stdlib)["status"] == "unextractable_scan_layer")

    from unittest.mock import patch

    write(
        p,
        make_pdf().replace(
            b"/Contents", b"/Resources << /Font << /F1 << /Subtype /Type0 >> >> >> /Contents"
        ),
    )
    with patch(
        "common.subprocess.run",
        return_value=subprocess.CompletedProcess(
            [], 0, b"Recoverable literature text from external reader"
        ),
    ) as reader:
        pdf = extract_pdf(p, False)
        test(
            "missing cmap recovery",
            reader.called
            and "Recoverable" in txt(pdf["pages"])
            and "missing_cmap" in pdf["issues"],
        )
        test("stdlib rejects unmapped", not extract_pdf(p, True)["pages"])
    test(
        "bib",
        list(bib_entries('@string{name="Lee"}\n@article{X, author=name, date-added={2020}}', []))[
            0
        ]["date-added"]
        == "2020",
    )
    test("ris", not list(ris_entries("bad ris")))

    test(
        "health", not FAULTS.search("not_corrupt success complete") and FAULTS.search("empty_table")
    )
    for encoding in ("utf-8-sig", "utf-16", "utf-32", "gb18030"):
        test(encoding, decode("测试".encode(encoding))[0] == "测试")
    test("negation", not overclaim_scan("不能据 Fig. 1 与 Eq. 1 判定单位换算已解决所有冲突"))
    test("overstatement", overclaim_scan("单位换算已解决科学冲突"))
    test("numbers", verify_cleaning_numbers("输入总行数 2024", {"total_input_rows": 11}))
    test("brief", brief_fits("甲" * 350))
    test("control", not xml_content("<article><ref-list><p>DECOY</p></ref-list></article>", "x")[0])
    for s in ["NA", "ND (<0.05)", "BLOD", "<LOD", "< LOQ", "—"]:
        test(s, parse_value(s, "g/L", "mg/L", None, {}, RULES)["standardized_value"] is None)
    for v, u, t, answer in [
        ("2.40", "h^-1", "min^-1", ".04"),
        ("25", "degC", "K", "298.15"),
        ("3", "mg/(g·h)", "ug/(g·min)", "50"),
    ]:
        test(u, D(parse_value(v, u, t, None, {}, RULES)["standardized_value"]) == D(answer))
    return len(checks)


HARNESS_CORE_SHA256 = {
    "__init__.py": "90ea97620f298bf416a792dee6eaeaaf919340cdd73013fc4abb905eaa049290",
    "bootstrap_skeleton.py": "b777eaa189699fbe677c0496f7d315021f1527df064d398a6744f1993492cd9c",
    "bounded_io.py": "7af7984494955290464b05e551c456286e09875888523e54d1285b94d19c6b52",
    "common_schema.py": "cba8bc947aaa68f85d9338d211602df5c7a0352501376828ebbab35e52df0620",
    "error_accumulator.py": "09f940d2bcde278ad8289bea6074b2e3be6fb4ed36355339e175dfc1a4574ba3",
    "skill_runner.py": "ea0f8f94622b53908298d5887a247fa1d1a4cc2581146f1719b381995b98de86",
}


def package(root, strict=False):
    files = []
    size = 0
    allowed_ext = {".md", ".py", ".json", ".yaml", ".yml", ".csv", ".bib", ".txt", ".tex"}
    for p in [root, *root.rglob("*")]:
        require(
            not p.is_symlink() and p.name not in (".git", ".DS_Store", "__pycache__"),
            "unexpected entry " + p.name,
        )
        require(
            stat.S_IMODE(p.stat().st_mode) == (0o755 if p.is_dir() else 0o644),
            "permission " + p.name,
        )
        if p.is_dir():
            continue
        require(
            p.name == "LICENSE" or p.suffix in allowed_ext,
            "extension " + p.name,
        )
        content = p.read_bytes()
        require(0 < len(content) <= 500000 and b"\0" not in content, "file size or NUL")
        s = content.decode("utf8")
        require(
            not re.search(
                r"/(?:Users|home|personal)/|\b[A-Za-z]:\\|code[x][\w.-]*\.jsonl|gh[pousr]_[a-zA-Z0-9]{28,}|sk-[A-Za-z0-9_-]{24,}|[\w.-]+@[\w.-]+\.[a-z]{2,}",
                s,
            ),
            "private string " + p.name,
        )
        if p.parent.name == "sample_outputs":
            require("ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY" in s, "example label")
        files.append(p)
        size += len(content)
    url = root / "GITHUB_URL.txt"
    expected_count = 42 + int(url.is_file())
    require(size <= 2000000 and len(files) == expected_count and len(files) <= 50, "package size/count")
    require((root / "scripts/skill_runner.py").is_file(), "missing skill_runner.py")
    for name, expected_sha in HARNESS_CORE_SHA256.items():
        hp = root / "scripts/harness_core" / name
        require(hp.is_file() and sha(hp) == expected_sha, "harness_core sha mismatch " + name)
    if strict or url.is_file():
        require(
            url.is_file()
            and url.read_text().splitlines()[0]
            == "https://github.com/starbilibili/bohr-skill-lit-data-standardization",
            "invalid GitHub URL",
        )
    skill = (root / "SKILL.md").read_text()
    doc = (root / "SUBMISSION.md").read_text()
    require(
        len(skill.encode("utf-8")) <= 6800
        and len(skill.splitlines()) <= 200
        and estimate_tokens(skill) < 3000
        and skill.startswith("---\nname: lit-data-cleaning-standardization\ndescription: "),
        "SKILL budget",
    )
    require(
        50 <= len(doc.splitlines()) <= 70
        and re.findall(r"^## .+", doc, re.M) == ["## 好任务", "## 好作品", "## 好效果"],
        "submission structure",
    )
    return len(files), size


def main():
    p = argparse.ArgumentParser()
    for flag in ("stdlib-only", "strict-github"):
        p.add_argument("--" + flag, action="store_true")
    a = p.parse_args()
    count, size = package(ROOT, a.strict_github)
    require(count == 42 + int((ROOT / "GITHUB_URL.txt").is_file()), "file count")
    with tempfile.TemporaryDirectory() as t:
        d = Path(t).resolve()
        for f in ROOT.rglob("*.py"):
            py_compile.compile(str(f), cfile=str(d / (f.name + "c")), doraise=True)
        cp = d / "copy"
        shutil.copytree(ROOT, cp)
        link = cp / "GITHUB_URL.txt"
        link.unlink(missing_ok=True)
        package(cp)
        for value in (None, "invalid"):
            if value:
                write(link, value)
            try:
                package(cp, True)
            except ValueError:
                pass
            else:
                raise ValueError("invalid URL accepted")
        write(link, "https://github.com/starbilibili/bohr-skill-lit-data-standardization\n")
        package(cp, True)
        n = probes(d)
        hashes = []
        for mode in [True] if a.stdlib_only else [False, True]:
            i, w, o, r = demo(d / str(mode), mode)
            require(not list(w.rglob("*.jsonl")) and not list(o.rglob("*.jsonl")), "runtime jsonl output")
            b = r["conservation_summary"]
            require(
                b["dedup_merged_rows"] == 1
                and b["suspected_conflict_review_count"] == 1
                and b["physical_out_of_bounds_count"] == 1,
                "classification",
            )
            require(
                all(
                    x["standardized_value"] is None
                    for x in r["standardized_records"]
                    if x["row_id"] in ("A2", "A3", "B4", "C4")
                ),
                "imputation",
            )
            hashes.append(fingerprint(r))
        require(len(set(hashes)) == 1, "mode drift")
        skill_text = (ROOT / "SKILL.md").read_text("utf-8")
        print(
            dump(
                dict(
                    files=count,
                    bytes=size,
                    probes=n,
                    modes=len(hashes),
                    gates=8,
                    core_sha256=hashes[0],
                    skill_bytes=len(skill_text.encode("utf-8")),
                    skill_lines=len(skill_text.splitlines()),
                    skill_tokens_est=estimate_tokens(skill_text),
                )
            )
        )


if __name__ == "__main__":
    run(main)
