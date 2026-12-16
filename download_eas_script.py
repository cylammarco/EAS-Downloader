#!/usr/bin/env python3
"""Query the Euclid EAS-DPS REST API, then download metadata XML and/or DSS data files.

Follows the same access pattern as harvester: HTTP Basic authentication against the
REST API and the DSS, an asynchronous REST job instead of the DbView web interface
(so there is no 10000-row limit), and a single HTTPS connection kept open while a
whole list of files is downloaded. Only one connection is open at any time.

Username comes from --username or EAS_USERNAME. Password comes from EAS_PASSWORD
or an interactive prompt. Passwords are not accepted as command-line arguments
or read from files, keeping them out of shell history and process arguments.
"""

import argparse
import ast
import base64
import csv
import getpass
import hashlib
import http.client
import io
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse
import xml.etree.ElementTree as etree

EAS_REST_URL = "https://eas-dps-rest-ops.esac.esa.int/REST"
DSS_HOST = "euclidsoc.esac.esa.int"
BASE_DSS_URL = "https://" + DSS_HOST + "/"
PRODUCT_ID_FIELD = "Header.ProductId.LimitedString"
DATA_FILE_NAME_FIELD = "Data.DataStorage.DataContainer.FileName"
# EAS rejects an empty search statement, so "match everything" needs a filter.
MATCH_ALL_CONDITION = (PRODUCT_ID_FIELD + "!", '""')
TRUSTED_HOST_RE = re.compile(
    r"^(?:eas-dps-rest-ops(?:-node\d+)?|euclidsoc)\.esac\.esa\.int$", re.IGNORECASE
)

CHUNK_SIZE = 1024 * 1024
MAX_ATTEMPTS = 3
RETRY_DELAY = 2.0
# The web page swaps this line for a JSON-encoded job so the script can run without arguments.
EMBEDDED_JOB = None
EMBEDDED_JOB_KEYS = ("data_product", "query", "project", "download", "max_files")
# Range operators use the suffix form harvester sends (Data.TileIndex.ge=...); != stays literal.
OPERATOR_SUFFIXES = {"=": "", "!=": "!", ">=": ".ge", ">": ".gt", "<=": ".le", "<": ".lt"}

_LIKE_RE = re.compile(r"([\w.]+)\s+like\s+(\S+)", re.IGNORECASE)
_CONDITION_RE = re.compile(r"^(.+?)(>=|<=|!=|=|>|<)(.*)$")
_DECLARATION_RE = re.compile(r"<\?xml[^>]*\?>")
XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>\n'


class EasError(Exception):
    """Request to EAS or the DSS failed."""


class EasAuthError(EasError):
    """Credentials were refused; retrying would only risk a lockout."""


class EasTransientError(EasError):
    """A temporary HTTP or network failure exhausted safe read retries."""


# ── Query construction ───────────────────────────────────────────────────────


def parse_query(query):
    """Turn "field op value & ..." text into [(rest_key, value)] pairs."""
    text = _LIKE_RE.sub(lambda m: "%s=like*%s" % (m.group(1), m.group(2).replace("%", "*")), query or "")
    text = text.replace("&amp;", "&").strip().lstrip("?&")
    pairs = []
    for token in text.split("&"):
        token = token.strip()
        if not token:
            continue
        match = _CONDITION_RE.match(token)
        if not match:
            raise ValueError("Invalid query token: %s. Use field/operator/value expressions separated by &." % token)
        field, operator, value = match.group(1).strip(), match.group(2), match.group(3).strip()
        if not field or not value:
            raise ValueError("Invalid query token: %s. Fields and values cannot be empty." % token)
        pairs.append((field + OPERATOR_SUFFIXES[operator], value))
    return pairs


def _quote(text):
    return urllib.parse.quote(str(text), safe="*,()!:/@~")


def build_rest_url(product_type, query, project, fields=None, base_url=None):
    pairs = [("class_name", product_type)]
    pairs.extend(parse_query(query) or [MATCH_ALL_CONDITION])
    pairs.extend([("PROJECT", project), ("make_asy", "True")])
    if fields:
        pairs.append(("fields", fields))
    return (base_url or EAS_REST_URL) + "?" + "&".join("%s=%s" % (_quote(key), _quote(value)) for key, value in pairs)


