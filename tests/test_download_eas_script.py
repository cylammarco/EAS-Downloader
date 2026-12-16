import base64
import gzip
import hashlib
import http.server
import importlib.util
import io
import json
import os
import socketserver
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit


MODULE_PATH = Path(__file__).resolve().parents[1] / "download_eas_script.py"
SPEC = importlib.util.spec_from_file_location("download_eas_script", MODULE_PATH)
DOWNLOADER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DOWNLOADER)

GOOD_AUTH = "Basic " + __import__("base64").b64encode(b"user:secret").decode()
FILES = {"EUC_A.fits": b"A" * 5000, "EUC_B.fits": b"B" * 3000, "EUC_C.fits": b"C" * 100}
SHE_PRODUCT = "DpdSheMetaCalFinalCatalog"
SHE_QUERY = "Header.PlanId=SHE_EmpiricalCalibMetaCal_EUCLID_1.0.6-DATA_RELEASE-example-PLAN-000002"


def she_xml(product_id, name, content):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<she:DpdSheMetaCalFinalCatalog xmlns:she="urn:she">'
        "<Header><ProductId><LimitedString>%s</LimitedString></ProductId></Header>"
        '<Data><Measurements><DataStorage><DataContainer checksumMethod="MD5" checksumValue="%s">'
        "<FileName>%s</FileName></DataContainer></DataStorage></Measurements></Data>"
        "<Parameters><Parameter><Files><FileName>settings.xml</FileName></Files></Parameter></Parameters>"
        "</she:DpdSheMetaCalFinalCatalog>" % (product_id, hashlib.md5(content).hexdigest(), name)
    )


def product_xml(product_id, file_name, content):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<ns:DpdVisCalibratedQuadFrame xmlns:ns=\"http://euclid.esa.org/schema/dpd\">"
        "<Header><ProductId>%s</ProductId><ProductType>DpdVisCalibratedQuadFrame</ProductType></Header>"
        '<Data><DataStorage><DataContainer filestatus="PROPOSED" checksumMethod="MD5" checksumValue="%s">'
        "<FileName>%s</FileName></DataContainer></DataStorage></Data></ns:DpdVisCalibratedQuadFrame>"
        % (product_id, hashlib.md5(content).hexdigest(), file_name)
    )


