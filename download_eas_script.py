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
import gzip
import hashlib
import http.client
import io
import json
import math
import os
import re
import select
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
SHE_FILE_NAME_FIELD = "Data.Measurements.DataStorage.DataContainer.FileName"
SHE_CATALOGUE = re.compile(r"DpdShe(?:(?:MetaCal|LensMc|Generic)(?:Final|Raw)|Observation)Catalog")
# 25 LimitedString identifiers (up to 296 characters each) normally fit in an 8 KiB request.
ID_LOOKUP_LIMIT = 25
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
EMBEDDED_JOB_KEYS = ("data_product", "query", "project", "download", "max_files", "lookup", "output_root")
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


class EasJobError(EasError):
    """EAS explicitly rejected a query or reported a failed job."""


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


def primary_file_field(product_type):
    """Use the same filename path as the browser, including in a standalone generated script."""
    if SHE_CATALOGUE.fullmatch(product_type):
        return SHE_FILE_NAME_FIELD
    if EMBEDDED_JOB and EMBEDDED_JOB.get("data_product") == product_type and EMBEDDED_JOB.get("file_field"):
        return EMBEDDED_JOB["file_field"]
    if "__file__" in globals() and re.fullmatch(r"Dpd[A-Za-z0-9_]+", product_type):
        path = os.path.join(os.path.dirname(__file__), "fields", product_type + ".json")
        try:
            with open(path, encoding="utf-8") as schema:
                paths = [key for key, _, _ in json.load(schema)["fields"]
                         if key.startswith("Data.") and key.endswith(".FileName")]
        except (OSError, KeyError, ValueError, TypeError):
            paths = []
        for key in (DATA_FILE_NAME_FIELD, "Data.DataContainer.FileName"):
            if key in paths:
                return key
        if len(paths) == 1:
            return paths[0]
    return DATA_FILE_NAME_FIELD


def lookup_strategy(product_type, query, maximum, mode="auto"):
    """Prefer one filtered XML job for a single product or a plan of compact SHE catalogues."""
    if mode != "auto":
        return mode
    exact = {key for key, value in parse_query(query) if re.fullmatch(r"[A-Za-z0-9_.:-]+", value)}
    if PRODUCT_ID_FIELD in exact:
        return "metadata"
    if 0 < maximum <= ID_LOOKUP_LIMIT:
        return "preview"
    if SHE_CATALOGUE.fullmatch(product_type) and "Header.PlanId" in exact:
        return "metadata"
    return "table"


def build_listing_url(product_type, query, project, base_url=None, links_only=False):
    """Request a single filename column or a table of product IDs and filenames."""
    field = primary_file_field(product_type)
    fields = field if links_only else "%s:%s" % (PRODUCT_ID_FIELD, field)
    return build_rest_url(product_type, query, project, fields=fields, base_url=base_url)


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
        # Match urllib3's pooled-connection check: a readable idle socket means
        # the peer closed it (or sent an unexpected byte). Reopen it before
        # sending the next request, so stale keep-alive sockets do not cost a
        # failed download attempt and backoff delay.
        if self._connection is not None and self._host == netloc:
            sock = self._connection.sock
            dropped = sock is None
            if not dropped:
                try:
                    readable, _, _ = select.select([sock], [], [], 0)
                    dropped = bool(readable)
                except (OSError, ValueError):
                    # An unusable descriptor cannot safely carry another request.
                    dropped = True
            if dropped:
                self.close()
        if self._connection is None or self._host != netloc:
            self.close()
            if self._use_tls:
                self._connection = http.client.HTTPSConnection(netloc, context=self._context, timeout=self._timeout)
            else:
                self._connection = http.client.HTTPConnection(netloc, timeout=self._timeout)
            self._host = netloc
            self.connections_opened += 1
        return self._connection

    def open(self, url, headers=None):
        """Make one GET. The caller controls retries and must consume the response."""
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

        connection = self._connect(parts.netloc)
        try:
            connection.request("GET", target, headers=request_headers)
            response = connection.getresponse()
            if response.status in (401, 403):
                try:
                    detail = response.read(300).decode("utf-8", "replace").strip()
                except (http.client.HTTPException, OSError):
                    detail = ""
                self.close()
                raise EasAuthError("HTTP %d from %s: authorization refused. %s" % (response.status, host, detail))
            if response.status >= 500 or response.status in (408, 429):
                response.read()
                raise EasTransientError("HTTP %d from %s" % (response.status, host))
            return response
        except ssl.SSLCertVerificationError as error:
            self.close()
            raise EasError(
                "TLS certificate for %s could not be verified (%s). Install the CA bundle or rerun with --insecure."
                % (host, error.verify_message)
            ) from error
        except (http.client.HTTPException, OSError) as error:
            self.close()
            raise EasTransientError("Temporary network error requesting %s: %s" % (host, error)) from error

    def read_text(self, url, retry_transient=True, read_products=False):
        """Read job text, optionally reducing XML to file descriptions while it arrives."""
        attempts = MAX_ATTEMPTS if retry_transient else 1
        for attempt in range(1, attempts + 1):
            try:
                response = self.open(url)
                if read_products and response.status == 200:
                    return read_product_reply(response)
                body = response.read().decode("utf-8-sig", "replace")
            except (EasTransientError, http.client.HTTPException, OSError) as error:
                if not isinstance(error, EasTransientError):
                    self.close()
                if attempt == attempts:
                    raise EasTransientError("EAS request failed after %d attempt(s): %s" % (attempts, error)) from error
                self._sleep(RETRY_DELAY * attempt)
                continue
            except EasError:
                self.close()
                raise
            if response.status != 200:
                error_type = EasJobError if response.status == 400 else EasError
                raise error_type("HTTP %d from %s: %s" % (response.status, url.split("?", 1)[0], body[:300].strip()))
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