def build_listing_url(product_type, query, project, base_url=None):
    """Lightweight job returning only product IDs and data file names as CSV."""
    return build_rest_url(
        product_type, query, project, fields="%s:%s" % (PRODUCT_ID_FIELD, DATA_FILE_NAME_FIELD), base_url=base_url
    )


def build_metadata_url(product_type, query, project, base_url=None):
    """Full product XML for every match, in one job and without a row limit."""
    return build_rest_url(product_type, query, project, base_url=base_url)


def dss_url(file_name):
    relative = str(file_name).strip().lstrip("/")
    if not relative:
        raise ValueError("EAS returned an empty data file name.")
    return BASE_DSS_URL + urllib.parse.quote(relative, safe="/~")


# ── Connection handling ──────────────────────────────────────────────────────


class EasSession(object):
    """Authenticated GET requests over one connection that is reused between requests.

    Switching host closes the previous connection first, so at most one connection
    to EAS/DSS exists at any time.
    """

    def __init__(self, username, password, verify_ssl=True, timeout=120, use_tls=True, host_check=None, sleep=None):
        token = base64.b64encode(("%s:%s" % (username, password)).encode("utf-8")).decode("ascii")
        self._authorization = "Basic " + token
        self._context = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
        self._timeout = timeout
        self._use_tls = use_tls
        self._host_check = host_check or (lambda host: TRUSTED_HOST_RE.fullmatch(host) is not None)
        self._sleep = sleep or (lambda seconds: time.sleep(seconds))
        self._host = None
        self._connection = None
        self.connections_opened = 0

    def close(self):
        if self._connection is not None:
            self._connection.close()
        self._connection = None
        self._host = None

    def _connect(self, netloc):
        if self._connection is None or self._host != netloc:
            self.close()
            if self._use_tls:
                self._connection = http.client.HTTPSConnection(netloc, context=self._context, timeout=self._timeout)
            else:
                self._connection = http.client.HTTPConnection(netloc, timeout=self._timeout)
            self._host = netloc
            self.connections_opened += 1
        return self._connection

    def open(self, url, headers=None, retry_transient=True):
        """Send a GET and return the response; the caller must read it completely."""
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        try:
            port = parts.port
        except ValueError:
            port = -1
        invalid_tls_target = self._use_tls and (
            parts.scheme != "https" or port not in (None, 443) or parts.username is not None or parts.password is not None
        )
        if invalid_tls_target or not self._host_check(host):
            # Never send credentials to an unapproved host or nonstandard endpoint named by a response.
            raise EasError("Refusing to send credentials to %s://%s" % (parts.scheme, host))
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        request_headers = {"Authorization": self._authorization, "Accept-Encoding": "identity"}
        request_headers.update(headers or {})

        last_error = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            connection = self._connect(parts.netloc)
            try:
                connection.request("GET", target, headers=request_headers)
                response = connection.getresponse()
            except ssl.SSLCertVerificationError as error:
                self.close()
                raise EasError(
                    "TLS certificate for %s could not be verified (%s). Install the CA bundle or rerun with --insecure."
                    % (host, error.verify_message)
                )
            except (http.client.HTTPException, OSError) as error:
                last_error = error
                self.close()
                if not retry_transient:
                    raise EasTransientError("Temporary network error requesting %s: %s" % (host, error)) from error
                if attempt > 1:
                    self._sleep(RETRY_DELAY * (attempt - 1))
                continue
            if response.status in (401, 403):
                detail = response.read(300).decode("utf-8", "replace").strip()
                self.close()
                raise EasAuthError("HTTP %d from %s: authorization refused. %s" % (response.status, host, detail))
            if response.status >= 500 or response.status == 429:
                response.read()
                last_error = EasTransientError("HTTP %d from %s" % (response.status, host))
                if not retry_transient:
                    self.close()
                    raise last_error
                self._sleep(RETRY_DELAY * attempt)
                continue
            return response
        raise EasTransientError("Request to %s failed after %d attempts: %s" % (host, MAX_ATTEMPTS, last_error))

    def read_text(self, url, retry_transient=True):
        response = self.open(url, retry_transient=retry_transient)
        body = response.read().decode("utf-8", "replace")
        if response.status != 200:
            raise EasError("HTTP %d from %s: %s" % (response.status, url.split("?", 1)[0], body[:300].strip()))
        return body


# ── Asynchronous REST jobs ───────────────────────────────────────────────────


