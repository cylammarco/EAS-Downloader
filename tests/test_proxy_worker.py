from pathlib import Path
import unittest


WORKER = (Path(__file__).resolve().parents[1] / "proxy-worker.js").read_text()


class ProxyWorkerTest(unittest.TestCase):
    def test_proxy_allows_public_page_and_loopback_http_origins(self):
        self.assertIn("function isAllowedOrigin(origin)", WORKER)
        self.assertIn('url.protocol === "http:"', WORKER)
        self.assertIn('"localhost"', WORKER)
        self.assertIn('"127.0.0.1"', WORKER)
        self.assertIn('"[::1]"', WORKER)

    def test_proxy_uses_origin_helper_for_cors_and_access_control(self):
        self.assertEqual(WORKER.count("isAllowedOrigin(origin)"), 3)

    def test_proxy_allows_only_rest_hosts_and_dss(self):
        self.assertIn('"eas-dps-rest-ops.esac.esa.int"', WORKER)
        self.assertIn('const EAS_REST_NODE_HOST_RE = /^eas-dps-rest-ops-node\\d+\\.esac\\.esa\\.int$/i;', WORKER)
        self.assertIn('"euclidsoc.esac.esa.int"', WORKER)
        self.assertIn("function isAllowedTarget(target)", WORKER)
        self.assertIn('target.protocol === "https:"', WORKER)
        self.assertNotIn("eas-dps-cus-ops.esac.esa.int", WORKER)

    def test_legacy_object_xml_chunk_and_dssget_paths_are_removed(self):
        self.assertNotIn("resolve-object-xml-chunk", WORKER)
        self.assertNotIn("resolveObjectXmlChunk", WORKER)
        self.assertNotIn("DSSGET", WORKER)
        self.assertNotIn('payload.requestHeaders', WORKER)

    def test_proxy_normalizes_legacy_base64_and_complete_basic_headers(self):
        self.assertIn("function normalizeBasicAuth(value)", WORKER)
        self.assertIn('rawValue.replace(/^Basic\\s+/i, "")', WORKER)
        self.assertIn("const authHeaderValue = normalizeBasicAuth(payload.authHeaderValue);", WORKER)

    def test_proxy_rejects_unapproved_target_hosts(self):
        self.assertIn("if (!isAllowedTarget(target))", WORKER)
        self.assertIn("Proxy target URL allowlist blocked", WORKER)


if __name__ == "__main__":
    unittest.main()