def validate_result(text):
    """Do not mistake a login page or another job state for an empty CSV."""
    if re.match(r"\s*(?:<!doctype\s+html|<html[\s>])", text, re.I):
        raise EasError("EAS returned an HTML page instead of data. Check your login and project permissions.")
    if text.lstrip().startswith(("{", "[")):
        raise EasError("EAS returned unexpected job information instead of data. Polling stopped.")
    return text


def run_rest_job(session, url, poll_interval=2.0, max_interval=15.0, timeout=3600, log=print, sleep=None,
                 read_products=False):
    """Submit an async job, poll with backoff, and return the finished result text."""
    sleep = sleep or (lambda seconds: time.sleep(seconds))
    if not math.isfinite(poll_interval) or poll_interval <= 0 or timeout <= 0:
        raise EasError("The poll interval and job timeout must be positive.")
    started = time.monotonic()
    # Starting an async query is not safe to retry: a lost response may still
    # leave a server-side job running. Poll/result GETs can be retried safely.
    text = session.read_text(url, retry_transient=False, read_products=read_products)
    if isinstance(text, list):
        return text
    job = parse_job(text)
    if job is None:
        return validate_result(text)

    interval = poll_interval
    missing_job_retries = 0
    polls = 0
    poll_url = None
    while True:
        status = str(job.get("status", "")).strip().upper()
        if status == "FINISHED":
            if not job.get("url"):
                raise EasError("EAS returned no result URL.")
            result_url = urllib.parse.urljoin(poll_url or url, job["url"])
            result = session.read_text(result_url, read_products=read_products)
            return result if isinstance(result, list) else validate_result(result)
        if status == "ERROR":
            detail = {key: value for key, value in job.items() if key not in ("status", "url")}
            if not poll_url or "no such job_id" not in str(detail).lower() or missing_job_retries >= 3:
                raise EasJobError("EAS job failed: %s" % (detail or "no details returned"))
            missing_job_retries += 1
        elif status in ("RUNNING", "PENDING", "QUEUED", "SUBMITTED"):
            missing_job_retries = 0
            if job.get("url"):
                poll_url = urllib.parse.urljoin(poll_url or url, job["url"])
        else:
            raise EasError("Unexpected EAS job status %r. Polling stopped." % status)
        if not poll_url:
            raise EasError("EAS job response has no polling URL.")
        elapsed = time.monotonic() - started
        if elapsed + interval > timeout:
            raise EasError("EAS job still %s. Next poll would exceed --job_timeout (%d s)." % (status, timeout))

        sleep(interval)
        interval = min(interval * 1.5, max_interval)
        polls += 1
        text = session.read_text(poll_url, read_products=read_products)
        if isinstance(text, list):
            return text
        job = parse_job(text)
        if job is None:
            return validate_result(text)
        log("  job %s (poll %d, %.0fs elapsed)" % (job["status"], polls, time.monotonic() - started))