class FakeEas(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state = None

    def log_message(self, *args):
        pass

    def reply(self, status, body, content_type="text/plain", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        state = self.server.state
        state["requests"].append((self.path, dict(self.headers)))
        if self.headers.get("Authorization") != GOOD_AUTH:
            self.reply(403, b"Secure server - provide authorization")
            return
        parts = urlsplit(self.path)
        if parts.path == "/REST":
            self.handle_rest(parts, state)
        elif parts.path.lstrip("/") in FILES:
            self.handle_file(parts.path.lstrip("/"))
        else:
            self.reply(404, b"not found")

    def handle_rest(self, parts, state):
        params = parse_qsl(parts.query, keep_blank_values=True)
        job_id = dict(params).get("job_id")
        step = "submit" if job_id is None else "result" if "result" in dict(params) else "poll"
        if state.get("truncate_once") == step:
            state["truncate_once"] = None
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b'{"status":')
            self.close_connection = True
            return
        if job_id is None:
            if state["submission_failures"]:
                status = state["submission_failures"].pop(0)
                self.reply(status, ("error code: %d" % status).encode())
                return
            state["submitted"].append(params)
            if state.get("rejected_field") and state["rejected_field"] in dict(params).get("fields", ""):
                self.reply(400, b"Unsupported field Data.DataStorage.DataContainer.FileName")
                return
            body = json.dumps({"status": "RUNNING", "url": "http://%s/REST?job_id=1" % self.headers["Host"]})
            self.reply(200, body.encode(), "application/json")
        elif "result" in dict(params):
            query = dict(state["submitted"][-1])
            fields = query.get("fields")
            products = state.get("products", {"prod-" + name: name for name in FILES})
            id_filter = query.get(DOWNLOADER.PRODUCT_ID_FIELD)
            if id_filter:
                ids = id_filter[9:-1].split(",") if id_filter.startswith("includes(") else [id_filter]
                products = {p: products[p] for p in ids if p in products}
            if fields == DOWNLOADER.PRODUCT_ID_FIELD:
                text = '"Header.ProductId.LimitedString"\r\n' + "".join('"%s"\r\n' % p for p in products)
                self.reply(200, text.encode(), "text/csv")
            elif fields and ":" not in fields:
                text = fields + "\n" + "".join('"%s"\n' % name for name in products.values())
                self.reply(200, text.encode(), "text/csv")
            elif fields:
                text = fields.replace(":", ",") + "\n"
                text += "".join("%s,%s\n" % (p, name) for p, name in products.items())
                self.reply(200, text.encode(), "text/csv")
            else:
                describe = she_xml if query.get("class_name") == SHE_PRODUCT else product_xml
                text = "".join(describe(p, name, FILES.get(name, b"")) for p, name in products.items())
                self.reply(200, text.encode(), "application/xml")
        elif state["poll_failures"]:
            status = state["poll_failures"].pop(0)
            self.reply(status, ("error code: %d" % status).encode())
        elif state.get("job_status"):
            self.reply(200, json.dumps({"status": state["job_status"], "url": self.path}).encode(), "application/json")
        elif state["polls"] < state["polls_needed"]:
            state["polls"] += 1
            body = json.dumps({"status": "RUNNING", "url": "http://%s/REST?job_id=1" % self.headers["Host"]})
            self.reply(200, body.encode(), "application/json")
        else:
            body = json.dumps({"status": "FINISHED", "url": "http://%s/REST?job_id=1&result=1" % self.headers["Host"]})
            self.reply(200, body.encode(), "application/json")

    def handle_file(self, name):
        if self.server.state.get("dss_failure"):
            self.reply(self.server.state["dss_failure"], b"failed")
            return
        data = FILES[name]
        range_header = self.headers.get("Range")
        if range_header:
            start = int(range_header.split("=")[1].rstrip("-"))
            self.reply(206, data[start:], "application/octet-stream")
        else:
            self.reply(200, data, "application/octet-stream")


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connections = 0

    def get_request(self):
        request = super().get_request()
        self.connections += 1
        return request


class FakeServerCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingServer(("127.0.0.1", 0), FakeEas)
        self.server.state = {
            "requests": [],
            "submitted": [],
            "polls": 0,
            "polls_needed": 2,
            "submission_failures": [],
            "poll_failures": [],
        }
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.netloc = "127.0.0.1:%d" % self.server.server_address[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.sessions = []

    def tearDown(self):
        for session in self.sessions:
            session.close()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def session(self, password="secret"):
        session = DOWNLOADER.EasSession(
            "user", password, use_tls=False, host_check=lambda host: True, sleep=lambda seconds: None
        )
        self.sessions.append(session)
        return session

    def url(self, path):
        return "http://%s/%s" % (self.netloc, path)


class QueryConstructionTest(unittest.TestCase):
    def test_metadata_strategy_is_scoped_to_exact_ids_and_she_plan_filters(self):
        lookup = DOWNLOADER.lookup_strategy
        self.assertEqual(lookup(SHE_PRODUCT, SHE_QUERY, 0), "metadata")
        self.assertEqual(lookup(SHE_PRODUCT, SHE_QUERY, 10), "preview")
        self.assertEqual(lookup(SHE_PRODUCT, SHE_QUERY, 200, "table"), "table")
        self.assertEqual(lookup(SHE_PRODUCT, SHE_QUERY, 10, "links"), "links")
        self.assertEqual(lookup("DpdVisCalibratedQuadFrame", SHE_QUERY, 0), "table")
        self.assertEqual(lookup("DpdVisCalibratedQuadFrame", "Header.ProductId.LimitedString=prod-1", 10), "metadata")
        for query in ("", "Header.PlanId!=ABC", "Header.PlanId like SHE%", "Header.PlanId=includes(a,b)",
                      "Header.DataSetRelease=DR1_R1"):
            with self.subTest(query=query):
                self.assertEqual(lookup(SHE_PRODUCT, query, 0), "table")

    def test_product_specific_fields_also_work_without_a_local_catalogue(self):
        self.assertEqual(DOWNLOADER.primary_file_field(SHE_PRODUCT), "Data.Measurements.DataStorage.DataContainer.FileName")
        with patch.object(DOWNLOADER, "EMBEDDED_JOB", {"data_product": "DpdExample", "file_field": "Data.Model.FileName"}):
            self.assertEqual(DOWNLOADER.primary_file_field("DpdExample"), "Data.Model.FileName")
            self.assertEqual(DOWNLOADER.primary_file_field("DpdVisCalibratedQuadFrame"), DOWNLOADER.DATA_FILE_NAME_FIELD)

    def test_spaces_around_equals_are_accepted(self):
        url = DOWNLOADER.build_metadata_url("DpdVisCalibratedQuadFrame", "Header.DataSetRelease = DR1_R1", "EUCLID")

        self.assertEqual(
            url,
            "https://eas-dps-rest-ops.esac.esa.int/REST?class_name=DpdVisCalibratedQuadFrame"
            "&Header.DataSetRelease=DR1_R1&PROJECT=EUCLID&make_asy=True",
        )

    def test_empty_query_matches_all_with_the_product_id_filter(self):
        url = DOWNLOADER.build_metadata_url("DpdVisCalibratedQuadFrame", "", "EUCLID")

        self.assertIn("Header.ProductId.LimitedString!=%22%22", url)
        self.assertNotIn("&&", url)

    def test_comparison_operators_use_the_harvester_suffix_syntax(self):
        pairs = DOWNLOADER.parse_query("Data.TileIndex>=10&Data.TileIndex<20&Header.Curator!=bob&A>1&B<=2")

        self.assertEqual(
            pairs,
            [
                ("Data.TileIndex.ge", "10"),
                ("Data.TileIndex.lt", "20"),
                ("Header.Curator!", "bob"),
                ("A.gt", "1"),
                ("B.le", "2"),
            ],
        )

    def test_sql_like_is_converted_to_rest_wildcards(self):
        pairs = DOWNLOADER.parse_query("Header.DataSetRelease LIKE DR1_WL%_R1")

        self.assertEqual(pairs, [("Header.DataSetRelease", "like*DR1_WL*_R1")])

    def test_malformed_token_is_rejected(self):
        with self.assertRaises(ValueError):
            DOWNLOADER.parse_query("not a condition")

    def test_listing_job_requests_only_product_id_and_file_name(self):
        url = DOWNLOADER.build_listing_url("DpdVisCalibratedQuadFrame", "", "EUCLID")

        self.assertIn("fields=Header.ProductId.LimitedString:Data.DataStorage.DataContainer.FileName", url)

    def test_file_urls_use_the_dss_without_double_slashes(self):
        self.assertEqual(DOWNLOADER.dss_url("/a/b c.fits"), "https://euclidsoc.esac.esa.int/a/b%20c.fits")
        with self.assertRaises(ValueError):
            DOWNLOADER.dss_url("  ")


class ParsingTest(unittest.TestCase):
    def test_one_column_listing_with_or_without_header(self):
        for header in ("", "FileName\n", DOWNLOADER.SHE_FILE_NAME_FIELD + "\n"):
            files = DOWNLOADER.parse_file_listing(header + '"a,b.fits"\na.fits\na.fits\n', links_only=True)
            self.assertEqual([item["name"] for item in files], ["a,b.fits", "a.fits"])
            self.assertEqual([item["product_id"] for item in files], ["", ""])
        with self.assertRaises(DOWNLOADER.EasError):
            DOWNLOADER.parse_file_listing("wrong,columns\n", links_only=True)

    def test_streaming_xml_handles_split_declarations_utf8_and_concatenated_products(self):
        a = she_xml("p1", "café.fits", b"a")
        b = she_xml("p2", "two.fits", b"b")
        for chunk_size in (1, 3, 7, 121, 1024):
            with self.subTest(chunk_size=chunk_size), patch.object(DOWNLOADER, "CHUNK_SIZE", chunk_size):
                products = DOWNLOADER.read_product_reply(io.BytesIO((a + b + b.split("\n", 1)[1]).encode()))
                self.assertEqual([p["product_id"] for p in products], ["p1", "p2", "p2"])
                self.assertEqual([f["name"] for p in products for f in p["files"]], ["café.fits", "two.fits", "two.fits"])
                self.assertEqual(products[0]["files"][0]["md5"], hashlib.md5(b"a").hexdigest())

    def test_streaming_xml_rejects_incomplete_or_login_responses(self):
        for value in ("<html>login</html>", she_xml("id", "x", b"")[:-4], "<broken>", "<prod><a></prod>"):
            with self.subTest(value=value[:15]), self.assertRaises(DOWNLOADER.EasError):
                DOWNLOADER.read_product_reply(io.BytesIO(value.encode()))
        self.assertEqual(DOWNLOADER.read_product_reply(io.BytesIO(b'{"status":"RUNNING"}')), '{"status":"RUNNING"}')

    def test_concatenated_documents_are_split_and_described(self):
        text = product_xml("p1", "one.fits", b"1") + product_xml("p2", "two.fits", b"2")

        documents = DOWNLOADER.split_product_documents(text)
        described = [DOWNLOADER.describe_product(document) for document in documents]

        self.assertEqual([item["product_id"] for item in described], ["p1", "p2"])
        self.assertEqual(described[0]["files"][0]["name"], "one.fits")
        self.assertEqual(described[0]["files"][0]["md5"], hashlib.md5(b"1").hexdigest())

    def test_listing_csv_with_and_without_header_is_deduplicated(self):
        with_header = "Header.ProductId.LimitedString,Data.DataStorage.DataContainer.FileName\np1,a.fits\np2,a.fits\np3,b.fits\n"
        without_header = "p1,a.fits\np2,b.fits\n"

        product_ids = set()
        files = DOWNLOADER.parse_file_listing(with_header, product_ids=product_ids)
        self.assertEqual([item["name"] for item in files], ["a.fits", "b.fits"])
        self.assertEqual(product_ids, {"p1", "p2", "p3"})
        self.assertEqual([item["name"] for item in DOWNLOADER.parse_file_listing(without_header)], ["a.fits", "b.fits"])

    def test_id_preview_preserves_order_skips_duplicates_and_counts_all_products(self):
        source = '"Header.ProductId.LimitedString"\r\n"p3"\r\n"p3"\r\n\r\n"p1"\r\n"p2"'
        self.assertEqual(DOWNLOADER.parse_product_ids(source, 2), (["p3", "p1"], 3))
        with self.assertRaises(DOWNLOADER.EasError):
            DOWNLOADER.parse_product_ids("ProductId,FileName\np1,a.fits", 1)

    def test_preview_reads_only_primary_storage_and_preserves_checksum(self):
        metadata = product_xml("p1", "frame.fits", b"frame").replace(
            "<Data>", "<Data><PsfModelStorage><DataContainer><FileName>psf.fits</FileName></DataContainer></PsfModelStorage>"
        )
        full = DOWNLOADER.describe_product(metadata)
        self.assertEqual([item["name"] for item in full["files"]], ["psf.fits", "frame.fits"])
        preview = DOWNLOADER.describe_product(metadata, primary_only=True)
        self.assertEqual([item["name"] for item in preview["files"]], ["frame.fits"])
        self.assertEqual(preview["files"][0]["md5"], hashlib.md5(b"frame").hexdigest())

    def test_malformed_csv_is_not_a_successful_empty_listing(self):
        with self.assertRaises(DOWNLOADER.EasError):
            DOWNLOADER.parse_file_listing("Header.ProductId.LimitedString\np1")
        with self.assertRaises(DOWNLOADER.EasError):
            DOWNLOADER.parse_file_listing("a.fits")
        self.assertEqual(DOWNLOADER.parse_file_listing('\n\nFileName,ProductId\n"a,b.fits",p1'),
                         [{"product_id": "p1", "name": "a,b.fits"}])

    def test_xml_files_are_written_one_per_product(self):
        documents = DOWNLOADER.split_product_documents(product_xml("p1", "one.fits", b"1") + product_xml("p2", "two.fits", b"2"))
        with tempfile.TemporaryDirectory() as directory:
            DOWNLOADER.save_xml_products(documents, directory, log=lambda message: None)

            names = sorted(os.listdir(directory))

        self.assertEqual(names, ["DpdVisCalibratedQuadFrame__p1.xml", "DpdVisCalibratedQuadFrame__p2.xml"])

    def test_job_status_parses_json_and_python_dict_text(self):
        self.assertEqual(DOWNLOADER.parse_job('{"status": "RUNNING", "url": "u"}')["status"], "RUNNING")
        self.assertEqual(DOWNLOADER.parse_job("{'status': 'FINISHED', 'url': 'u'}")["status"], "FINISHED")
        self.assertIsNone(DOWNLOADER.parse_job("<xml/>"))


class SecurityTest(unittest.TestCase):
    def test_credentials_are_never_sent_outside_eas(self):
        session = DOWNLOADER.EasSession("user", "secret")

        for url in (
            "https://evil.example.com/REST",
            "https://other.esac.esa.int/REST",
            "http://eas-dps-rest-ops.esac.esa.int/REST",
            "https://esac.esa.int.evil.com/",
            "https://euclidsoc.esac.esa.int:8443/",
            "https://user@euclidsoc.esac.esa.int/",
        ):
            with self.assertRaises(DOWNLOADER.EasError):
                session.open(url)
        self.assertEqual(session.connections_opened, 0)

        for host in (
            "eas-dps-rest-ops.esac.esa.int",
            "eas-dps-rest-ops-node12.esac.esa.int",
            "euclidsoc.esac.esa.int",
        ):
            with self.subTest(host=host):
                self.assertIsNotNone(DOWNLOADER.TRUSTED_HOST_RE.fullmatch(host))

    def test_password_is_not_a_cli_argument(self):
        options = {option for action in DOWNLOADER.build_parser()._actions for option in action.option_strings}
        self.assertNotIn("--password", options)

    def test_password_uses_getpass_when_environment_variable_is_empty(self):
        args = DOWNLOADER.build_parser().parse_args(["--username", "user"])
        with patch.dict(os.environ, {"EAS_PASSWORD": ""}), patch.object(
            DOWNLOADER.getpass, "getpass", return_value="entered-in-terminal"
        ) as prompt:
            credentials = DOWNLOADER.resolve_credentials(args)

        self.assertEqual(credentials, ("user", "entered-in-terminal"))
        prompt.assert_called_once()

    def test_script_does_not_write_credentials_to_disk(self):
        source = MODULE_PATH.read_text()

        self.assertNotIn("open(args.password", source)
        self.assertNotIn('"w").write(password', source)


class RestFlowTest(FakeServerCase):
    def test_async_job_is_polled_until_finished_and_returns_the_result(self):
        session = self.session()

        text = DOWNLOADER.run_rest_job(session, self.url("REST?class_name=X"), log=lambda message: None, sleep=lambda s: None)

        self.assertIn("prod-EUC_A.fits", text)
        self.assertEqual(self.server.state["polls"], 2)
        self.assertEqual(self.server.connections, 1)

    def test_transient_poll_failure_retries_same_job_without_new_submission(self):
        self.server.state["poll_failures"] = [520]
        session = self.session()

        text = DOWNLOADER.run_rest_job(
            session,
            self.url("REST?class_name=X"),
            log=lambda message: None,
            sleep=lambda seconds: None,
        )

        self.assertIn("prod-EUC_A.fits", text)
        self.assertEqual(len(self.server.state["submitted"]), 1)
        self.assertEqual(self.server.connections, 1)

    def test_async_job_submission_is_not_retried_after_transient_failure(self):
        self.server.state["submission_failures"] = [520]
        session = self.session()

        with self.assertRaises(DOWNLOADER.EasTransientError):
            DOWNLOADER.run_rest_job(session, self.url("REST?class_name=X"), log=lambda message: None)

        self.assertEqual(len(self.server.state["requests"]), 1)
        self.assertEqual(self.server.state["submitted"], [])

    def test_incomplete_submission_is_never_replayed(self):
        self.server.state["truncate_once"] = "submit"
        with self.assertRaises(DOWNLOADER.EasTransientError):
            DOWNLOADER.run_rest_job(self.session(), self.url("REST?class_name=X"))
        self.assertEqual(len(self.server.state["requests"]), 1)

    def test_dropped_result_retries_only_that_result(self):
        self.server.state["truncate_once"] = "result"
        result = DOWNLOADER.run_rest_job(self.session(), self.url("REST?class_name=X"),
                                         log=lambda message: None, sleep=lambda s: None)
        self.assertIn("prod-EUC_A.fits", result)
        self.assertEqual(len(self.server.state["submitted"]), 1)
        requests = self.server.state["requests"]
        self.assertIn("result=1", requests[-1][0])
        self.assertEqual(requests[-1][0], requests[-2][0])

    def test_invalid_intervals_cannot_trigger_a_busy_poll_loop(self):
        for interval in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(DOWNLOADER.EasError):
                DOWNLOADER.run_rest_job(self.session(), self.url("REST?class_name=X"), poll_interval=interval)
        self.assertEqual(self.server.state["requests"], [])

    def test_bad_credentials_raise_an_auth_error_without_retrying(self):
        session = self.session(password="wrong")

        with self.assertRaises(DOWNLOADER.EasAuthError) as context:
            session.read_text(self.url("REST?class_name=X"))

        self.assertIn("Secure server - provide authorization", str(context.exception))
        self.assertEqual(len(self.server.state["requests"]), 1)

    def test_requests_use_basic_auth_and_never_the_legacy_dssget_header_by_default(self):
        session = self.session()
        DOWNLOADER.download_file(session, self.url("EUC_C.fits"), self.tmp.name)

        headers = self.server.state["requests"][0][1]
        self.assertEqual(headers["Authorization"], GOOD_AUTH)
        self.assertNotIn("Pragma", headers)


class DownloadTest(FakeServerCase):
    def entries(self, names):
        return [{"url": self.url(name), "md5": hashlib.md5(FILES[name]).hexdigest()} for name in names]

    def test_a_whole_file_list_uses_one_sustained_connection(self):
        session = self.session()

        counts = DOWNLOADER.download_files(session, self.entries(FILES), self.tmp.name, log=lambda message: None)

        self.assertEqual(counts["downloaded"], 3)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(session.connections_opened, 1)
        for name, data in FILES.items():
            self.assertEqual((Path(self.tmp.name) / name).read_bytes(), data)

    def test_existing_files_are_skipped_and_partial_files_resume(self):
        (Path(self.tmp.name) / "EUC_B.fits").write_bytes(FILES["EUC_B.fits"])
        (Path(self.tmp.name) / "EUC_A.fits.part").write_bytes(FILES["EUC_A.fits"][:1200])
        session = self.session()

        counts = DOWNLOADER.download_files(session, self.entries(["EUC_A.fits", "EUC_B.fits"]), self.tmp.name, log=lambda message: None)

        self.assertEqual((counts["downloaded"], counts["skipped"]), (1, 1))
        self.assertEqual((Path(self.tmp.name) / "EUC_A.fits").read_bytes(), FILES["EUC_A.fits"])
        range_headers = [h.get("Range") for _, h in self.server.state["requests"]]
        self.assertIn("bytes=1200-", range_headers)

    def test_checksum_mismatch_is_reported(self):
        entry = {"url": self.url("EUC_C.fits"), "md5": "0" * 32}

        counts = DOWNLOADER.download_files(self.session(), [entry], self.tmp.name, log=lambda message: None)

        self.assertEqual(counts["checksum"], 1)
        self.assertFalse((Path(self.tmp.name) / "EUC_C.fits").exists())
        self.assertFalse((Path(self.tmp.name) / "EUC_C.fits.part").exists())

    def test_missing_remote_file_is_counted_not_fatal(self):
        counts = DOWNLOADER.download_files(
            self.session(), [{"url": self.url("EUC_Z.fits"), "md5": None}], self.tmp.name, log=lambda message: None
        )

        self.assertEqual(counts["missing"], 1)

    def test_dss_failure_does_not_multiply_retry_loops(self):
        self.server.state["dss_failure"] = 520
        sleeps = []
        counts = DOWNLOADER.download_files(
            self.session(), self.entries(["EUC_A.fits"]), self.tmp.name, log=lambda _: None, sleep=sleeps.append
        )
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(len(self.server.state["requests"]), DOWNLOADER.MAX_ATTEMPTS)
        self.assertEqual(len(sleeps), DOWNLOADER.MAX_ATTEMPTS - 1)
        self.assertEqual(self.server.connections, 1)


class CommandLineTest(FakeServerCase):
    def run_main(self, *arguments, log=lambda _: None):
        patched = partial(DOWNLOADER.EasSession, use_tls=False, host_check=lambda host: True, sleep=lambda s: None)
        with patch.object(DOWNLOADER, "EasSession", patched), patch.object(
            DOWNLOADER, "EAS_REST_URL", "http://%s/REST" % self.netloc
        ), patch.object(DOWNLOADER, "BASE_DSS_URL", "http://%s/" % self.netloc), patch.dict(
            os.environ, {"EAS_USERNAME": "user", "EAS_PASSWORD": "secret"}
        ), patch.object(DOWNLOADER.time, "sleep", lambda s: None):
            return DOWNLOADER.main(list(arguments), log=log)

    def test_she_plan_streams_7000_products_in_one_filtered_job(self):
        self.server.state["products"] = {"she-%d" % i: "catalogue-%d.fits" % i for i in range(7000)}
        output = io.StringIO()
        with redirect_stdout(output):
            code = self.run_main("--data_product", SHE_PRODUCT, "--query", SHE_QUERY, "--download", "data", "--list_only")
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().splitlines(), [self.url(name) for name in self.server.state["products"].values()])
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(len(self.server.state["submitted"]), 1)
        self.assertEqual(dict(self.server.state["submitted"][0]), {
            "class_name": SHE_PRODUCT, "Header.PlanId": SHE_QUERY.split("=")[1], "make_asy": "True", "PROJECT": "EUCLID"
        })

    def test_she_table_and_links_modes_request_the_measurement_filename(self):
        for mode in ("table", "links"):
            with self.subTest(mode=mode), redirect_stdout(io.StringIO()) as output:
                code = self.run_main("--data_product", SHE_PRODUCT, "--query", SHE_QUERY, "--lookup", mode,
                                     "--download", "data", "--list_only", "--max_files", "2")
                self.assertEqual(code, 0)
                fields = dict(self.server.state["submitted"][-1])["fields"]
                expected = (DOWNLOADER.PRODUCT_ID_FIELD + ":" if mode == "table" else "") + DOWNLOADER.SHE_FILE_NAME_FIELD
                self.assertEqual(fields, expected)
                self.assertEqual(output.getvalue().splitlines(), [self.url(name) for name in list(FILES)[:2]])
        self.assertEqual(len(self.server.state["submitted"]), 2)

    def test_dbview_links_skip_rest_and_download_over_one_connection(self):
        path = Path(self.tmp.name) / "links.txt"
        path.write_text("\r\n".join(self.url(name) for name in list(FILES) * 2))
        self.assertEqual(self.run_main("--from_list", str(path), "--data_output_dir", self.tmp.name), 0)
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.server.state["submitted"], [])
        self.assertEqual(len(self.server.state["requests"]), len(FILES))
        for name, data in FILES.items():
            self.assertEqual((path.parent / name).read_bytes(), data)

    def test_data_download_runs_one_listing_job_and_one_connection(self):
        data_dir = os.path.join(self.tmp.name, "data")

        code = self.run_main(
            "--data_product", "DpdVisCalibratedQuadFrame", "--query", "Header.DataSetRelease = DR1_R1",
            "--download", "data", "--data_output_dir", data_dir,
        )

        self.assertEqual(code, 0)
        self.assertEqual(sorted(os.listdir(data_dir)), sorted(FILES))
        self.assertEqual(len(self.server.state["submitted"]), 1)
        submitted = dict(self.server.state["submitted"][0])
        self.assertEqual(submitted["Header.DataSetRelease"], "DR1_R1")
        self.assertEqual(submitted["PROJECT"], "EUCLID")
        self.assertEqual(self.server.connections, 1)

    def test_transient_listing_failure_does_not_submit_full_xml_fallback(self):
        self.server.state["poll_failures"] = [520, 520, 520]

        code = self.run_main(
            "--data_product", "DpdVisCalibratedQuadFrame", "--query", "Header.DataSetRelease = DR1_R1",
            "--download", "data", "--list_only",
        )

        self.assertEqual(code, 1)
        self.assertEqual(len(self.server.state["submitted"]), 1)
        self.assertIn("fields", dict(self.server.state["submitted"][0]))

    def test_both_mode_saves_xml_and_data_from_a_single_metadata_job(self):
        xml_dir = os.path.join(self.tmp.name, "xml")
        data_dir = os.path.join(self.tmp.name, "data")

        code = self.run_main(
            "--data_product", "DpdVisCalibratedQuadFrame", "--download", "both",
            "--xml_output_dir", xml_dir, "--data_output_dir", data_dir,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(os.listdir(xml_dir)), 3)
        self.assertEqual(len(os.listdir(data_dir)), 3)
        self.assertEqual(len(self.server.state["submitted"]), 1)
        self.assertNotIn("fields", dict(self.server.state["submitted"][0]))

    def test_list_only_prints_urls_without_downloading(self):
        data_dir = os.path.join(self.tmp.name, "data")

        code = self.run_main("--data_product", "DpdVisCalibratedQuadFrame", "--download", "data", "--list_only", "--data_output_dir", data_dir)

        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(data_dir))

    def test_max_files_limits_the_download(self):
        data_dir = os.path.join(self.tmp.name, "data")

        self.run_main("--data_product", "DpdVisCalibratedQuadFrame", "--download", "data", "--max_files", "1", "--data_output_dir", data_dir)

        self.assertEqual(len(os.listdir(data_dir)), 1)
        self.assertEqual(len(self.server.state["submitted"]), 2)
        self.assertEqual(dict(self.server.state["submitted"][-1])[DOWNLOADER.PRODUCT_ID_FIELD], "prod-EUC_A.fits")
        self.assertEqual(self.server.connections, 1)

    def test_ten_file_preview_only_resolves_ten_ids_from_a_large_release(self):
        products = {"id-%05d" % i: "file-%05d.fits" % i for i in range(12057)}
        self.server.state["products"] = products
        self.server.state["polls_needed"] = 0
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as progress:
            code = self.run_main(
                "--data_product", "DpdVisCalibratedQuadFrame", "--project", "EUCLID",
                "--query", "Header.DataSetRelease = DR1_R1", "--max_files", "10", "--list_only",
                log=print,
            )

        self.assertEqual(code, 0)
        self.assertIn("10 of 12057", progress.getvalue())
        self.assertEqual([url.split("/")[-1] for url in out.getvalue().splitlines()], list(products.values())[:10])
        first, second = map(dict, self.server.state["submitted"])
        self.assertEqual(first["fields"], DOWNLOADER.PRODUCT_ID_FIELD)
        self.assertEqual(first["Header.DataSetRelease"], "DR1_R1")
        self.assertEqual(second[DOWNLOADER.PRODUCT_ID_FIELD], "includes(%s)" % ",".join(list(products)[:10]))
        self.assertNotIn("fields", second)
        self.assertEqual(second["make_asy"], "True")
        self.assertEqual(second["PROJECT"], "EUCLID")
        self.assertEqual(self.server.connections, 1)

    def test_empty_id_result_skips_file_lookup(self):
        self.server.state["products"] = {}
        code = self.run_main("--data_product", "DpdX", "--max_files", "10", "--download", "data", "--list_only")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.server.state["submitted"]), 1)

    def test_rejected_bulk_file_field_keeps_original_filter_for_xml(self):
        self.server.state["rejected_field"] = DOWNLOADER.DATA_FILE_NAME_FIELD
        with redirect_stdout(io.StringIO()) as out:
            code = self.run_main("--data_product", "DpdX", "--query", "Header.DataSetRelease=DR1_R1",
                                 "--download", "data", "--list_only")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.getvalue().splitlines()), 3)
        listing, metadata = map(dict, self.server.state["submitted"])
        self.assertNotIn("fields", metadata)
        self.assertEqual(metadata["Header.DataSetRelease"], listing["Header.DataSetRelease"])

    def test_terminal_status_and_timeout_never_start_another_job(self):
        self.server.state["job_status"] = "ABORTED"
        for timeout in ("300", "1"):
            self.server.state["submitted"].clear()
            code = self.run_main("--data_product", "DpdX", "--download", "data", "--job_timeout", timeout)
            self.assertEqual(code, 1)
            self.assertEqual(len(self.server.state["submitted"]), 1)

    def test_authentication_failure_returns_a_distinct_exit_code(self):
        with patch.dict(os.environ, {"EAS_PASSWORD": "wrong"}):
            patched = partial(DOWNLOADER.EasSession, use_tls=False, host_check=lambda host: True, sleep=lambda s: None)
            with patch.object(DOWNLOADER, "EasSession", patched), patch.object(
                DOWNLOADER, "EAS_REST_URL", "http://%s/REST" % self.netloc
            ):
                code = DOWNLOADER.main(["--username", "user", "--data_product", "DpdX", "--download", "data"])

        self.assertEqual(code, 2)

    def test_explicit_file_list_downloads_without_a_query(self):
        data_dir = os.path.join(self.tmp.name, "data")
        patched = partial(DOWNLOADER.EasSession, use_tls=False, host_check=lambda host: True, sleep=lambda s: None)
        with patch.object(DOWNLOADER, "EasSession", patched), patch.dict(os.environ, {"EAS_USERNAME": "user", "EAS_PASSWORD": "secret"}):
            code = DOWNLOADER.main(["--download", "data", "--data_output_dir", data_dir], files=[self.url("EUC_A.fits"), self.url("EUC_C.fits")], log=lambda m: None)

        self.assertEqual(code, 0)
        self.assertEqual(self.server.state["submitted"], [])
        self.assertEqual(self.server.connections, 1)

    def write_shell_export(self):
        script = Path(self.tmp.name) / "eas_download.sh"
        lines = ['url = "%s"' % self.url(name) for name in FILES]
        script.write_text("\n".join(["remote-name-all", *lines, "EOF", "cd .."]))
        return str(script)

    def test_saved_shell_export_downloads_data_over_one_connection_without_a_query(self):
        output = Path(self.tmp.name) / "data"
        code = self.run_main("--from_shell", self.write_shell_export(), "--data_output_dir", str(output))
        self.assertEqual(code, 0)
        self.assertEqual(self.server.state["submitted"], [])
        self.assertEqual(self.server.connections, 1)
        for name, data in FILES.items():
            self.assertEqual((output / name).read_bytes(), data)

    def test_saved_shell_export_stops_on_first_authorization_failure(self):
        self.server.state["dss_failure"] = 403
        with redirect_stderr(io.StringIO()):
            code = self.run_main("--from_shell", self.write_shell_export(), "--data_output_dir", self.tmp.name)
        self.assertEqual(code, 2)
        self.assertEqual(len(self.server.state["requests"]), 1)
        self.assertEqual(self.server.state["submitted"], [])

    def test_embedded_preview_checksums_require_no_metadata_query(self):
        url = self.url("EUC_B.fits")
        job = {"files": [url], "checksums": {url: "0" * 32}, "download": "data"}
        with patch.object(DOWNLOADER, "EMBEDDED_JOB", job):
            code = self.run_main("--data_output_dir", self.tmp.name)
        self.assertEqual(code, 1)
        self.assertEqual(self.server.state["submitted"], [])
        self.assertEqual(len(self.server.state["requests"]), 1)
        self.assertFalse((Path(self.tmp.name) / "EUC_B.fits").exists())

    def test_compressed_bulk_listing_reuses_all_urls_without_repeating_the_query(self):
        urls = [self.url(name) for name in FILES]
        packed = base64.b64encode(gzip.compress("\n".join(urls).encode())).decode("ascii")
        with patch.object(DOWNLOADER, "EMBEDDED_JOB", {"files_gzip": packed, "download": "data"}):
            code = self.run_main("--data_output_dir", self.tmp.name)
        self.assertEqual(code, 0)
        self.assertEqual(self.server.state["submitted"], [])
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(sorted(os.listdir(self.tmp.name)), sorted(FILES))


