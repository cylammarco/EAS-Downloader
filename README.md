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

### Choosing a lookup

**Run Query** uses the authenticated REST API. **REST file lookup** defaults to **Automatic**. The Python
downloader uses the same rules for data downloads and `--list_only`.

- An exact `Header.ProductId.LimitedString` requests product XML directly in **one job**, even with a small maximum.
- For **1–25** files, the page requests only `Header.ProductId.LimitedString` for matching products. A second REST job fetches XML for the
  first N distinct IDs using equality or `includes(...)`. Like Harvester, the downloader reads filenames locally
  from XML. This skips the slow nested `FileName` field query. For VIS frames it uses `Data.DataStorage.DataContainer.FileName`
  so PSF, background and other auxiliary references do not fill the preview. An empty ID result skips the XML job.
  The ID search still covers the full query, so broad filters can take time. Products with missing or shared files
  can yield fewer than N unique links.
- For a **SHE catalogue with an exact `Header.PlanId`** and a blank maximum or one above 25, one job requests
  the filtered product XML. The browser and CLI read the measurement filenames and MD5 values in batches as
  XML arrives, skipping the nested filename query. This applies to MetaCal, LensMc and Generic raw and final
  catalogues and the Observation catalogue. The primary field is `Data.Measurements.DataStorage.DataContainer.FileName`.
- Other **blank or larger** searches request product IDs and filenames as CSV in one job. This keeps large VIS
  releases on a compact response. A blank maximum has no DbView 10,000-row cap.

To override Automatic, choose **Filenames only** (`--lookup links`) for a single-column CSV, or **Product IDs
and filenames** (`--lookup table`) for both columns. Both options make one listing request and apply the maximum
locally. Filenames only omits product counts and the browser XML ZIP option. A smaller response can still take
time to generate on EAS. Use the two-column option if a plan's XML is too large.

Adjust **Maximum Number of Files** after a search to trim or restore the list in the current tab without contacting
EAS. A partial preview can only restore up to its original limit. **Refresh from EAS** starts another search.
Polling checks whether EAS has finished. While EAS reports `RUNNING`, more frequent polls add requests without
accelerating that job. Checks start two seconds apart and back off to 15 seconds.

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
products because ZIP creation uses browser memory. For larger downloads, use the generated Python script. The browser
can reuse a complete XML result of up to 8 MiB from the same tab. Otherwise XML uses one REST job for all matches.

### DbView export or saved file list

For smaller searches, expand **DbView export or saved file list** and choose **Open DbView FITS export**. This
opens the current filters directly on DbView in a separate tab. Sign in there if prompted. The downloader sends
no form credentials to DbView. Save the response as text, then choose it under **Load file lists**. DbView
limits exports to 10,000 products, can include auxiliary files and may truncate results. For a complete large
release, use REST. A maximum on the export limits products, while the local list limit counts files.

You can also load a previous `eas_download.sh` here. The browser merges one or more lists in order, removes duplicate
DSS links and keeps the selection in the tab. It never executes the shell file. No login or EAS request is needed
to inspect, trim or save the list. Imported links support data downloads only.

## Generated download commands

Use **Save Query Script** when you want to download data without first waiting for results in the browser. It
saves `eas_query.py` with the product, project, query and optional file limit. Saving requires no credentials or EAS
requests. Running `python3 eas_query.py --username USER` runs the search directly against EAS and downloads the files.
EAS processing time still applies when you run it.

After **Run Query**, use **Save Script** in the **Selected-file download script** panel to reuse the results.
It can generate Python or shell commands for Data, XML, or Both. Data files start selected. The Python script
embeds the selected DSS links and available MD5 checksums, so even a complete data selection skips any repeat
search. The saved Python script includes one readable `downloads` entry per selected file, with its DSS URL
and available MD5 checksum. Python and shell scripts include project, data product and query comments. Enter a
filename stem in **Filename**; **Save Script** adds `.py` or `.sh` for the selected format. XML downloads always
cover all matching products, including when you choose **Both**. When the completed browser query returned full XML,
both script formats reuse its EAS result URL instead of submitting and polling another metadata job. EAS may expire
that result URL; in that case the Python helper submits one fresh metadata job. Queries that returned only a CSV file
listing have no XML result URL to reuse, so XML requires a metadata job. Saved scripts place outputs in
`<filename-stem>/eas-xml` and `<filename-stem>/eas-data` under the working directory. The query script is named
`eas_query.py` and uses `eas_query/` as its output root.

### Reuse a saved file list

If you saved **Shell** with **Data** or **Both**, the standalone Python downloader can read the DSS links
directly from `eas_download.sh`, including exports from older versions of the page. It reads the complete URL
block as text and never runs shell commands. Use the file from **Save Script** because the on-screen preview
omits lines from large lists.

```bash
# Count saved data links offline without signing in.
python3 download_eas_script.py --from_shell eas_download.sh --list_only | wc -l

# Read plain DSS links from a DbView FITS export without submitting a query.
python3 download_eas_script.py --from_list dbview.txt --list_only | wc -l

# Download the first file directly from DSS using the interactive password prompt.
python3 download_eas_script.py --from_shell eas_download.sh --max_files 1 --username USER
```

Omit `--max_files 1` to download the whole saved selection. This path makes no EAS query. It stops on the
first authorization failure. The number of DSS links can differ from the number of matching products.

### Authentication and command-line options

The Python script is based on [`download_eas_script.py`](download_eas_script.py). It uses Basic authentication, verifies
TLS by default, resumes partial `.part` files, checks available MD5 checksums, skips existing files, and reuses one
connection per host while downloading a list. XML and Both reuse a saved completed result URL when available; otherwise
they use one metadata job for all matching products. EAS result URLs remain available only while EAS retains the job.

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
- `--output_root`: parent directory for generated XML and data folders; standalone default is the current directory.
- `--xml_output_dir`, `--data_output_dir`: override XML/data output directories. Defaults use `--output_root` when set,
  otherwise `eas-xml` and `eas-data` in the current directory.
- `--max_files`: maximum number of data files; default no limit.
- `--lookup` selects `auto` (default), `links` or `table` for a data search.
- `--from_list PATH` reads a plain text export containing one HTTPS DSS link per line.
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

## Privacy and cookies

The page sets or reads no cookies, analytics identifiers, local storage, session storage or IndexedDB. It loads its
runtime assets, including the ZIP library, from this repository and has no remotely hosted client scripts. The app
therefore has no optional cookie or tracking storage that requires a cookie-consent banner.

When a user runs a search, their EAS login and query pass through the Cloudflare Worker to the allow-listed Euclid
EAS REST or DSS HTTPS host. The repository code does not persist those values or write them to application logs.
Cloudflare, GitHub Pages and Euclid operational logs and retention are controlled by those providers. Generated
scripts contain the chosen query and/or selected DSS URLs and checksums, but not credentials. The Worker
configuration enables Cloudflare Observability; its collection and retention settings need operator review.

See [privacy.html](privacy.html) for the technical data-flow notice. Repository code alone cannot certify full GDPR
compliance: the service operator still needs to identify the controller and contact, document lawful basis and
retention, and confirm processor terms, international transfers and data-subject rights.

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