def parse_job(text):
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except ValueError:
        try:
            payload = ast.literal_eval(stripped)
        except (ValueError, SyntaxError):
            return None
    return payload if isinstance(payload, dict) and "status" in payload else None


def run_rest_job(session, url, poll_interval=2.0, max_interval=15.0, timeout=3600, log=print, sleep=None):
    """Submit an async job, poll with backoff, and return the finished result text."""
    sleep = sleep or (lambda seconds: time.sleep(seconds))
    # Starting an async query is not safe to retry: a lost response may still
    # leave a server-side job running. Poll/result GETs can be retried safely.
    text = session.read_text(url, retry_transient=False)
    job = parse_job(text)
    if job is None:
        return text

    started = time.time()
    interval = poll_interval
    missing_job_retries = 0
    polls = 0
    while True:
        status = str(job.get("status", ""))
        if status == "FINISHED":
            return session.read_text(job["url"])
        if status == "ERROR":
            detail = {key: value for key, value in job.items() if key not in ("status", "url")}
            if "No such job_id" in str(detail) and missing_job_retries < 3:
                missing_job_retries += 1
            else:
                raise EasError("EAS job failed: %s" % (detail or "no details returned"))
        if "url" not in job:
            raise EasError("EAS job response has no polling URL: %s" % text[:200])
        if time.time() - started > timeout:
            raise EasError("EAS job still %s after %d s. Narrow the query or raise --job_timeout." % (status, timeout))

        sleep(interval)
        interval = min(interval * 1.5, max_interval)
        polls += 1
        log("  job %s (poll %d)" % (status.lower() or "pending", polls))
        text = session.read_text(job["url"])
        next_job = parse_job(text)
        if next_job is None:
            return text
        job = next_job


# ── Result parsing ───────────────────────────────────────────────────────────


def parse_file_listing(csv_text):
    """Parse the ProductId,FileName CSV from a fields= job into unique file entries."""
    rows = list(csv.reader(io.StringIO(csv_text)))
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    has_header = any("filename" in cell or "productid" in cell or "limitedstring" in cell for cell in header)
    if has_header:
        name_index = next((i for i, cell in enumerate(header) if "filename" in cell), 1)
        id_index = next((i for i, cell in enumerate(header) if "productid" in cell or "limitedstring" in cell), 0)
        rows = rows[1:]
    else:
        name_index, id_index = 1, 0
    files, seen = [], set()
    for row in rows:
        if len(row) <= name_index or not row[name_index].strip():
            continue
        name = row[name_index].strip()
        if name not in seen:
            seen.add(name)
            files.append({"product_id": row[id_index].strip() if len(row) > id_index else "", "name": name})
    return files


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def split_product_documents(text):
    """Split concatenated EAS product XML into one document string per product (no declaration)."""
    documents = []
    for segment in _DECLARATION_RE.split(text):
        segment = segment.strip()
        if not segment:
            continue
        try:
            wrapper = etree.fromstring("<document>" + segment + "</document>")
        except etree.ParseError as error:
            raise EasError("Could not parse EAS XML response: %s" % error)
        if len(wrapper) == 1:
            documents.append(segment)
        else:
            documents.extend(etree.tostring(child, encoding="unicode") for child in wrapper)
    return documents


def describe_product(document):
    """Return product type, product ID and file entries (name, md5) for one product XML."""
    root = etree.fromstring(document)
    product_type = product_id = None
    files = []
    for element in root.iter():
        name = _local(element.tag)
        text = (element.text or "").strip()
        if name == "ProductType" and text and not product_type:
            product_type = text
        elif name == "ProductId" and not product_id:
            product_id = text or " ".join(t.strip() for t in element.itertext() if t.strip()).split(" ")[0]
        for child in element:
            if _local(child.tag) == "FileName" and (child.text or "").strip():
                files.append(
                    {
                        "name": child.text.strip(),
                        "md5": element.attrib.get("checksumValue"),
                        "method": element.attrib.get("checksumMethod", "MD5"),
                    }
                )
    return {"product_type": product_type, "product_id": product_id, "files": files}


def _safe_name(text):
    return re.sub(r"[^A-Za-z0-9._-]", "_", text) or "unnamed"