class EmbeddedJobTest(unittest.TestCase):
    def test_saved_lists_print_offline_without_a_login(self):
        urls = [DOWNLOADER.dss_url(name) for name in FILES]
        packed = base64.b64encode(gzip.compress("\n".join(urls).encode())).decode()
        with tempfile.TemporaryDirectory() as tmp, patch.object(DOWNLOADER, "resolve_credentials") as login, patch.object(
            DOWNLOADER, "EasSession"
        ) as connect:
            script = Path(tmp) / "eas_download.sh"
            script.write_text(
                "# Old Shell / Data export\r\ncurl --config - <<'EOF'\r\nremote-name-all\r\n"
                + "".join('url = "%s"\r\n' % url for url in urls) + "EOF\r\ncd .."
            )
            for job, flags in [
                (None, ["--from_shell", str(script)]),
                ({"files_gzip": packed, "download": "data"}, []),
                ({"files": urls, "download": "both"}, []),
            ]:
                output = io.StringIO()
                with patch.object(DOWNLOADER, "EMBEDDED_JOB", job), redirect_stdout(output):
                    self.assertEqual(DOWNLOADER.main(flags + ["--list_only", "--max_files", "2"]), 0)
                self.assertEqual(output.getvalue().splitlines(), urls[:2])
            login.assert_not_called()
            connect.assert_not_called()

    def test_incomplete_or_invalid_shell_exports_never_trigger_a_query(self):
        url = DOWNLOADER.dss_url("frame.fits")
        with tempfile.TemporaryDirectory() as tmp, patch.object(DOWNLOADER, "resolve_credentials") as login:
            script = Path(tmp) / "eas_download.sh"
            for content in (
                "", "remote-name-all\nEOF", 'remote-name-all\nurl = "%s"\n' % url,
                'remote-name-all\nurl = "%s"\n... preview truncated\nEOF' % url,
                'remote-name-all\nurl = "https://example.org/file"\nEOF',
                'remote-name-all\nurl = "https://user@euclidsoc.esac.esa.int/frame.fits"\nEOF',
                'remote-name-all\nurl = "%s?extra=1"\nEOF' % url,
            ):
                script.write_text(content)
                with self.assertRaisesRegex(SystemExit, "Cannot read saved file list"):
                    DOWNLOADER.main(["--from_shell", str(script)])
            with self.assertRaisesRegex(SystemExit, "data files only"):
                DOWNLOADER.main(["--from_shell", str(script), "--download", "both"])
            login.assert_not_called()

    def test_embedded_job_supplies_defaults(self):
        with patch.object(DOWNLOADER, "EMBEDDED_JOB", {"data_product": "DpdX", "query": "A=1", "project": "TEST", "download": "both"}):
            args = DOWNLOADER.build_parser().parse_args([])

        self.assertEqual((args.data_product, args.query, args.project, args.download), ("DpdX", "A=1", "TEST", "both"))


if __name__ == "__main__":
    unittest.main()
