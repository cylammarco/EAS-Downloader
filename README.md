# EAS Downloader

Single-page static web app: [cylammarco.github.io/EAS-Downloader](https://cylammarco.github.io/EAS-Downloader/)

## Search and download

Choose an EAS project and data product, then enter an optional query. Leave **Query String** empty to match every product
of that type. Query expressions use `field operator value`, joined with `&`, for example:

```text
Header.DataSetRelease=DR1_R1
```

Supported operators: `=`, `!=`, `>`, `>=`, `<`, `<=`, and `like`. The query builder lists fields from the local
`fields/` catalogue. It falls back to common Header fields for products without a schema in Data Model 10.0.2. EAS can
filter only on fields it indexes.

Run Query submits an asynchronous EAS REST job. It first requests product IDs and data file names in CSV. If that listing
is unsupported or returns an unusable format, the page retries with one full metadata XML job. Transient HTTP/network
failures retry the same safe poll/result request and do not start a duplicate query. REST
queries have no DbView 10,000-row limit. **Maximum Number of Files** optionally trims results in the browser after EAS
returns them; blank means no limit. Large matches can take longer while EAS prepares the complete result; add an indexed
condition to narrow the query. Results show 500 files at a time, with a button to reveal more.

The page displays direct DSS links. Browser ZIP downloads support up to 25 selected data files or 2,000 matching XML
products because ZIP creation uses browser memory. For larger downloads, use the generated Python script. XML requests
use one REST job for all matching products.

## Generated download commands

The **Selected-file download script** panel can generate Python or shell commands for Data, XML, or Both. Data files
remain selected by default. When all data files are selected, the Python script embeds the query and optional file limit;
the script repeats the query when run. When only some files are selected, it embeds their DSS URLs explicitly. XML
downloads always cover all matching products.

The Python script is based on [`download_eas_script.py`](download_eas_script.py). It uses Basic authentication, verifies
TLS by default, resumes partial `.part` files, checks available MD5 checksums, skips existing files, and reuses one
connection per host while downloading a list. It uses one asynchronous REST job for a data-file listing or XML metadata.
If EAS rejects the listing format, it falls back to full product metadata. Transient failures retry safe poll/result reads and
stop without submitting a duplicate metadata job.

Set `EAS_USERNAME` in your environment or provide `--username`. The Python script reads `EAS_PASSWORD` if set and
otherwise prompts securely. Generated shell commands use curl's interactive password prompt. The CLI has no password
argument or password-file option, so passwords stay out of shell history and process listings. The page never embeds
credentials in generated commands.

Examples:

```bash
# Print matching data URLs without downloading files; prompts for password if EAS_PASSWORD is unset.
python3 download_eas_script.py --username USER \
    --data_product DpdVisCalibratedQuadFrame \
    --query "Header.DataSetRelease=DR1_R1" --download data --list_only

# Download at most two data files.
python3 download_eas_script.py --username USER \
    --data_product DpdVisCalibratedQuadFrame \
    --query "Header.DataSetRelease=DR1_R1" --download data --max_files 2

# Download metadata XML only.
python3 download_eas_script.py --username USER \
    --data_product DpdVisCalibratedQuadFrame --download xml
```

CLI options:

- `--project`: EAS project; default `EUCLID`.
- `--download`: `xml`, `data`, or `both`; default `xml`.
- `--xml_output_dir`, `--data_output_dir`: output directories; defaults `eas-xml` and `eas-data`.
- `--max_files`: maximum number of data files; default no limit.
- `--list_only`: run query and print URLs without downloading data files.
- `--poll_interval`: initial asynchronous job poll interval in seconds; default `2`.
- `--job_timeout`: job timeout in seconds; default `3600`.
- `--insecure`: disable TLS verification for EAS and DSS connections.
- `--dssget`: send legacy `Pragma: DSSGET` header to DSS if required by the server.

## Query field catalogue

`fields/index.json` lists products with generated schemas. The query builder loads `fields/<DataProduct>.json` only when
listed there, so products without a schema use `fields/header.json` without a failed product-schema request. To regenerate
the catalogue:

```bash
python3 tools/build_field_catalogue.py
```

The generator downloads public schema files over HTTP and caches them under `.cache/field-catalogue/`. No EAS account or
credentials are used.

## Proxy Worker

Browser requests pass through the Cloudflare Worker at
`https://eas-downloader-proxy.cylammarco.workers.dev` to avoid browser CORS restrictions. The Worker accepts the GitHub
Pages origin and local HTTP origins (`localhost`, `127.0.0.1`, and `::1`). It forwards Basic authentication only to
HTTPS targets on the EAS REST host, its numbered REST job hosts, or the DSS host. It strips `Set-Cookie` and
`WWW-Authenticate` response headers.

The repository's `proxy-worker.js` removes unused CUS XML chunk and legacy DSS header handling. Deploy the Worker for
that cleanup to affect the hosted proxy:

```bash
npx wrangler deploy
```

Deploy in the Cloudflare account that owns the configured Worker. The existing deployed Worker can still serve the new
REST flow before this cleanup is deployed.

For local use, serve this directory over HTTP; do not open `index.html` as a `file://` URL:

```bash
python3 -m http.server 8000
```

Then open [localhost:8000](http://localhost:8000). The field catalogue and Python script are loaded as local files by
the page.

## Checks

```bash
python3 -m unittest discover -s tests
```

Extract the inline page script and check syntax with the VS Code bundled Node executable if `node` is not on `PATH`:

```bash
python3 - <<'PY'
import re
from pathlib import Path

page = Path("index.html").read_text()
Path("/tmp/page_inline.js").write_text(re.findall(r"<script>\n(.*?)</script>", page, re.S)[0])
PY
/home/user/.vscode-server/bin/*/node --check /tmp/page_inline.js
```

## Publish on GitHub Pages

GitHub Pages serves the repository root. Keep `index.html`, `data-product-options.js`, `download_eas_script.py`, and the
`fields/` directory at the root. The configured page URL is
[cylammarco.github.io/EAS-Downloader](https://cylammarco.github.io/EAS-Downloader/).
