#!/usr/bin/env python3
"""Generate fields/<DataProduct>.json for the page's query builder.

Reads the public Euclid data-model schema JSON (no authentication needed) and
writes one small file per data product with its queryable XML field paths.
The page is served over HTTPS and the schema host is HTTP-only, so the page
cannot read the schema directly.
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_MODEL_URL = "http://st-dm.pages.euclid-sgs.uk/ST_DataModel/10.0.2/"
DOC_LIMIT = 160

# The schema JSON leaves ProductId unexpanded; EAS queries use these sub-fields.
PRODUCT_ID_FIELDS = [
    ["Header.ProductId.LimitedString", "string", "Unique product identifier (use like* wildcards for patterns)."],
    ["Header.ProductId.ObjectId", "string", "EAS object identifier of the product."],
]


def fetch(url, cache_dir, delay):
    cache_path = cache_dir / re.sub(r"[^A-Za-z0-9._-]", "_", url.rsplit("/", 1)[-1])
    if cache_path.is_file():
        return cache_path.read_bytes()
    time.sleep(delay)
    with urllib.request.urlopen(url, timeout=60) as response:
        payload = response.read()
    cache_path.write_bytes(payload)
    return payload


def product_names(options_js):
    return sorted(set(re.findall(r'name:\s*"(Dpd[A-Za-z0-9_]+)"', options_js)))


def index_schemas(file_list, cache_dir, delay):
    """Map lower-case root element name (e.g. dpdviscalibratedquadframe) to its schema JSON."""
    schemas = {}
    for entry in file_list:
        schema = json.loads(fetch(DATA_MODEL_URL + "converted/" + entry["filename"], cache_dir, delay))
        schemas.setdefault(str(schema.get("name", "")).lower(), (entry["filename"], schema))
    return schemas


def flatten(node, prefix=""):
    """Return [path, type, documentation] for every leaf below node."""
    leaves = []
    for child in node.get("children") or []:
        path = f"{prefix}.{child['name']}" if prefix else child["name"]
        if child.get("children"):
            leaves.extend(flatten(child, path))
        else:
            doc = " ".join(str(child.get("documentation") or "").split())
            leaves.append([path, str(child.get("type") or ""), doc[:DOC_LIMIT]])
    return leaves


def build_fields(schema):
    fields = []
    seen = set()
    for path, type_name, doc in flatten(schema):
        if path == "Header.ProductId":
            continue
        if path not in seen:
            seen.add(path)
            fields.append([path, type_name, doc])
    return PRODUCT_ID_FIELDS + fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", default=str(ROOT / ".cache" / "field-catalogue"))
    parser.add_argument("--out-dir", default=str(ROOT / "fields"))
    parser.add_argument("--delay", type=float, default=0.25, help="seconds between uncached requests")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir)
    out_dir = Path(args.out_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    products = product_names((ROOT / "data-product-options.js").read_text())
    file_list = json.loads(fetch(DATA_MODEL_URL + "converted/fileList.json", cache_dir, 0))
    schemas = index_schemas(file_list, cache_dir, args.delay)

    written = []
    header_only = []
    for product in products:
        match = schemas.get(product.lower())
        if match is None:
            header_only.append(product)
            continue
        schema_name, schema = match
        payload = {"product": product, "schema": schema_name, "fields": build_fields(schema)}
        (out_dir / f"{product}.json").write_text(json.dumps(payload, separators=(",", ":")) + "\n")
        written.append((product, len(payload["fields"])))

    (out_dir / "index.json").write_text(
        json.dumps({"products": [name for name, _ in written]}, separators=(",", ":")) + "\n"
    )

    # Header fields common to nearly every product serve as the fallback list.
    common = next((name for name, _ in written if name == "DpdVisCalibratedQuadFrame"), written[0][0])
    reference = json.loads((out_dir / f"{common}.json").read_text())
    header = [field for field in reference["fields"] if field[0].startswith("Header.")]
    (out_dir / "header.json").write_text(
        json.dumps({"product": "", "schema": "", "fields": header}, separators=(",", ":")) + "\n"
    )

    print(f"wrote {len(written)} product files; {len(header_only)} products without a matching schema")
    if written:
        biggest = max(written, key=lambda item: item[1])
        print(f"largest: {biggest[0]} with {biggest[1]} fields")
    for product in header_only:
        print(f"  header-only: {product}", file=sys.stderr)


if __name__ == "__main__":
    main()