# ── Result parsing ───────────────────────────────────────────────────────────


def parse_product_ids(csv_text, maximum):
    """Return the first distinct IDs in order and the total number of matches."""
    ids, selected = set(), []
    for row in csv.reader(io.StringIO(csv_text, newline=""), strict=True):
        if not row:
            continue
        product_id = row[0].strip()
        if len(row) != 1 or re.search(r"[<>{}]", product_id):
            raise EasError("EAS returned an invalid product ID list.")
        if not ids and re.fullmatch(r"(?:.*\.)?productid(?:\.limitedstring)?|limitedstring", product_id, re.I):
            continue
        if product_id and product_id not in ids:
            ids.add(product_id)
            if len(selected) < maximum:
                selected.append(product_id)
    return selected, len(ids)


def product_id_query(ids):
    """Build an exact ID or includes(...) filter from unambiguous product IDs."""
    if not ids or any(re.search(r"[,&()*\s]", value) for value in ids):
        raise EasError("Cannot filter by these product IDs. Narrow the query using an indexed field.")
    value = ids[0] if len(ids) == 1 else "includes(%s)" % ",".join(ids)
    return "%s=%s" % (PRODUCT_ID_FIELD, value)


def parse_file_listing(csv_text, links_only=False, product_ids=None):
    """Parse a filename column or ProductId,FileName CSV into unique file entries."""
    name_index, id_index = (0, None) if links_only else (1, 0)
    first_row = True
    files, seen = [], set()
    for row in csv.reader(io.StringIO(csv_text, newline=""), strict=True):
        if not any(cell.strip() for cell in row):
            continue
        if first_row:
            first_row = False
            header = [cell.strip().lower().split(".")[-1] for cell in row]
            id_column = next((i for i, key in enumerate(header) if key in ("productid", "limitedstring")), None)
            if "filename" in header or id_column is not None:
                if "filename" not in header:
                    raise EasError("EAS returned a file listing without a file name column.")
                name_index, id_index = header.index("filename"), id_column
                continue
        if len(row) <= name_index or (links_only and len(row) != 1):
            raise EasError("EAS returned a file listing without a file name column.")
        product_id = row[id_index].strip() if id_index is not None and id_index < len(row) else ""
        if product_id and product_ids is not None:
            product_ids.add(product_id)
        name = row[name_index].strip()
        if name and name not in seen:
            seen.add(name)
            files.append({"product_id": product_id, "name": name})
    return files


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def read_product_reply(response):
    """Pass through job status replies. Parse concatenated product XML in bounded chunks.

    A single declaration can cover thousands of sibling elements. Other EAS replies
    repeat it before each product, sometimes across a network chunk boundary.
    """
    chunk = response.read(CHUNK_SIZE)
    if not chunk.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        return (chunk + response.read()).decode("utf-8-sig", "replace")
    validate_result(chunk[:1024].decode("utf-8-sig", "replace"))
    parser = etree.XMLPullParser(events=("start", "end"))
    parser.feed(b"<document>")
    products = []
    depth = 0
    pending = b""
    try:
        while chunk:
            data = pending + chunk
            # Keep an unfinished processing instruction until its terminator arrives.
            cut = data.rfind(b"<")
            if cut >= 0 and (data[cut:] == b"<" or data.startswith(b"<?", cut) and b"?>" not in data[cut:]):
                data, pending = data[:cut], data[cut:]
            else:
                pending = b""
            parser.feed(re.sub(br"<\?xml\s[^>]*\?>", b"", data))
            for event, element in parser.read_events():
                if event == "start":
                    depth += 1
                    if depth == 1:
                        wrapper = element
                else:
                    if depth == 2:
                        products.append(describe_product_element(element, primary_only=True))
                        wrapper.remove(element)
                    depth -= 1
            chunk = response.read(CHUNK_SIZE)
        # HTTPResponse.read(size) may return EOF without raising IncompleteRead.
        if getattr(response, "length", 0):
            raise http.client.IncompleteRead(b"", response.length)
        parser.feed(pending + b"</document>")
        parser.close()
    except etree.ParseError as error:
        raise EasError("Could not parse EAS XML response: %s" % error) from error
    return products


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