def save_xml_products(documents, directory, product_type="UNKNOWN", log=print):
    """Write one XML file per product; returns the descriptions of the saved products."""
    os.makedirs(directory, exist_ok=True)
    used, products = set(), []
    for index, document in enumerate(documents):
        info = describe_product(document)
        kind = info["product_type"] or product_type
        file_name = "%s__%s.xml" % (kind[0].upper() + kind[1:], _safe_name(info["product_id"] or str(index)))
        while file_name in used:
            file_name = "%s-%d.xml" % (file_name[:-4], index)
        used.add(file_name)
        with open(os.path.join(directory, file_name), "w", encoding="utf-8") as output:
            output.write(XML_DECLARATION + document)
        products.append(info)
    log("Saved %d XML file(s) to %s" % (len(products), directory))
    return products


# ── File download ────────────────────────────────────────────────────────────


def _md5_of(path):
    digest = hashlib.md5()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_file(session, url, directory, expected_md5=None, dssget=False):
    """Download one file, resuming a .part file; returns downloaded/skipped/missing/checksum."""
    final_path = os.path.join(directory, os.path.basename(urllib.parse.unquote(urllib.parse.urlsplit(url).path)))
    part_path = final_path + ".part"
    if os.path.isfile(final_path):
        return "skipped"
    os.makedirs(directory, exist_ok=True)

    for restart in range(2):
        resume = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
        headers = {"Range": "bytes=%d-" % resume} if resume else {}
        if dssget:
            headers["Pragma"] = "DSSGET"
        response = session.open(url, headers)
        if response.status == 416 and resume and restart == 0:
            response.read()
            os.remove(part_path)
            continue
        if response.status == 404:
            response.read()
            return "missing"
        if response.status not in (200, 206):
            body = response.read(300).decode("utf-8", "replace").strip()
            session.close()
            raise EasError("HTTP %d for %s: %s" % (response.status, url, body))
        if resume and response.status != 206:
            resume = 0
        expected_length = response.getheader("Content-Length")
        written = 0
        try:
            with open(part_path, "ab" if resume else "wb") as output:
                for chunk in iter(lambda: response.read(CHUNK_SIZE), b""):
                    output.write(chunk)
                    written += len(chunk)
        except (http.client.HTTPException, OSError):
            session.close()
            raise EasError("Connection dropped while downloading %s" % url)
        if expected_length is not None and written != int(expected_length):
            session.close()
            raise EasError("Incomplete download of %s: %d of %s bytes" % (url, written, expected_length))
        os.replace(part_path, final_path)
        if expected_md5 and _md5_of(final_path) != expected_md5:
            return "checksum"
        return "downloaded"
    return "failed"


def download_files(session, entries, directory, dssget=False, log=print, sleep=None):
    """Download every entry over one sustained connection; entries are {"url", "md5"}."""
    sleep = sleep or (lambda seconds: time.sleep(seconds))
    counts = {"downloaded": 0, "skipped": 0, "missing": 0, "checksum": 0, "failed": 0}
    total = len(entries)
    for index, entry in enumerate(entries, start=1):
        status = "failed"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                status = download_file(session, entry["url"], directory, entry.get("md5"), dssget)
                break
            except EasAuthError:
                raise
            except EasError as error:
                log("  attempt %d/%d failed: %s" % (attempt, MAX_ATTEMPTS, error))
                sleep(RETRY_DELAY * attempt)
        counts[status] += 1
        log("[%d/%d] %s %s" % (index, total, status, entry["url"].rsplit("/", 1)[-1]))
    return counts


# ── Command line ─────────────────────────────────────────────────────────────


def resolve_credentials(args):
    username = args.username or os.environ.get("EAS_USERNAME")
    password = os.environ.get("EAS_PASSWORD")
    if not username:
        raise SystemExit("Provide --username or set EAS_USERNAME.")
    if not password:
        password = getpass.getpass("Type password for %s: " % username)
    return username, password


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--username", help="Cosmos or EAS username (default: $EAS_USERNAME)")
    parser.add_argument("--project", default="EUCLID", help="EAS project to query")
    parser.add_argument("--data_product", help="Data product type name, e.g. DpdMerFinalCatalog")
    parser.add_argument(
        "--query",
        default="",
        help="Optional product query, e.g. 'Header.DataSetRelease=DR1_R1'. Empty matches all products.",
    )
    parser.add_argument("--download", choices=("xml", "data", "both"), default="xml", help="What to retrieve (default: xml)")
    parser.add_argument("--xml_output_dir", default="eas-xml", help="Directory for XML output (default: eas-xml)")
    parser.add_argument("--data_output_dir", default="eas-data", help="Directory for DSS data output (default: eas-data)")
    parser.add_argument("--max_files", type=int, default=0, help="Stop after this many data files (default: no limit)")
    parser.add_argument("--list_only", action="store_true", help="Run the query and print the file list without downloading")
    parser.add_argument("--poll_interval", type=float, default=2.0, help="Initial job poll interval in seconds (default: 2)")
    parser.add_argument("--job_timeout", type=int, default=3600, help="Give up on an EAS job after this many seconds")
    parser.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    parser.add_argument("--dssget", action="store_true", help="Send the legacy 'Pragma: DSSGET' header to the DSS")
    if EMBEDDED_JOB:
        parser.set_defaults(**{key: EMBEDDED_JOB[key] for key in EMBEDDED_JOB_KEYS if key in EMBEDDED_JOB})
    return parser


