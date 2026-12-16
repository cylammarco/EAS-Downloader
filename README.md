# EAS Downloader

Single-page static web app: [cylammarco.github.io/EAS-Downloader](https://cylammarco.github.io/EAS-Downloader/)

## Search and download

Choose an EAS project and data product, then enter an optional query. Leave **Query String** empty to match every product
of that type. Query expressions use `field operator value`, joined with `&`, for example:

```text
Header.DataSetRelease=DR1_R1
```

The [ten-file VIS example](https://cylammarco.github.io/EAS-Downloader/#project=EUCLID&dataProductType=VIS&dataProduct=DpdVisCalibratedQuadFrame&query=Header.DataSetRelease%3DDR1_R1&maximumFiles=10)
prefills the project, product type, product, query and maximum. The URL fragment contains only search parameters.
Opening the link never submits a query. Do not include credentials in a link.

The collapsible query builder supports `=`, `!=`, `>`, `>=`, `<`, `<=`, and `like`. It lists fields from the local
`fields/` catalogue and falls back to common Header fields for products without a schema in Data Model 10.0.2. EAS can
filter only on fields it indexes. Products without a DR1 documentation card link to the DR1 documentation index.

**Maximum Number of Files** controls how the page and the data CLI look up files.

- **1–25** requests only `Header.ProductId.LimitedString` for matching products. A second REST job fetches XML for the
  first N distinct IDs using equality or `includes(...)`. Like Harvester, the downloader reads filenames locally
  from XML. This skips the slow nested `FileName` field query. For VIS frames it uses `Data.DataStorage.DataContainer.FileName`
  so PSF, background and other auxiliary references do not fill the preview. An empty ID result skips the XML job.
  The ID search still covers the full query, so broad filters can take time. Products with missing or shared files
  can yield fewer than N unique links.
- **Blank or larger than 25** uses a single bulk file listing. A larger maximum trims the returned list locally. This
  avoids splitting thousands of IDs across many URLs. Blank returns all files without the DbView 10,000-row cap.

The page shows 500 files at a time. While EAS works, the status identifies the current step and elapsed time for that job.
**Stop Query** stops browser polling. EAS may continue processing a submitted job. A temporary network or HTTP error
retries the same poll or result URL with backoff. If the browser reports that it is offline when a network read
fails, polling pauses immediately. After a stop, timeout or repeated 520 errors, the page keeps the last EAS status,
elapsed time and poll count visible. Leave that tab open and its inputs unchanged.

Once reconnected, choose **Resume Query** in the same tab to check the existing job. Pressing Enter in a login
field also resumes a paused job. The elapsed time includes pauses. **Start New Query** submits a separate job.
Resume requires a job or result URL from EAS and only works while EAS retains the job. Closing or refreshing the
tab or editing the inputs clears the reference. A failed submission is never replayed automatically.
If EAS explicitly rejects the bulk listing fields, the XML fallback uses the same product filter.

The page displays direct DSS links. Browser ZIP downloads support up to 25 selected data files or 2,000 matching XML
products because ZIP creation uses browser memory. For larger downloads, use the generated Python script. XML requests
use one REST job for all matching products.

## Generated download commands

Use **Save Query Script** when you want to download data without first waiting for results in the browser. It
saves `eas_query.py` with the product, project, query and optional file limit. Saving requires no credentials or EAS
requests. Running `python3 eas_query.py --username USER` runs the search directly against EAS and downloads the files.
EAS processing time still applies when you run it.

After **Run Query**, use **Save Script** in the **Selected-file download script** panel to reuse the results.
It can generate Python or shell commands for Data, XML, or Both. Data files start selected. The Python script
embeds the selected DSS links and available MD5 checksums, so even a complete data selection skips any repeat
search. Above 500 links the page compresses the list with gzip if the ZIP library is available. The script
decodes it using Python's standard library. XML downloads always cover all matching products, including when
you choose **Both**.

### Reuse a saved file list

If you saved **Shell** with **Data** or **Both**, the standalone Python downloader can read the DSS links
directly from `eas_download.sh`, including exports from older versions of the page. It reads the complete URL
block as text and never runs shell commands. Use the file from **Save Script** because the on-screen preview
omits lines from large lists.

```bash
# Count saved data links offline without signing in.
python3 download_eas_script.py --from_shell eas_download.sh --list_only | wc -l

# Download the first file directly from DSS using the interactive password prompt.
python3 download_eas_script.py --from_shell eas_download.sh --max_files 1 --username USER
```

Omit `--max_files 1` to download the whole saved selection. This path makes no EAS query. It stops on the
first authorization failure. The number of DSS links can differ from the number of matching products.

### Authentication and command-line options

The Python script is based on [`download_eas_script.py`](download_eas_script.py). It uses Basic authentication, verifies
TLS by default, resumes partial `.part` files, checks available MD5 checksums, skips existing files, and reuses one
connection per host while downloading a list. XML and Both use one metadata job for all matching products.

Set `EAS_USERNAME` in your environment or provide `--username`. The Python script reads `EAS_PASSWORD` if set and
otherwise prompts securely. Generated shell commands use curl's interactive password prompt. The CLI has no password
argument or password-file option, so passwords stay out of shell history and process listings. The page never embeds
credentials in generated commands or saves them to browser storage.

Examples:

```bash
# Preview up to ten data URLs without downloading files.
python3 download_eas_script.py --username USER \
    --data_product DpdVisCalibratedQuadFrame \
    --query "Header.DataSetRelease=DR1_R1" --download data --max_files 10 --list_only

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
- `--from_shell PATH`: read a saved Shell export with the standalone downloader. This mode downloads only data.
- `--list_only`: print only data URLs to standard output, with progress on standard error. Saved shell lists and
  embedded Python data lists need no credentials or network access. No XML or data files are saved.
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

Then open [localhost:8000](http://localhost:8000). In a remote VS Code workspace, use the **Ports** panel to forward
port 8000 and open its local address. The page loads the field catalogue and Python script from the same server.

## Checks

```bash
python3 -m unittest discover -s tests
```

The optional Chromium tests use Node.js and Playwright. All EAS and DSS responses in these tests are simulated.

```bash
npm install --no-save --no-package-lock playwright-core
npx playwright-core install chromium --only-shell
node --test tests/browser_query.test.cjs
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
