"""v1.1 FAIR / semantic graph export tests (synthetic fixtures in tmp_path only; never touches data/)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from invest_edu_kg import __main__ as cli
from invest_edu_kg.compliance import EDUCATIONAL_DISCLAIMER, FRED_ATTRIBUTION_TEXT, FRED_TERMS_URL
from invest_edu_kg.graph import fair_export as fe

FRED_TEXT = "This product uses the FRED\u00ae API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."

TRICKY_TITLE = 'Gold "jumps" \\ falls\nagain\t<tag> & caf\u00e9 \u20ac \x01 end'


def synthetic_kg() -> dict:
    return {
        "directed": True,
        "multigraph": True,
        "graph": {"schema_version": "1.2"},
        "nodes": [
            {"id": "asset:BTC", "label": "Asset", "asset_id": "BTC", "name": "Bitcoin", "asset_class": "crypto", "quote_currency": "USD"},
            {"id": "asset:XAU", "label": "Asset", "asset_id": "XAU", "name": "Gold", "asset_class": "commodity", "quote_currency": "USD"},
            {
                "id": "article:na_1", "label": "NewsArticle", "title": TRICKY_TITLE,
                "categories": ["geopolitics", "central_banks_rates"], "primary_category": "geopolitics",
                "published_at_utc": "2024-06-22T00:45:00Z", "occurred_at_utc": None,
                "url": "https://example.org/news/a b?x=1&y=\"2\"", "language": "English", "summary": None,
            },
            {
                "id": "macro:mo_1", "label": "MacroObservation", "series_id": "CPIAUCSL", "name": "CPI",
                "observation_date": "2023-10-01", "observed_at_utc": "2023-10-01T00:00:00Z",
                "released_at_utc": "2023-11-15T00:00:00Z", "realtime_start": "2023-11-14", "realtime_end": "2024-02-08",
                "release_estimated": False, "value": 307.619, "unit": "index", "change_value": None,
            },
            {
                "id": "movement:pm_BTC_1", "label": "PriceMovement", "asset_id": "BTC", "direction": "up",
                "window_start_utc": "2024-06-21T23:59:59Z", "window_end_utc": "2024-06-22T23:59:59Z",
                "start_price": 1.5, "end_price": 2.0, "return_pct": 6.5, "threshold_pct": 5.0,
                "detection_rule": "daily_close_to_close_abs_return_v1",
            },
            {
                "id": "movement:pm_XAU_1", "label": "PriceMovement", "asset_id": "XAU", "direction": "down",
                "window_start_utc": "2023-11-15T23:59:59Z", "window_end_utc": "2023-11-16T23:59:59Z",
                "start_price": 1900.0, "end_price": 1800.0, "return_pct": -5.26, "threshold_pct": 2.0,
                "detection_rule": "daily_close_to_close_abs_return_v1",
            },
            {
                "id": "source:src_1", "label": "Source", "publisher": "example.org", "source_type": "news_article",
                "title": "Source title", "url": "https://example.org/news/a", "published_at_utc": "2024-06-22T00:45:00Z",
                "trust_tier": 2,
            },
        ],
        "links": [
            {"source": "article:na_1", "target": "source:src_1", "type": "CITED_IN", "key": "CITED_IN"},
            {"source": "movement:pm_BTC_1", "target": "asset:BTC", "type": "OF_ASSET", "key": "OF_ASSET"},
            {"source": "movement:pm_XAU_1", "target": "asset:XAU", "type": "OF_ASSET", "key": "OF_ASSET"},
            {
                "source": "article:na_1", "target": "movement:pm_BTC_1", "type": "ASSOCIATED_WITH", "key": "ASSOCIATED_WITH",
                "window": "24h_immediate", "lag_hours": 0.75, "in_window": True, "category_match": True,
                "link_rule": "strict_utc_lookback_24h_v1", "baseline_30d_avg": None, "buildup_ratio": None,
                "buildup_category": None, "days_elevated": None,
            },
            {
                "source": "article:na_1", "target": "movement:pm_XAU_1", "type": "ASSOCIATED_WITH", "key": "ASSOCIATED_WITH",
                "window": "7d_buildup", "lag_hours": 161.25, "in_window": False, "category_match": True,
                "link_rule": "strict_utc_buildup_7d_v1", "baseline_30d_avg": 1.63, "buildup_ratio": 1.94,
                "buildup_category": "geopolitics", "days_elevated": 4,
            },
            {
                "source": "macro:mo_1", "target": "movement:pm_XAU_1", "type": "ASSOCIATED_WITH", "key": "ASSOCIATED_WITH",
                "window": "72h_macro", "lag_hours": 24.0, "in_window": None, "category_match": None,
                "link_rule": "strict_utc_macro_lookback_72h_v1", "baseline_30d_avg": None, "buildup_ratio": None,
                "buildup_category": None, "days_elevated": None,
            },
        ],
    }


@pytest.fixture
def exported(tmp_path: Path):
    kg_path = tmp_path / "in" / "kg.json"
    kg_path.parent.mkdir()
    kg_path.write_text(json.dumps(synthetic_kg()), encoding="utf-8")
    out = tmp_path / "fair"
    before = kg_path.read_bytes()
    summary = fe.export_fair(kg_path, out)
    assert kg_path.read_bytes() == before, "export must not modify kg.json"
    return {
        "kg_path": kg_path,
        "out": out,
        "summary": summary,
        "jsonld": json.loads((out / "kg.jsonld").read_text(encoding="utf-8")),
        "ttl": (out / "kg.ttl").read_text(encoding="utf-8"),
        "dcat": json.loads((out / "dataset_dcat.jsonld").read_text(encoding="utf-8")),
    }


# ---------------------------------------------------------------------------
# Minimal strict Turtle parser (no rdflib dependency) used to validate kg.ttl
# ---------------------------------------------------------------------------

_PN = r"[A-Za-z][A-Za-z0-9_]*"
_TOKEN = re.compile(
    r"\s+"
    r"|(?P<comment>#[^\n]*)"
    r"|(?P<iri><[^<>\"{}|^\x60\\\x00-\x20]*>)"
    r"|(?P<string>\"(?:[^\"\\\n\r]|\\[\"\\nrtbf]|\\u[0-9A-Fa-f]{4}|\\U[0-9A-Fa-f]{8})*\")"
    r"|(?P<datatype>\^\^)"
    r"|(?P<directive>@prefix)"
    r"|(?P<pname>" + _PN + r":(?:" + _PN + r")?)"
    r"|(?P<kw>a(?![A-Za-z0-9_:]))"
    r"|(?P<punct>[;.])"
)


def _unescape(lit: str) -> str:
    body = lit[1:-1]
    out, i = [], 0
    simple = {'"': '"', "\\": "\\", "n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            nxt = body[i + 1]
            if nxt in ("u", "U"):
                n = 4 if nxt == "u" else 8
                out.append(chr(int(body[i + 2 : i + 2 + n], 16)))
                i += 2 + n
                continue
            out.append(simple[nxt])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_turtle(text: str) -> list[tuple]:
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        assert m, f"invalid Turtle near: {text[pos:pos + 40]!r}"
        pos = m.end()
        if m.group(0).isspace() or m.group("comment"):
            continue
        tokens.append((m.lastgroup, m.group(0)))
    prefixes: dict[str, str] = {}
    triples: list[tuple] = []
    i = 0

    def term(idx: int):
        kind, val = tokens[idx]
        if kind == "iri":
            return ("iri", val[1:-1]), idx + 1
        if kind == "pname":
            pfx, local = val.split(":", 1)
            assert pfx in prefixes, f"undeclared prefix {pfx}"
            return ("iri", prefixes[pfx] + local), idx + 1
        if kind == "string":
            lex = _unescape(val)
            if idx + 1 < len(tokens) and tokens[idx + 1][0] == "datatype":
                dt, nxt = term(idx + 2)
                assert dt[0] == "iri"
                return ("lit", lex, dt[1]), nxt
            return ("lit", lex, None), idx + 1
        raise AssertionError(f"unexpected token {val!r}")

    while i < len(tokens):
        if tokens[i] == ("pname", "@prefix") or (tokens[i][0] == "pname" and tokens[i][1] == "@prefix"):
            pass
        kind, val = tokens[i]
        if kind == "directive":
            pfx = tokens[i + 1][1][:-1]
            prefixes[pfx] = tokens[i + 2][1][1:-1]
            assert tokens[i + 3][1] == "."
            i += 4
            continue
        subj, i = term(i)
        assert subj[0] == "iri"
        while True:
            if tokens[i][0] == "kw":
                pred = ("iri", "http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
                i += 1
            else:
                pred, i = term(i)
            obj, i = term(i)
            triples.append((subj[1], pred[1], obj))
            sep = tokens[i][1]
            i += 1
            if sep == ".":
                break
            assert sep == ";", f"expected ; or . got {sep!r}"
    return triples, prefixes  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# JSON-LD
# ---------------------------------------------------------------------------

def test_jsonld_structure_and_context(exported) -> None:
    doc = exported["jsonld"]
    ctx = doc["@context"]
    assert ctx["@version"] == 1.1
    for pfx in ("prov", "dcat", "dcterms", "schema", "xsd", "inv"):
        assert pfx in ctx and ctx[pfx].startswith("http")
    assert isinstance(doc["@graph"], list) and doc["@graph"]
    ids = [n["@id"] for n in doc["@graph"]]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))
    for node in doc["@graph"]:
        assert node["@id"].startswith("http")
        keys = [k for k in node if not k.startswith("@")]
        assert keys == sorted(keys)


def _types(doc) -> set[str]:
    out = set()
    for n in doc["@graph"]:
        t = n.get("@type", [])
        out.update([t] if isinstance(t, str) else t)
    return out


def test_prov_and_schema_types(exported) -> None:
    doc = exported["jsonld"]
    types = _types(doc)
    for t in ("prov:Entity", "prov:Organization", "schema:NewsArticle", "schema:FinancialProduct", "dcat:Dataset"):
        assert t in types
    text = (exported["out"] / "kg.jsonld").read_text(encoding="utf-8")
    assert "prov:wasDerivedFrom" in text
    assert "prov:generatedAtTime" in text
    dataset = next(n for n in doc["@graph"] if n["@id"].endswith("/dataset/invest-edu-kg"))
    assert dataset["prov:generatedAtTime"]["@type"] == "xsd:dateTime"
    assert dataset["inv:schemaVersion"] == "v1.2"
    assert dataset["inv:educationalDisclaimer"] == EDUCATIONAL_DISCLAIMER
    # CITED_IN is provenance: article prov:wasDerivedFrom its source
    art = next(n for n in doc["@graph"] if n.get("dcterms:identifier") == "article:na_1")
    assert art["prov:wasDerivedFrom"]["@id"].endswith("/source/src_1")
    assert art["dcterms:title"] == TRICKY_TITLE
    assert "schema:NewsArticle" in art["@type"]
    # typed literals
    macro = next(n for n in doc["@graph"] if n.get("dcterms:identifier") == "macro:mo_1")
    assert macro["inv:value"] == {"@value": "307.619", "@type": "xsd:double"}
    assert macro["inv:observation_date"] == {"@value": "2023-10-01", "@type": "xsd:date"}
    assert macro["inv:release_estimated"] == {"@value": "false", "@type": "xsd:boolean"}
    src = next(n for n in doc["@graph"] if n.get("dcterms:identifier") == "source:src_1")
    assert src["inv:trust_tier"] == {"@value": "2", "@type": "xsd:integer"}


def test_associations_are_temporal_contextual_never_causal(exported) -> None:
    doc = exported["jsonld"]
    assoc = [n for n in doc["@graph"] if "inv:TemporalContextualAssociation" in n.get("@type", [])]
    assert len(assoc) == 3
    assert sorted(a["inv:window"] for a in assoc) == ["24h_immediate", "72h_macro", "7d_buildup"]
    for a in assoc:
        assert a["inv:associationNature"] == "temporal_contextual"
        assert a["inv:relationshipType"] == "ASSOCIATED_WITH"
    for name in ("kg.jsonld", "kg.ttl", "dataset_dcat.jsonld"):
        text = (exported["out"] / name).read_text(encoding="utf-8").lower()
        assert "causal" not in text, name
    buildup = next(a for a in assoc if a["inv:window"] == "7d_buildup")
    assert buildup["inv:days_elevated"] == {"@value": "4", "@type": "xsd:integer"}


# ---------------------------------------------------------------------------
# DCAT
# ---------------------------------------------------------------------------

def test_dcat_metadata(exported) -> None:
    d = exported["dcat"]
    assert d["@context"]["@version"] == 1.1
    assert "dcat:Dataset" in d["@type"]
    assert d["inv:schemaVersion"] == "v1.2"
    assert d["dcterms:license"]["@id"] == "https://opensource.org/licenses/MIT"
    assert d["inv:fredAttribution"] == FRED_TEXT == FRED_ATTRIBUTION_TEXT
    assert d["inv:fredTermsOfUse"]["@id"] == "https://fred.stlouisfed.org/docs/api/terms_of_use.html" == FRED_TERMS_URL
    assert d["inv:educationalDisclaimer"] == EDUCATIONAL_DISCLAIMER
    for token in ("MiFID II", "MAR", "AFM"):
        assert token in d["inv:educationalDisclaimer"]
    urls = {x["dcat:downloadURL"]["@id"] for x in d["dcat:distribution"]}
    assert urls == {"kg.jsonld", "kg.ttl"}
    assert d["inv:nodeCount"]["@value"] == "7"
    assert d["inv:edgeCount"]["@value"] == "6"
    nodes = {b["inv:nodeType"]: b["inv:count"]["@value"] for b in d["inv:nodeCountByType"]}
    assert nodes == {"Asset": "2", "MacroObservation": "1", "NewsArticle": "1", "PriceMovement": "2", "Source": "1"}
    edges = {b["inv:edgeType"]: b["inv:count"]["@value"] for b in d["inv:edgeCountByType"]}
    assert edges == {"ASSOCIATED_WITH": "3", "CITED_IN": "1", "OF_ASSET": "2"}
    windows = {b["inv:window"]: b["inv:count"]["@value"] for b in d["inv:associationCountByWindow"]}
    assert windows == {"24h_immediate": "1", "72h_macro": "1", "7d_buildup": "1"}
    assert any("FRED" in s["schema:name"] for s in d["dcterms:source"])


# ---------------------------------------------------------------------------
# Turtle
# ---------------------------------------------------------------------------

def _jsonld_triples(doc) -> set[tuple]:
    ctx = doc["@context"]

    def expand(term: str) -> str:
        pfx, _, local = term.partition(":")
        return ctx[pfx] + local if pfx in ctx and not term.startswith("http") else term

    out = set()
    for node in doc["@graph"]:
        s = node["@id"]
        for t in node.get("@type", []):
            out.add((s, "http://www.w3.org/1999/02/22-rdf-syntax-ns#type", ("iri", expand(t))))
        for k, v in node.items():
            if k.startswith("@"):
                continue
            for item in v if isinstance(v, list) else [v]:
                if isinstance(item, dict) and "@id" in item:
                    o = ("iri", item["@id"])
                elif isinstance(item, dict):
                    o = ("lit", item["@value"], expand(item["@type"]))
                else:
                    o = ("lit", item, None)
                out.add((s, expand(k), o))
    return out


def test_turtle_valid_and_matches_jsonld(exported) -> None:
    triples, prefixes = parse_turtle(exported["ttl"])
    for pfx in ("prov", "dcat", "dcterms", "schema", "xsd", "inv"):
        assert pfx in prefixes
    assert len(triples) == len(set(triples))
    assert set(triples) == _jsonld_triples(exported["jsonld"])
    assert "prov:Entity" in exported["ttl"]


def test_turtle_escaping(exported) -> None:
    triples, _ = parse_turtle(exported["ttl"])
    titles = [o[1] for s, p, o in triples if p == fe.PREFIXES["dcterms"] + "title" and o[0] == "lit"]
    assert TRICKY_TITLE in titles
    ttl = exported["ttl"]
    assert '\\"' in ttl and "\\\\" in ttl and "\\n" in ttl and "\\t" in ttl and "\\u0001" in ttl
    assert "caf\u00e9" in ttl
    # URLs with spaces/quotes become IRIs with percent-encoding, never raw spaces
    urls = [o[1] for s, p, o in triples if p == fe.PREFIXES["schema"] + "url"]
    assert any("%20" in u and "%22" in u for u in urls)
    for u in urls:
        assert " " not in u and '"' not in u


def test_escaping_helpers_edge_cases() -> None:
    assert fe.escape_turtle_string('a"b\\c\nd\te\rf\x7fg') == 'a\\"b\\\\c\\nd\\te\\rf\\u007Fg'
    iri = fe.escape_iri('http://x/a b<c>"d{e}|f^g\x60h\\i')
    assert not set(iri) & set(' <>"{}|^\x60\\')
    assert fe.escape_iri("https://example.org/ok/path") == "https://example.org/ok/path"


def test_parser_rejects_broken_turtle(exported) -> None:
    with pytest.raises(AssertionError):
        parse_turtle(exported["ttl"].replace('"', "", 1))


def test_deterministic_output(exported, tmp_path: Path) -> None:
    out2 = tmp_path / "fair2"
    fe.export_fair(exported["kg_path"], out2)
    # shuffled input order must not change output
    kg = synthetic_kg()
    kg["nodes"].reverse()
    kg["links"].reverse()
    (tmp_path / "shuf").mkdir()
    shuffled = tmp_path / "shuf" / "kg.json"
    shuffled.write_text(json.dumps(kg, indent=1), encoding="utf-8")
    out3 = tmp_path / "fair3"
    fe.export_fair(shuffled, out3)
    for name in ("kg.jsonld", "kg.ttl", "dataset_dcat.jsonld"):
        a = (exported["out"] / name).read_bytes()
        assert a == (out2 / name).read_bytes()
        if name == "dataset_dcat.jsonld":
            # dataset_dcat.jsonld records the sha256 of the source bytes, which differs for re-indented input
            da = json.loads(a)
            db = json.loads((out3 / name).read_bytes())
            da.pop("inv:sourceGraphSha256")
            db.pop("inv:sourceGraphSha256")
            assert da == db
        else:
            # triples embed the source sha256 in the prov:wasDerivedFrom file IRI; compare everything else
            strip = lambda b: [ln for ln in b.decode("utf-8").splitlines() if "sha256-" not in ln and "inv:sha256" not in ln]
            assert strip(a) == strip((out3 / name).read_bytes())
    assert not list(exported["out"].glob("*.tmp"))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_export_fair_end_to_end(tmp_path: Path, capsys) -> None:
    kg_path = tmp_path / "kg.json"
    kg_path.write_text(json.dumps(synthetic_kg()), encoding="utf-8")
    out = tmp_path / "out" / "fair"
    rc = cli.main(["export-fair", "--kg-path", str(kg_path), "--output-dir", str(out)])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["node_count"] == 7 and summary["edge_count"] == 6
    assert sorted(p.name for p in out.iterdir()) == ["dataset_dcat.jsonld", "kg.jsonld", "kg.ttl"]
    parse_turtle((out / "kg.ttl").read_text(encoding="utf-8"))

    proc = subprocess.run(
        [sys.executable, "-m", "invest_edu_kg", "export-fair", "--kg-path", str(kg_path), "--output-dir", str(tmp_path / "cli2")],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "cli2" / "kg.ttl").read_bytes() == (out / "kg.ttl").read_bytes()

    rc = cli.main(["export-fair", "--kg-path", str(tmp_path / "missing.json"), "--output-dir", str(tmp_path / "x")])
    assert rc == 2
    assert json.loads(capsys.readouterr().out)["error"] == "kg_not_found"