def collect_files(session, args, log):
    """Run the REST query and return (data file entries, found product count)."""
    want_xml = args.download in ("xml", "both")
    if not want_xml:
        log("Querying EAS for data file names (one async job)...")
        try:
            text = run_rest_job(
                session,
                build_listing_url(args.data_product, args.query, args.project),
                args.poll_interval,
                timeout=args.job_timeout,
                log=log,
            )
            if text.lstrip().startswith(("<", "{")):
                raise EasError("the listing job returned XML or job status instead of file names")
            files = parse_file_listing(text)
            product_ids = set(item["product_id"] for item in files if item["product_id"])
            return [{"url": dss_url(item["name"]), "md5": None} for item in files], len(product_ids) or len(files)
        except (EasAuthError, EasTransientError):
            raise
        except EasError as error:
            log("File-name lookup failed (%s); falling back to full metadata XML." % error)

    log("Querying EAS for product metadata (one async job)...")
    text = run_rest_job(
        session,
        build_metadata_url(args.data_product, args.query, args.project),
        args.poll_interval,
        timeout=args.job_timeout,
        log=log,
    )
    documents = split_product_documents(text)
    if want_xml:
        products = save_xml_products(documents, args.xml_output_dir, args.data_product, log)
    else:
        products = [describe_product(document) for document in documents]
    seen, entries = set(), []
    for product in products:
        for item in product["files"]:
            url = dss_url(item["name"])
            if url not in seen:
                seen.add(url)
                entries.append({"url": url, "md5": item["md5"] if item["method"].upper() == "MD5" else None})
    return entries, len(products)


def main(argv=None, files=None, log=print):
    """Run the tool. `files` is an optional explicit list of DSS URLs that skips the data lookup."""
    args = build_parser().parse_args(argv)
    if files is None and EMBEDDED_JOB:
        files = EMBEDDED_JOB.get("files")
    if not args.data_product and (files is None or args.download in ("xml", "both")):
        raise SystemExit("--data_product is required.")
    username, password = resolve_credentials(args)
    session = EasSession(username, password, verify_ssl=not args.insecure)
    want_xml = args.download in ("xml", "both")
    want_data = args.download in ("data", "both")

    try:
        if files is None:
            entries, product_count = collect_files(session, args, log)
            log("Found %d product(s) and %d data file(s)" % (product_count, len(entries)))
        else:
            entries = [{"url": url, "md5": None} for url in files]
            if want_xml:
                documents = split_product_documents(
                    run_rest_job(
                        session,
                        build_metadata_url(args.data_product, args.query, args.project),
                        args.poll_interval,
                        timeout=args.job_timeout,
                        log=log,
                    )
                )
                save_xml_products(documents, args.xml_output_dir, args.data_product, log)
        if args.max_files > 0:
            entries = entries[: args.max_files]
        if args.list_only:
            for entry in entries:
                print(entry["url"])
            return 0
        if not want_data:
            return 0
        if not entries:
            log("No data files to download.")
            return 0
        log("Downloading %d file(s) over one connection to %s" % (len(entries), DSS_HOST))
        counts = download_files(session, entries, args.data_output_dir, dssget=args.dssget, log=log)
        log(
            "Done: %(downloaded)d downloaded, %(skipped)d already present, %(missing)d not found, "
            "%(checksum)d checksum mismatch, %(failed)d failed" % counts
        )
        return 1 if counts["failed"] or counts["checksum"] else 0
    except EasAuthError as error:
        print("Authentication failed: %s" % error, file=sys.stderr)
        return 2
    except (EasError, ValueError, socket.timeout) as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
