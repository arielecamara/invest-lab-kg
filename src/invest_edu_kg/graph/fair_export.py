"""FAIR / semantic export of the knowledge graph (kg.json) to JSON-LD 1.1, RDF Turtle and DCAT.

Reads ``kg.json`` strictly read-only and writes three deterministic files:

* ``kg.jsonld``           JSON-LD 1.1 graph mapped onto W3C vocabularies (PROV-O, DCAT, DCTERMS, schema.org, XSD)
* ``kg.ttl``              RDF Turtle serialization of exactly the same triples (pure Python, no rdflib needed)
* ``dataset_dcat.jsonld`` DCAT ``dcat:Dataset`` FAIR metadata (license, sources, attribution, counts)

``ASSOCIATED_WITH`` edges are modelled only as temporal/contextual associations
(timing and context), never as claims of cause. Output is byte-identical for identical input.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from invest_edu_kg.compliance import EDUCATIONAL_DISCLAIMER, FRED_ATTRIBUTION_TEXT, FRED_TERMS_URL

FAIR_EXPORT_VERSION = "1.0"
SCHEMA_VERSION_LABEL = "v1.2"
MIT_LICENSE_URL = "https://opensource.org/licenses/MIT"

INV_NS = "https://invest-edu-kg.local/ns#"
ID_BASE = "https://invest-edu-kg.local/id/"

PREFIXES: dict[str, str] = {
    "dcat": "http://www.w3.org/ns/dcat#",
    "dcterms": "http://purl.org/dc/terms/",
    "inv": INV_NS,
    "prov": "http://www.w3.org/ns/prov#",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "schema": "https://schema.org/",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
}

JSONLD_CONTEXT: dict[str, Any] = {"@version": 1.1, **{k: v for k, v in PREFIXES.items() if k != "rdf"}}

ASSOCIATION_NATURE = "temporal_contextual"
ASSOCIATION_NOTE = (
    "Temporal/contextual association only: the source was observed within a defined time window "
    "before the price movement. It shows timing and context, not proven cause, and is not investment advice."
)

NODE_TYPE_MAP: dict[str, list[str]] = {
    "Asset": ["schema:FinancialProduct", "prov:Entity", "inv:Asset"],
    "NewsArticle": ["schema:NewsArticle", "prov:Entity", "inv:NewsArticle"],
    "MacroObservation": ["schema:Observation", "prov:Entity", "inv:MacroObservation"],
    "PriceMovement": ["prov:Entity", "inv:PriceMovement"],
    "Source": ["prov:Entity", "inv:Source"],
}

PROPERTY_MAP: dict[str, str] = {
    "title": "dcterms:title",
    "name": "schema:name",
    "url": "schema:url",
    "language": "dcterms:language",
    "published_at_utc": "dcterms:issued",
    "summary": "dcterms:abstract",
}

EDGE_PREDICATE_MAP: dict[str, str] = {
    "ASSOCIATED_WITH": "inv:associatedWith",
    "CITED_IN": "inv:citedIn",
    "OF_ASSET": "inv:ofAsset",
}

OFFICIAL_SOURCES: list[dict[str, str]] = [
    {"name": "FRED\u00ae (Federal Reserve Economic Data), Federal Reserve Bank of St. Louis", "url": "https://fred.stlouisfed.org/"},
    {"name": "GDELT Project", "url": "https://www.gdeltproject.org/"},
    {"name": "Yahoo Finance", "url": "https://finance.yahoo.com/"},
    {"name": "CoinGecko", "url": "https://www.coingecko.com/"},
    {"name": "Official publisher RSS 2.0 feeds (config/rss_feeds.yaml)", "url": "https://www.rssboard.org/rss-specification"},
]

_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LOCAL_RE = re.compile(r"[^A-Za-z0-9_]")


@dataclass(frozen=True, order=True)
class Literal:
    lexical: str
    datatype: str | None = None  # CURIE, e.g. "xsd:dateTime"; None -> plain xsd:string


@dataclass(frozen=True, order=True)
class IRI:
    value: str  # absolute IRI


Triple = tuple[str, str, "IRI | Literal"]


# ---------------------------------------------------------------------------
# IRI helpers
# ---------------------------------------------------------------------------

def node_iri(node_id: str) -> str:
    """Deterministic IRI for a kg.json node id (e.g. ``article:na_1`` -> ``.../id/article/na_1``)."""
    prefix, sep, rest = str(node_id).partition(":")
    if not sep:
        prefix, rest = "node", str(node_id)
    return ID_BASE + quote(prefix, safe="") + "/" + quote(rest, safe="")


def safe_local_name(key: str) -> str:
    """Turtle-safe local name for inv: properties."""
    local = _LOCAL_RE.sub("_", str(key)) or "_"
    if not local[0].isalpha():
        local = "p_" + local
    return local


def escape_iri(iri: str) -> str:
    """Percent-encode characters that are not allowed in a Turtle IRIREF."""
    out = []
    for ch in iri:
        if ord(ch) <= 0x20 or ch in '<>"{}|^`\\':
            out.append("".join(f"%{b:02X}" for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    return "".join(out)


def escape_turtle_string(value: str) -> str:
    """Escape a string for a Turtle double-quoted STRING_LITERAL_QUOTE."""
    table = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}
    out = []
    for ch in value:
        if ch in table:
            out.append(table[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return "".join(out)


def expand_curie(curie: str) -> str:
    prefix, _, local = curie.partition(":")
    return PREFIXES[prefix] + local


# ---------------------------------------------------------------------------
# Value typing
# ---------------------------------------------------------------------------

def _format_double(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "INF" if value > 0 else "-INF"
    text = repr(float(value))
    return text if ("e" in text or "." in text) else text + ".0"


def to_literal(key: str, value: Any) -> Literal | IRI | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return Literal("true" if value else "false", "xsd:boolean")
    if isinstance(value, int):
        return Literal(str(value), "xsd:integer")
    if isinstance(value, float):
        return Literal(_format_double(value), "xsd:double")
    text = str(value)
    if key == "url" and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        return IRI(escape_iri(text))
    if _DATETIME_RE.match(text):
        return Literal(text, "xsd:dateTime")
    if _DATE_RE.match(text):
        return Literal(text, "xsd:date")
    return Literal(text)


# ---------------------------------------------------------------------------
# Graph -> triples
# ---------------------------------------------------------------------------

def load_kg(kg_path: Path) -> tuple[dict[str, Any], bytes]:
    raw = Path(kg_path).read_bytes()  # read-only
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or "nodes" not in data:
        raise ValueError(f"{kg_path} is not a node-link kg.json document")
    return data, raw


def _edges(data: dict[str, Any]) -> list[dict[str, Any]]:
    return list(data.get("links", data.get("edges", [])) or [])


def _schema_version(data: dict[str, Any]) -> str:
    return str((data.get("graph") or {}).get("schema_version", "1.2"))


def derive_generated_at(data: dict[str, Any]) -> str:
    """Deterministic generation time: graph metadata if present, else the latest UTC timestamp in the graph."""
    meta = data.get("graph") or {}
    for key in ("generated_at_utc", "generated_at", "built_at_utc"):
        if isinstance(meta.get(key), str) and _DATETIME_RE.match(meta[key]):
            return meta[key]
    latest = ""
    for node in data.get("nodes", []):
        for k, v in node.items():
            if k.endswith("_utc") and isinstance(v, str) and _DATETIME_RE.match(v) and v > latest:
                latest = v
    return latest or "1970-01-01T00:00:00Z"


def _edge_iri(edge: dict[str, Any], used: set[str]) -> str:
    canon = json.dumps(edge, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:20]
    base = ID_BASE + "edge/" + quote(str(edge.get("type", "EDGE")).lower(), safe="") + "_" + digest
    iri, n = base, 1
    while iri in used:
        n += 1
        iri = f"{base}_{n}"
    used.add(iri)
    return iri


def _org_iri(publisher: str) -> str:
    return ID_BASE + "organization/" + quote(publisher.strip().lower(), safe="")


def build_triples(
    data: dict[str, Any], *, kg_sha256: str, generated_at: str, kg_file_name: str = "kg.json"
) -> list[Triple]:
    rdf_type = "rdf:type"
    triples: set[Triple] = set()
    dataset_iri = ID_BASE + "dataset/invest-edu-kg"
    source_file_iri = ID_BASE + "file/" + quote(kg_file_name, safe="") + "/sha256-" + kg_sha256
    schema_version = _schema_version(data)

    for t in ("prov:Entity", "dcat:Dataset"):
        triples.add((dataset_iri, rdf_type, IRI(expand_curie(t))))
    triples.add((dataset_iri, "dcterms:title", Literal("Invest Lab educational knowledge graph")))
    triples.add((dataset_iri, "prov:generatedAtTime", Literal(generated_at, "xsd:dateTime")))
    triples.add((dataset_iri, "prov:wasDerivedFrom", IRI(source_file_iri)))
    triples.add((dataset_iri, "inv:schemaVersion", Literal("v" + schema_version)))
    triples.add((dataset_iri, "dcterms:license", IRI(MIT_LICENSE_URL)))
    triples.add((dataset_iri, "inv:educationalDisclaimer", Literal(EDUCATIONAL_DISCLAIMER)))
    triples.add((dataset_iri, "inv:fredAttribution", Literal(FRED_ATTRIBUTION_TEXT)))
    triples.add((dataset_iri, "inv:fredTermsOfUse", IRI(FRED_TERMS_URL)))
    triples.add((source_file_iri, rdf_type, IRI(expand_curie("prov:Entity"))))
    triples.add((source_file_iri, "dcterms:title", Literal(kg_file_name)))
    triples.add((source_file_iri, "inv:sha256", Literal(kg_sha256)))

    for node in sorted(data.get("nodes", []), key=lambda n: str(n.get("id"))):
        nid = str(node.get("id"))
        label = str(node.get("label") or node.get("type") or "Node")
        s = node_iri(nid)
        for t in NODE_TYPE_MAP.get(label, ["prov:Entity", "inv:" + safe_local_name(label)]):
            triples.add((s, rdf_type, IRI(expand_curie(t))))
        triples.add((s, "dcterms:identifier", Literal(nid)))
        triples.add((s, "dcterms:isPartOf", IRI(dataset_iri)))
        for key in sorted(node):
            if key in {"id", "label"}:
                continue
            value = node[key]
            pred = PROPERTY_MAP.get(key, "inv:" + safe_local_name(key))
            values = value if isinstance(value, list) else [value]
            for v in values:
                obj = to_literal(key, v)
                if obj is not None:
                    triples.add((s, pred, obj))
        if label == "Source" and isinstance(node.get("publisher"), str) and node["publisher"].strip():
            org = _org_iri(node["publisher"])
            triples.add((org, rdf_type, IRI(expand_curie("prov:Organization"))))
            triples.add((org, "schema:name", Literal(node["publisher"].strip().lower())))
            triples.add((s, "prov:wasAttributedTo", IRI(org)))

    used: set[str] = set()
    edges = sorted(_edges(data), key=lambda e: json.dumps(e, sort_keys=True, ensure_ascii=True, default=str))
    for edge in edges:
        etype = str(edge.get("type") or edge.get("key") or "RELATED_TO")
        src, tgt = node_iri(str(edge.get("source"))), node_iri(str(edge.get("target")))
        pred = EDGE_PREDICATE_MAP.get(etype, "inv:" + safe_local_name(etype))
        triples.add((src, pred, IRI(tgt)))
        if etype == "CITED_IN":
            triples.add((src, "prov:wasDerivedFrom", IRI(tgt)))
        extra = {k: v for k, v in edge.items() if k not in {"source", "target", "type", "key"}}
        if etype == "ASSOCIATED_WITH" or extra:
            e_iri = _edge_iri(edge, used)
            triples.add((e_iri, rdf_type, IRI(expand_curie("prov:Entity"))))
            if etype == "ASSOCIATED_WITH":
                triples.add((e_iri, rdf_type, IRI(expand_curie("inv:TemporalContextualAssociation"))))
                triples.add((e_iri, "inv:associationNature", Literal(ASSOCIATION_NATURE)))
                triples.add((e_iri, "dcterms:description", Literal(ASSOCIATION_NOTE)))
            else:
                triples.add((e_iri, rdf_type, IRI(expand_curie("inv:Relationship"))))
            triples.add((e_iri, "inv:relationshipType", Literal(etype)))
            triples.add((e_iri, "inv:subjectNode", IRI(src)))
            triples.add((e_iri, "inv:objectNode", IRI(tgt)))
            triples.add((e_iri, "dcterms:isPartOf", IRI(dataset_iri)))
            for key in sorted(extra):
                obj = to_literal(key, extra[key])
                if obj is not None:
                    triples.add((e_iri, "inv:" + safe_local_name(key), obj))

    return sorted(triples, key=_triple_sort_key)


def _triple_sort_key(t: Triple) -> tuple[str, str, int, str, str]:
    s, p, o = t
    if isinstance(o, IRI):
        return (s, p, 0, o.value, "")
    return (s, p, 1, o.lexical, o.datatype or "")


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def _compact(iri: str) -> str:
    for prefix, ns in sorted(PREFIXES.items(), key=lambda kv: -len(kv[1])):
        if iri.startswith(ns):
            local = iri[len(ns):]
            if local and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", local):
                return f"{prefix}:{local}"
    return iri


def triples_to_jsonld(triples: list[Triple]) -> dict[str, Any]:
    by_subject: dict[str, dict[str, Any]] = {}
    for s, p, o in triples:
        entry = by_subject.setdefault(s, {"@id": s})
        if p == "rdf:type":
            entry.setdefault("@type", []).append(_compact(o.value))  # type: ignore[union-attr]
            continue
        if isinstance(o, IRI):
            val: Any = {"@id": o.value}
        elif o.datatype:
            val = {"@value": o.lexical, "@type": o.datatype}
        else:
            val = o.lexical
        entry.setdefault(p, []).append(val)
    graph = []
    for s in sorted(by_subject):
        entry = by_subject[s]
        node: dict[str, Any] = {"@id": entry["@id"]}
        if "@type" in entry:
            node["@type"] = sorted(entry["@type"])
        for key in sorted(k for k in entry if not k.startswith("@")):
            vals = entry[key]
            node[key] = vals[0] if len(vals) == 1 else vals
        graph.append(node)
    return {"@context": JSONLD_CONTEXT, "@graph": graph}


def _turtle_object(o: IRI | Literal) -> str:
    if isinstance(o, IRI):
        compact = _compact(o.value)
        return compact if compact != o.value else f"<{escape_iri(o.value)}>"
    text = f'"{escape_turtle_string(o.lexical)}"'
    return f"{text}^^{o.datatype}" if o.datatype else text


def triples_to_turtle(triples: list[Triple]) -> str:
    lines = [f"@prefix {p}: <{ns}> ." for p, ns in sorted(PREFIXES.items())]
    lines.append("")
    current: str | None = None
    block: list[str] = []

    def flush() -> None:
        if current is None:
            return
        lines.append(f"<{escape_iri(current)}>")
        for i, item in enumerate(block):
            end = " ." if i == len(block) - 1 else " ;"
            lines.append(f"    {item}{end}")
        lines.append("")

    for s, p, o in triples:
        if s != current:
            flush()
            current, block = s, []
        pred = "a" if p == "rdf:type" else p
        block.append(f"{pred} {_turtle_object(o)}")
    flush()
    return "\n".join(lines).rstrip("\n") + "\n"


def build_dcat_metadata(data: dict[str, Any], *, kg_sha256: str, generated_at: str) -> dict[str, Any]:
    nodes = data.get("nodes", [])
    edges = _edges(data)
    node_counts = Counter(str(n.get("label") or n.get("type") or "Node") for n in nodes)
    edge_counts = Counter(str(e.get("type") or e.get("key") or "RELATED_TO") for e in edges)
    window_counts = Counter(
        str(e.get("window")) for e in edges if str(e.get("type")) == "ASSOCIATED_WITH" and e.get("window")
    )
    schema_version = _schema_version(data)

    def breakdown(counter: Counter[str], kind: str) -> list[dict[str, Any]]:
        return [
            {"@type": "inv:TypeCount", kind: name, "inv:count": {"@value": str(counter[name]), "@type": "xsd:integer"}}
            for name in sorted(counter)
        ]

    return {
        "@context": JSONLD_CONTEXT,
        "@id": ID_BASE + "dataset/invest-edu-kg",
        "@type": ["dcat:Dataset", "prov:Entity"],
        "dcterms:title": "Invest Lab educational knowledge graph",
        "dcterms:description": (
            "Educational knowledge graph linking gold (XAU) and Bitcoin (BTC) daily price movements with "
            "news articles, official macro releases and their sources through time-windowed, "
            "temporal/contextual associations. " + EDUCATIONAL_DISCLAIMER
        ),
        "dcterms:license": {"@id": MIT_LICENSE_URL},
        "dcterms:conformsTo": {"@id": "https://www.w3.org/TR/json-ld11/"},
        "dcterms:issued": {"@value": generated_at, "@type": "xsd:dateTime"},
        "prov:generatedAtTime": {"@value": generated_at, "@type": "xsd:dateTime"},
        "dcat:keyword": ["education", "knowledge graph", "gold", "bitcoin", "macroeconomics", "news", "FAIR"],
        "inv:schemaVersion": "v" + schema_version,
        "inv:kgSchemaVersion": schema_version,
        "inv:fairExportVersion": FAIR_EXPORT_VERSION,
        "inv:sourceGraphSha256": kg_sha256,
        "inv:educationalDisclaimer": EDUCATIONAL_DISCLAIMER,
        "inv:associationModel": ASSOCIATION_NOTE,
        "inv:fredAttribution": FRED_ATTRIBUTION_TEXT,
        "inv:fredTermsOfUse": {"@id": FRED_TERMS_URL},
        "dcterms:source": [
            {"@type": "prov:Organization", "schema:name": s["name"], "schema:url": {"@id": s["url"]}}
            for s in OFFICIAL_SOURCES
        ],
        "dcat:distribution": [
            {
                "@type": "dcat:Distribution",
                "dcterms:title": "Knowledge graph as JSON-LD 1.1",
                "dcat:downloadURL": {"@id": "kg.jsonld"},
                "dcat:mediaType": "application/ld+json",
                "dcterms:license": {"@id": MIT_LICENSE_URL},
            },
            {
                "@type": "dcat:Distribution",
                "dcterms:title": "Knowledge graph as RDF Turtle",
                "dcat:downloadURL": {"@id": "kg.ttl"},
                "dcat:mediaType": "text/turtle",
                "dcterms:license": {"@id": MIT_LICENSE_URL},
            },
        ],
        "inv:nodeCount": {"@value": str(len(nodes)), "@type": "xsd:integer"},
        "inv:edgeCount": {"@value": str(len(edges)), "@type": "xsd:integer"},
        "inv:nodeCountByType": breakdown(node_counts, "inv:nodeType"),
        "inv:edgeCountByType": breakdown(edge_counts, "inv:edgeType"),
        "inv:associationCountByWindow": breakdown(window_counts, "inv:window"),
    }


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _dump_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def export_fair(kg_path: Path, output_dir: Path) -> dict[str, Any]:
    """Read kg.json (read-only) and write kg.jsonld, kg.ttl and dataset_dcat.jsonld into output_dir."""
    kg_path = Path(kg_path)
    output_dir = Path(output_dir)
    data, raw = load_kg(kg_path)
    kg_sha256 = hashlib.sha256(raw).hexdigest()
    generated_at = derive_generated_at(data)
    triples = build_triples(data, kg_sha256=kg_sha256, generated_at=generated_at, kg_file_name=kg_path.name)

    output_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "kg.jsonld": _dump_json(triples_to_jsonld(triples)),
        "kg.ttl": triples_to_turtle(triples),
        "dataset_dcat.jsonld": _dump_json(build_dcat_metadata(data, kg_sha256=kg_sha256, generated_at=generated_at)),
    }
    for name, text in files.items():
        _write_atomic(output_dir / name, text)

    return {
        "kg_path": str(kg_path),
        "output_dir": str(output_dir),
        "files": sorted(files),
        "schema_version": "v" + _schema_version(data),
        "generated_at_utc": generated_at,
        "source_sha256": kg_sha256,
        "node_count": len(data.get("nodes", [])),
        "edge_count": len(_edges(data)),
        "triple_count": len(triples),
    }