def describe_product(document, primary_only=False):
    """Return product type, product ID and file entries (name, md5) for one product XML."""
    return describe_product_element(etree.fromstring(document), primary_only)


def describe_product_element(root, primary_only):
    # Some products, including VIS frames, also refer to background, PSF and parameter files.
    primary = set()
    if primary_only:
        for path in ("./{*}Data/{*}DataStorage/{*}DataContainer",
                     "./{*}Data/{*}Measurements/{*}DataStorage/{*}DataContainer",
                     "./{*}Data/{*}DataContainer"):
            primary.update(root.findall(path))
    restrict_files = primary_only and (bool(primary) or SHE_CATALOGUE.fullmatch(_local(root.tag)))
    product_type = product_id = None
    files = []
    for element in root.iter():
        name = _local(element.tag)
        text = (element.text or "").strip()
        if name == "ProductType" and text and not product_type:
            product_type = text
        elif name == "ProductId" and not product_id:
            product_id = text or element.findtext("{*}LimitedString", "").strip() or "".join(element.itertext()).strip()
        if restrict_files and element not in primary:
            continue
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
        if expected_md5 and _md5_of(part_path) != expected_md5.lower():
            # An invalid download must not become an existing file that is skipped on the next run.
            os.remove(part_path)
            return "checksum"
        os.replace(part_path, final_path)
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
                log("[%d/%d] attempt %d/%d failed: %s" % (index, total, attempt, MAX_ATTEMPTS, error))
                if attempt < MAX_ATTEMPTS:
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


def read_saved_urls(path, shell=False):
    """Read an exported list locally. Never evaluate shell commands."""
    urls = {}
    with open(path, encoding="utf-8-sig") as source:
        if shell:
            for line in source:
                if line.strip() == "remote-name-all":
                    break
        for line in source:
            line = line.strip()
            if not line:
                continue
            if shell and line == "EOF":
                if urls:
                    return list(urls)
                break
            match = re.fullmatch(r'url = "([^"]+)"', line) if shell else None
            if shell and not match:
                raise ValueError("Invalid DSS file URL in the saved shell script.")
            url = match[1] if match else line
            if not url.startswith(BASE_DSS_URL) or re.search(r'[\s?#"\\]', url):
                raise ValueError("Expected one DSS file URL per line.")
            name = urllib.parse.unquote(url.rsplit("/", 1)[-1])
            if name in ("", ".", "..") or re.search(r'[/\\\x00-\x1f]', name):
                raise ValueError("Invalid DSS filename.")
            urls[url] = None
    if not shell and urls:
        return list(urls)
    raise ValueError("No complete DSS file list found. Use a DbView FITS export or Shell, Data and Save Script.")


def read_shell_urls(path):
    return read_saved_urls(path, shell=True)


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
    saved = parser.add_mutually_exclusive_group()
    saved.add_argument("--from_shell", metavar="PATH", help="Reuse DSS links from eas_download.sh without querying EAS")
    saved.add_argument("--from_list", metavar="PATH", help="Read a DbView FITS export or a plain list of DSS URLs")
    parser.add_argument("--lookup", choices=("auto", "links", "table"), default="auto",
                        help="Data lookup: automatic, filenames only, or product IDs and filenames")
    parser.add_argument("--download", choices=("xml", "data", "both"), help="What to retrieve (default: xml, data with --from_shell)")
    parser.add_argument("--output_root", help="Parent directory for XML and DSS output folders")
    parser.add_argument("--xml_output_dir", help="Directory for XML output (default: <output_root>/eas-xml or eas-xml)")
    parser.add_argument("--data_output_dir", help="Directory for DSS data output (default: <output_root>/eas-data or eas-data)")
    parser.add_argument("--xml_result_url", help="Reuse a completed EAS XML result URL while EAS retains the job")
    parser.add_argument("--max_files", type=int, default=0, help="Stop after this many data files (default: no limit)")
    parser.add_argument("--list_only", action="store_true", help="Print file URLs without downloading. Saved lists work offline.")
    parser.add_argument("--poll_interval", type=float, default=2.0, help="Initial job poll interval in seconds (default: 2)")
    parser.add_argument("--job_timeout", type=int, default=3600, help="Give up on an EAS job after this many seconds")
    parser.add_argument("--insecure", action="store_true", help="Skip TLS certificate verification")
    parser.add_argument("--dssget", action="store_true", help="Send the legacy 'Pragma: DSSGET' header to the DSS")
    if EMBEDDED_JOB:
        parser.set_defaults(**{key: EMBEDDED_JOB[key] for key in EMBEDDED_JOB_KEYS if key in EMBEDDED_JOB})
    return parser


def collect_files(session, args, log):
    """Run the REST query and return (data file entries, found product count)."""
    def run(url, read_products=False):
        return run_rest_job(session, url, args.poll_interval, timeout=args.job_timeout, log=log,
                            read_products=read_products)

    want_xml = args.download in ("xml", "both") and not args.list_only
    query = args.query
    product_count = None
    selected = None
    text = None
    strategy = "metadata" if want_xml else lookup_strategy(args.data_product, query, args.max_files, args.lookup)
    if strategy == "preview":
        log("Finding matching EAS product IDs for up to %d files..." % args.max_files)
        id_url = build_rest_url(args.data_product, query, args.project, fields=PRODUCT_ID_FIELD)
        selected, product_count = parse_product_ids(run(id_url), args.max_files)
        if not selected:
            return [], 0
        # Skip the slow FileName projection. Read filenames from the selected products' XML.
        query = product_id_query(selected)
        log("Reading XML for %d of %d matching products..." % (len(selected), product_count))
    elif strategy in ("links", "table"):
        links_only = strategy == "links"
        log("Querying EAS for filenames only..." if links_only else "Querying EAS for product IDs and filenames...")
        try:
            text = run(build_listing_url(args.data_product, query, args.project, links_only=links_only))
        except EasJobError as error:
            if not re.search(r"\bfields\b|DataStorage|DataContainer|FileName", str(error), re.I):
                raise
            log("EAS rejected the file fields. Requesting XML for the same products.")
        if text is not None and not text.lstrip().startswith("<"):
            product_ids = set()
            files = parse_file_listing(text, links_only, product_ids)
            count = None if links_only else len(product_ids) or len(files)
            return [{"url": dss_url(item["name"]), "md5": None} for item in files], count

    if text is None:
        metadata_url = build_metadata_url(args.data_product, query, args.project)
        if selected and len(metadata_url) > 8000:
            raise EasError("The selected IDs exceed the REST URL size. Reduce --max_files.")
        if not selected:
            log("Querying EAS for product metadata (one async job)...")
        text = run(metadata_url, read_products=not want_xml)
    if want_xml:
        products = save_xml_products(split_product_documents(text), args.xml_output_dir, args.data_product, log)
    else:
        if isinstance(text, list):
            products = text
        elif not text.strip() or text.lstrip().startswith("<"):
            products = [describe_product(document, primary_only=True) for document in split_product_documents(text)]
        else:
            raise EasError("Expected product XML from EAS. Try --lookup table.")
        if selected and (not products or any(product["product_id"] not in selected for product in products)):
            raise EasError("The returned XML did not match the requested product IDs.")
    seen, entries = set(), []
    for product in products:
        for item in product["files"]:
            url = dss_url(item["name"])
            if url not in seen:
                seen.add(url)
                entries.append({"url": url, "md5": item["md5"] if item["method"].upper() == "MD5" else None})
    return entries, len(products) if product_count is None else product_count


def read_saved_xml_result(session, result_url, log=print):
    """Read completed XML directly; return None if EAS has expired the result."""
    try:
        text = session.read_text(result_url)
    except EasAuthError:
        raise
    except EasError as error:
        detail = str(error).lower()
        if "http 404" in detail or "http 410" in detail or "no such job_id" in detail or "expired" in detail:
            log("Saved EAS XML result has expired; a new metadata job is needed.")
            return None
        raise

    job = parse_job(text)
    if job is not None:
        detail = json.dumps(job).lower()
        if str(job.get("status", "")).upper() == "ERROR" and (
            "no such job_id" in detail or "expired" in detail
        ):
            log("Saved EAS XML result has expired; a new metadata job is needed.")
            return None
        raise EasJobError("Saved EAS XML result URL returned job status %s instead of XML." % job.get("status"))
    if not text.lstrip().startswith("<"):
        raise EasJobError("Saved EAS XML result URL did not return product XML.")
    return split_product_documents(text)


def load_xml_documents(session, args, log=print, result_url=None):
    """Reuse a completed result URL when available, otherwise submit one metadata job."""
    if result_url:
        log("Reading XML from saved EAS result URL...")
        documents = read_saved_xml_result(session, result_url, log)
        if documents is not None:
            return documents
    log("Querying EAS for product metadata (one async job)...")
    text = run_rest_job(
        session,
        build_metadata_url(args.data_product, args.query, args.project),
        args.poll_interval,
        timeout=args.job_timeout,
        log=log,
    )
    return split_product_documents(text)


def main(argv=None, files=None, log=print):
    """Run the tool. `files` is an optional explicit list of DSS URLs that skips the data lookup."""
    args = build_parser().parse_args(argv)
    if args.max_files < 0:
        raise SystemExit("--max_files must be positive or zero for no limit.")
    if args.from_shell is not None or args.from_list is not None:
        if files is not None or EMBEDDED_JOB or args.data_product or args.query or args.download in ("xml", "both"):
            raise SystemExit("Saved lists are for data files only. Use the standalone downloader without a query.")
        try:
            files = read_shell_urls(args.from_shell) if args.from_shell is not None else read_saved_urls(args.from_list)
        except (OSError, ValueError) as error:
            raise SystemExit("Cannot read saved file list: %s" % error)
        args.download = "data"
    elif args.download is None:
        args.download = "xml"
    if args.xml_output_dir is None:
        args.xml_output_dir = os.path.join(args.output_root, "eas-xml") if args.output_root else "eas-xml"
    if args.data_output_dir is None:
        args.data_output_dir = os.path.join(args.output_root, "eas-data") if args.output_root else "eas-data"
    if args.list_only and log is print:
        # Keep the output usable as a list of URLs, even when jobs need polling.
        log = lambda message: print(message, file=sys.stderr)
    checksums = {}
    if files is None and EMBEDDED_JOB:
        files = EMBEDDED_JOB.get("files")
        if files is None and "files_gzip" in EMBEDDED_JOB:
            packed = base64.b64decode(EMBEDDED_JOB["files_gzip"])
            files = gzip.decompress(packed).decode("utf-8").splitlines()
        checksums = EMBEDDED_JOB.get("checksums", {})
    want_xml = args.download in ("xml", "both") and not args.list_only
    want_data = args.download in ("data", "both")
    xml_result_url = args.xml_result_url or (EMBEDDED_JOB or {}).get("xml_result_url")
    if not args.data_product and (files is None or want_xml):
        raise SystemExit("--data_product is required.")
    if files is not None:
        if args.max_files:
            files = files[:args.max_files]
        if args.list_only:
            for url in files:
                print(url)
            return 0
    username, password = resolve_credentials(args)
    session = EasSession(username, password, verify_ssl=not args.insecure)

    try:
        if files is None:
            if want_xml and not want_data and xml_result_url:
                documents = load_xml_documents(session, args, log, xml_result_url)
                save_xml_products(documents, args.xml_output_dir, args.data_product, log)
                entries, product_count = [], len(documents)
            else:
                entries, product_count = collect_files(session, args, log)
                if product_count is None:
                    log("Found %d distinct data file(s)" % len(entries))
                else:
                    log("Found %d product(s) and %d data file(s)" % (product_count, len(entries)))
            if args.max_files:
                entries = entries[:args.max_files]
            if args.list_only:
                for entry in entries:
                    print(entry["url"])
                return 0
        else:
            entries = [{"url": url, "md5": checksums.get(url)} for url in files]
            if want_xml:
                documents = load_xml_documents(session, args, log, xml_result_url)
                save_xml_products(documents, args.xml_output_dir, args.data_product, log)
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
    except (EasError, ValueError, csv.Error, socket.timeout) as error:
        print("Error: %s" % error, file=sys.stderr)
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    sys.exit(main())
