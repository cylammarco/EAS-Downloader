import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = (ROOT / "index.html").read_text()
FIELD_CATALOGUE_GENERATOR = (ROOT / "tools" / "build_field_catalogue.py").read_text()
FIELD_CATALOGUE_INDEX = json.loads((ROOT / "fields" / "index.json").read_text())


class QueryAndDownloadUiTest(unittest.TestCase):
    def test_page_has_dark_first_branded_header_and_footer(self):
        self.assertIn('<html lang="en" data-theme="dark">', INDEX_HTML)
        self.assertIn('<title>EAS Downloader</title>', INDEX_HTML)
        self.assertIn('<header class="site-header">', INDEX_HTML)
        self.assertIn('<h1 class="brand-name">EAS Downloader</h1>', INDEX_HTML)
        self.assertIn('src="./images/University%20of%20Edinburgh%20Logo.png"', INDEX_HTML)
        self.assertIn('src="./images/Euclid_consortium_logo.png"', INDEX_HTML)
        self.assertIn('<footer class="site-footer">', INDEX_HTML)

    def test_footer_links_use_dr1_documentation_and_github(self):
        self.assertIn('href="https://eas-dps-cus-ops.esac.esa.int/"', INDEX_HTML)
        self.assertIn('href="http://st-dm.pages.euclid-sgs.uk/ST_DataModel/10.0.2/"', INDEX_HTML)
        self.assertIn('href="http://st-dm.pages.euclid-sgs.uk/data-product-doc/dmdr1/"', INDEX_HTML)
        self.assertIn('href="https://github.com/cylammarco/EAS-Downloader"', INDEX_HTML)
        self.assertIn('href="./privacy.html"', INDEX_HTML)
        self.assertNotIn("buttons.github.io", INDEX_HTML)
        self.assertIn('const DOC_CARD_BASE_URL = "http://st-dm.pages.euclid-sgs.uk/data-product-doc/dmdr1/";', INDEX_HTML)

    def test_footer_and_layout_support_adjustable_content_width(self):
        self.assertIn("justify-content: center;", INDEX_HTML)
        self.assertIn("width: min(var(--content-width, 1176px), calc(100% - 2.4rem));", INDEX_HTML)
        self.assertIn("background: var(--page);", INDEX_HTML)
        self.assertIn(':root[data-theme="light"] body {', INDEX_HTML)
        self.assertIn("@media (max-width: 980px)", INDEX_HTML)
        self.assertIn("@media (max-width: 760px)", INDEX_HTML)

    def test_width_handle_supports_drag_keyboard_and_reset(self):
        self.assertIn('id="widthHandle"', INDEX_HTML)
        self.assertIn('style.setProperty("--content-width", `${width}px`)', INDEX_HTML)
        self.assertIn('widthHandle.addEventListener("pointerdown"', INDEX_HTML)
        self.assertIn('widthHandle.addEventListener("pointermove", onMove)', INDEX_HTML)
        self.assertIn('widthHandle.addEventListener("keydown"', INDEX_HTML)
        self.assertIn('event.key !== "ArrowLeft" && event.key !== "ArrowRight"', INDEX_HTML)
        self.assertIn('widthHandle.addEventListener("dblclick"', INDEX_HTML)
        self.assertIn('style.removeProperty("--content-width")', INDEX_HTML)

    def test_theme_toggle_defaults_to_dark_on_every_page_load(self):
        self.assertIn('id="themeToggle"', INDEX_HTML)
        self.assertIn("function applyTheme(theme)", INDEX_HTML)
        self.assertIn("function toggleTheme()", INDEX_HTML)
        self.assertNotIn('localStorage.getItem("eas-downloader-theme")', INDEX_HTML)
        self.assertIn('applyTheme("dark");', INDEX_HTML)
        self.assertIn('themeToggleBtn.addEventListener("click", toggleTheme);', INDEX_HTML)

    def test_product_label_drops_pascalcase_and_query_is_optional(self):
        self.assertIn('<label for="dataProduct">Data Product Name</label>', INDEX_HTML)
        self.assertNotIn("(PascalCase)", INDEX_HTML)
        self.assertIn('placeholder="Leave empty to match all files', INDEX_HTML)
        query_textarea = re.search(r'<textarea\s+id="query"[\s\S]*?</textarea>', INDEX_HTML)
        self.assertIsNotNone(query_textarea)
        self.assertNotIn("required", query_textarea.group(0))
        self.assertIn('if (!username || !password || !dataProduct) {', INDEX_HTML)

    def test_query_and_download_are_separate_actions(self):
        self.assertIn('id="submitBtn" class="primary-btn" type="submit">Run Query</button>', INDEX_HTML)
        self.assertIn('id="stopQueryBtn" class="ghost-btn" type="button" disabled>Stop Query</button>', INDEX_HTML)
        self.assertIn('id="downloadSelectedBtn" class="primary-btn" type="button" disabled>Download Selected</button>', INDEX_HTML)
        self.assertIn('id="downloadSelectedXmlBtn" class="ghost-btn" type="button" disabled>Download Matching XML</button>', INDEX_HTML)

    def test_browser_auth_is_basic_auth_and_credentials_are_not_embedded(self):
        self.assertIn("return `Basic ${btoa(binary)}`;", INDEX_HTML)
        self.assertIn('EAS_USERNAME', INDEX_HTML)
        self.assertIn('EAS_PASSWORD', INDEX_HTML)
        self.assertNotIn('password: "', INDEX_HTML)

    def test_data_product_dropdowns_sort_alphabetically(self):
        self.assertIn("function sortSelectOptions(select)", INDEX_HTML)
        self.assertIn("ALPHABETICAL_COLLATOR.compare(left.textContent, right.textContent)", INDEX_HTML)
        self.assertIn("sortSelectOptions(dataProductTypeInput);", INDEX_HTML)
        self.assertIn("ALPHABETICAL_COLLATOR.compare(left.name, right.name)", INDEX_HTML)

    def test_doc_links_use_selected_product_card_path(self):
        self.assertIn("function updateDataProductDocLink()", INDEX_HTML)
        self.assertIn("const href = `${DOC_CARD_BASE_URL}${docPath}`;", INDEX_HTML)
        self.assertIn('dataProductDocLink.href = href;', INDEX_HTML)

    def test_query_builder_markup_and_field_catalogue_fallback(self):
        for element_id in ("queryBuilder", "builderFilter", "builderField", "builderOperator", "builderValue", "builderAddBtn"):
            self.assertIn(f'id="{element_id}"', INDEX_HTML)
        self.assertIn('const FIELD_CATALOGUE_URL = "./fields/";', INDEX_HTML)
        self.assertIn('fetch(`${FIELD_CATALOGUE_URL}index.json`)', INDEX_HTML)
        self.assertIn("availableProducts.has(dataProduct)", INDEX_HTML)
        self.assertIn('return readFieldCatalogue("header");', INDEX_HTML)
        self.assertIn("async function loadFieldCatalogue(dataProduct)", INDEX_HTML)
        self.assertTrue((ROOT / "fields" / "header.json").is_file())
        self.assertTrue((ROOT / "fields" / "index.json").is_file())
        self.assertIn("async function refreshQueryBuilder()", INDEX_HTML)
        self.assertIn("function renderBuilderFields()", INDEX_HTML)
        self.assertIn("function addBuilderCondition()", INDEX_HTML)
        self.assertIn("queryInput.value = existing ? `${existing}&${condition}` : condition;", INDEX_HTML)

    def test_field_catalogue_generator_uses_jekyll_safe_fallback_name(self):
        self.assertIn('(out_dir / "header.json").write_text(', FIELD_CATALOGUE_GENERATOR)
        self.assertIn('(out_dir / "index.json").write_text(', FIELD_CATALOGUE_GENERATOR)
        self.assertNotIn('"_header.json"', FIELD_CATALOGUE_GENERATOR)
        self.assertIn("DpdVisCalibratedQuadFrame", FIELD_CATALOGUE_INDEX["products"])
        self.assertNotIn("DpdCTICalibrationResults", FIELD_CATALOGUE_INDEX["products"])

    def test_query_builder_supports_operators_and_like_wildcards(self):
        self.assertIn('const OPERATOR_SUFFIXES = { "=": "", "!=": "!", ">=": ".ge", ">": ".gt", "<=": ".le", "<": ".lt" };', INDEX_HTML)
        for option in (
            '<option value="=">=</option>',
            '<option value="!=">!=</option>',
            '<option value="&gt;">&gt;</option>',
            '<option value="&gt;=">&gt;=</option>',
            '<option value="&lt;">&lt;</option>',
            '<option value="&lt;=">&lt;=</option>',
            '<option value="like">like (* wildcard)</option>',
        ):
            self.assertIn(option, INDEX_HTML)
        self.assertIn('if (operator === "like")', INDEX_HTML)
        self.assertIn('return `${field}=like*${value.replace(/%/g, "*").replace(/^\*+/, "")}`;', INDEX_HTML)
        self.assertIn("function parseUserQueryConditions(rawQuery)", INDEX_HTML)
        self.assertIn("function appendOptionalUserQuery(searchParams, rawQuery)", INDEX_HTML)
        self.assertIn('searchParams.append(`${field}${OPERATOR_SUFFIXES[operator]}`, value);', INDEX_HTML)

    def test_empty_query_adds_required_match_all_filter(self):
        self.assertIn('const MATCH_ALL_PRODUCT_ID_FILTER_KEY = `${PRODUCT_ID_FIELD}!`;', INDEX_HTML)
        self.assertIn('const MATCH_ALL_PRODUCT_ID_FILTER_VALUE = \'""\';', INDEX_HTML)
        self.assertIn('searchParams.append(MATCH_ALL_PRODUCT_ID_FILTER_KEY, MATCH_ALL_PRODUCT_ID_FILTER_VALUE);', INDEX_HTML)

    def test_rest_query_requests_file_listing_without_dbview(self):
        self.assertIn("function buildEasRequestUrl(dataProduct, rawQuery, project, options = {})", INDEX_HTML)
        self.assertIn('targetUrl.searchParams.set("class_name", dataProduct);', INDEX_HTML)
        self.assertIn('targetUrl.searchParams.set("make_asy", "True");', INDEX_HTML)
        self.assertIn("function buildDownloadableFileLookupUrl(dataProduct, rawQuery, project, field, linksOnly)", INDEX_HTML)
        self.assertIn('fields: linksOnly ? field : `${PRODUCT_ID_FIELD}:${field}`', INDEX_HTML)
        self.assertIn("function buildMetadataRequestUrl(dataProduct, rawQuery, project)", INDEX_HTML)
        query_flow = INDEX_HTML.split("async function queryFiles(", 1)[1].split("function setInterruptedQuery(", 1)[0]
        self.assertNotIn("DbView", query_flow)
        self.assertNotIn("mainpref_numrows", query_flow)
        self.assertIn('dbViewExportBtn.addEventListener("click", openDbViewExport)', INDEX_HTML)

    def test_small_queries_use_scoped_xml_without_the_nested_filename_projection(self):
        query_flow = INDEX_HTML.split("async function queryFiles(", 1)[1].split("function clearQueryResults()", 1)[0]
        self.assertIn("maximumFiles && maximumFiles <= ID_LOOKUP_LIMIT", INDEX_HTML)
        self.assertIn('if (strategy === "preview")', query_flow)
        self.assertIn("buildEasRequestUrl(dataProduct, query, project, { fields: PRODUCT_ID_FIELD })", query_flow)
        self.assertIn("buildMetadataRequestUrl(dataProduct, productIdQuery(selected), project)", query_flow)
        self.assertIn("buildDownloadableFileLookupUrl(dataProduct, query, project, progress.field, linksOnly)", query_flow)
        self.assertIn("parseProductDocuments(xml, false)", query_flow)
        self.assertNotIn("fetchObjectXmlChunk", INDEX_HTML)

    def test_rest_job_polling_has_backoff_and_thirty_minute_timeout(self):
        self.assertIn("const POLL_INTERVAL_MS = 2000;", INDEX_HTML)
        self.assertIn("const MAX_POLL_INTERVAL_MS = 15000;", INDEX_HTML)
        self.assertIn("const JOB_TIMEOUT_MS = 30 * 60 * 1000;", INDEX_HTML)
        self.assertIn("async function runAsyncEasRequest", INDEX_HTML)
        self.assertIn("job.pollIntervalMs ??= POLL_INTERVAL_MS;", INDEX_HTML)
        self.assertIn("Math.min(job.pollIntervalMs * 1.5, MAX_POLL_INTERVAL_MS)", INDEX_HTML)
        self.assertIn("setTimeout(stop, JOB_TIMEOUT_MS)", INDEX_HTML)
        self.assertIn("clearTimeout(timer)", INDEX_HTML)
        self.assertIn('if (status === "FINISHED")', INDEX_HTML)

    def test_transient_proxy_errors_retry_same_get_without_metadata_fallback(self):
        self.assertIn("const MAX_TRANSIENT_READ_RETRIES = 3;", INDEX_HTML)
        self.assertIn("async function fetchTextWithTransientRetry(url, authHeaderValue, signal, label,", INDEX_HTML)
        self.assertIn("error instanceof EasJobError || error.status === 400", INDEX_HTML)
        self.assertIn("return fetchTextWithTransientRetry(", INDEX_HTML)
        self.assertIn("text = await poll();", INDEX_HTML)

    def test_browser_zip_does_not_require_unsafe_eval_or_external_stylesheet(self):
        self.assertIn('src="./vendor/fflate-0.8.2.min.js"', INDEX_HTML)
        self.assertIn("new fflate.ZipPassThrough(fileName)", INDEX_HTML)
        self.assertNotIn("JSZip", INDEX_HTML)
        self.assertNotIn("fonts.googleapis.com", INDEX_HTML)
        self.assertNotIn('rel="stylesheet"', INDEX_HTML)

    def test_query_panel_reports_products_files_project_and_job_count(self):
        for element_id in ("queryReturnedRows", "queryDownloadableFiles", "queryProject", "queryJobCount"):
            self.assertIn(f'id="{element_id}"', INDEX_HTML)
        self.assertIn("function renderDownloadResults(session, queryComplete = true)", INDEX_HTML)
        self.assertIn('queryReturnedRows.textContent = session.productCount === null ? "—" : String(session.productCount);', INDEX_HTML)
        self.assertIn("queryDownloadableFiles.textContent = String(resultCount);", INDEX_HTML)
        self.assertIn("queryProject.textContent = session.project;", INDEX_HTML)
        self.assertIn("queryJobCount.textContent = String(session.jobCount);", INDEX_HTML)

    def test_maximum_files_is_optional_and_caps_products_before_file_lookup(self):
        self.assertIn('<label for="maximumFiles">Maximum Number of Files (optional)</label>', INDEX_HTML)
        maximum_input = re.search(r'<input\s+id="maximumFiles"[\s\S]*?/>', INDEX_HTML)
        self.assertIsNotNone(maximum_input)
        self.assertIn('placeholder="No limit"', maximum_input.group(0))
        self.assertNotIn('value="1000"', maximum_input.group(0))
        self.assertIn("function parseMaximumFiles(value)", INDEX_HTML)
        self.assertIn('return text ? parsePositiveInteger(text, "Maximum number of files") : 0;', INDEX_HTML)
        self.assertIn("parseProductIds(idText, maximumFiles)", INDEX_HTML)
        self.assertIn("if (selected.length < maximumFiles)", INDEX_HTML)
        self.assertIn("files: maximumFiles ? files.slice(0, maximumFiles) : files", INDEX_HTML)

    def test_result_rows_are_selected_by_default_and_paged(self):
        self.assertIn("checkbox.checked = !session.deselected.has(index);", INDEX_HTML)
        self.assertIn("function getSelectedFiles()", INDEX_HTML)
        self.assertIn("function updateSelectedDownloadCommand(selectedFiles = getSelectedFiles())", INDEX_HTML)
        self.assertIn("const RESULT_PAGE_SIZE = 500;", INDEX_HTML)
        self.assertIn("const resultFragment = document.createDocumentFragment();", INDEX_HTML)
        self.assertIn("resultFragment.appendChild(item);", INDEX_HTML)
        self.assertIn("downloadList.appendChild(resultFragment);", INDEX_HTML)
        self.assertIn('id="showMoreBtn"', INDEX_HTML)

    def test_result_panel_lists_direct_dss_links(self):
        self.assertIn('id="downloadPanel"', INDEX_HTML)
        self.assertIn('const DATA_FILE_NAME_FIELD = "Data.DataStorage.DataContainer.FileName";', INDEX_HTML)
        self.assertIn("function extractDownloadableFiles", INDEX_HTML)
        self.assertIn("function buildDssDownloadUrl", INDEX_HTML)
        self.assertIn("directLink.href = file.url;", INDEX_HTML)
        self.assertIn('directLink.textContent = "Download link";', INDEX_HTML)

    def test_browser_data_zip_has_small_file_limit(self):
        self.assertIn("const BROWSER_ZIP_FILE_LIMIT = 25;", INDEX_HTML)
        self.assertIn("async function downloadSelectedFiles()", INDEX_HTML)
        self.assertIn("selectedFiles.length > BROWSER_ZIP_FILE_LIMIT", INDEX_HTML)
        self.assertIn("Deselect files or use the generated script, which downloads everything over one connection.", INDEX_HTML)

    def test_matching_xml_download_uses_one_rest_job_and_has_product_limit(self):
        self.assertIn("const BROWSER_XML_PRODUCT_LIMIT = 2000;", INDEX_HTML)
        self.assertIn("async function downloadMatchingXmlFiles()", INDEX_HTML)
        self.assertIn("querySession.productCount > BROWSER_XML_PRODUCT_LIMIT", INDEX_HTML)
        self.assertIn('"Requesting matching XML from EAS (one REST job)..."', INDEX_HTML)
        self.assertIn("buildMetadataRequestUrl(querySession.dataProduct, querySession.query, querySession.project)", INDEX_HTML)
        self.assertIn("const products = parseProductDocuments(xmlText);", INDEX_HTML)
        self.assertNotIn("buildObjectXmlExportUrl", INDEX_HTML)
        self.assertNotIn("for (const [index, product] of matchingProducts.entries())", INDEX_HTML)

    def test_script_can_save_a_query_or_pin_the_completed_file_list(self):
        self.assertIn("function buildScriptJob(selectedFiles)", INDEX_HTML)
        self.assertIn('download: commandDownloadMode,', INDEX_HTML)
        self.assertIn("function saveQueryScript()", INDEX_HTML)
        self.assertIn("job.files = selectedFiles.map((file) => file.url);", INDEX_HTML)
        self.assertNotIn("job.files_gzip", INDEX_HTML)
        self.assertIn("const lines = script.split(\"\\n\");", INDEX_HTML)
        self.assertIn("max_files: parseMaximumFiles(maximumFilesInput.value)", INDEX_HTML)
        self.assertIn("function buildPythonDownloadScript(job)", INDEX_HTML)
        self.assertIn("const placeholder = /^EMBEDDED_JOB = None$/m;", INDEX_HTML)
        self.assertIn("const { files, checksums = {}, ...metadata } = job;", INDEX_HTML)
        self.assertIn("function buildQueryComments(job)", INDEX_HTML)
        self.assertIn("# Query: ${queryCommentValue(query)}", INDEX_HTML)
        self.assertIn("`downloads = ${JSON.stringify(downloads, null, 2)}`", INDEX_HTML)
        self.assertIn('EMBEDDED_JOB["files"] = [download["url"] for download in downloads]', INDEX_HTML)
        self.assertIn("const script = scriptSource.replace(placeholder, () => literal);", INDEX_HTML)

    def test_selected_file_command_supports_python_shell_data_xml_and_both(self):
        for element_id in (
            "commandFormatPythonBtn", "commandFormatShellBtn", "commandDownloadDataBtn",
            "commandDownloadXmlBtn", "commandDownloadBothBtn", "copyScriptBtn", "saveScriptBtn",
            "scriptFilename", "scriptFilenameExtension",
        ):
            self.assertIn(f'id="{element_id}"', INDEX_HTML)
        self.assertIn('let commandFormat = "python";', INDEX_HTML)
        self.assertIn('let commandDownloadMode = "data";', INDEX_HTML)
        self.assertIn("function updateCommandFormatControls()", INDEX_HTML)
        self.assertIn("function buildShellDownloadCommand(job, selectedFiles)", INDEX_HTML)
        self.assertIn('curl --fail-early --fail --location --retry 3 --user "$EAS_USERNAME" --config -', INDEX_HTML)
        self.assertIn("curl prompts for your password", INDEX_HTML)
        self.assertNotIn('"${EAS_PASSWORD:?Set EAS_PASSWORD first}"', INDEX_HTML)
        self.assertIn('"remote-name-all",', INDEX_HTML)
        self.assertIn('"EOF",', INDEX_HTML)
        self.assertIn('EAS_USERNAME', INDEX_HTML)
        self.assertIn('EAS_PASSWORD', INDEX_HTML)
        self.assertIn("function buildQueryComments(job)", INDEX_HTML)
        self.assertIn("function buildDownloadScriptFilename(value, format)", INDEX_HTML)
        self.assertIn("return `${baseName}.${extension}`;", INDEX_HTML)
        self.assertIn('const extension = pythonSelected ? ".py" : ".sh";', INDEX_HTML)
        self.assertIn("scriptFilenameHint.textContent = `Save Script uses ${extension}.`;", INDEX_HTML)

    def test_script_copy_save_and_preview_keep_full_generated_output_available(self):
        self.assertIn('copyScriptBtn.addEventListener("click", copySelectedDownloadScript);', INDEX_HTML)
        self.assertIn('saveScriptBtn.addEventListener("click", saveSelectedDownloadScript);', INDEX_HTML)
        self.assertIn("await writeClipboardText(copyableScript);", INDEX_HTML)
        self.assertNotIn("python3 - <<'PY'", INDEX_HTML)
        self.assertIn("async function loadScriptSource()", INDEX_HTML)
        self.assertIn("scriptSource = await response.text();", INDEX_HTML)
        self.assertIn("/^EMBEDDED_JOB = None$/m.test(scriptSource)", INDEX_HTML)
        self.assertIn("const MAX_PREVIEW_LINES = 600;", INDEX_HTML)
        self.assertIn("Use Copy Script or Save Script for the complete script.", INDEX_HTML)

    def test_stop_query_aborts_browser_work_and_keeps_rendered_partial_results(self):
        self.assertIn("let activeQueryAbortController = null;", INDEX_HTML)
        self.assertIn('stopQueryBtn.addEventListener("click"', INDEX_HTML)
        self.assertIn("activeQueryAbortController.abort();", INDEX_HTML)
        self.assertIn("if (isAbortError(error))", INDEX_HTML)
        self.assertIn('downloadSummary.textContent = "Query stopped. Partial results and generated script kept.";', INDEX_HTML)

    def test_proxy_error_identifies_stale_deployed_worker(self):
        self.assertIn("Deployed proxy Worker blocked", INDEX_HTML)
        self.assertIn("Deploy proxy-worker.js containing that host allowlist", INDEX_HTML)

    def test_privacy_notice_and_local_assets_avoid_cookie_banner_and_remote_scripts(self):
        script_sources = re.findall(r'<script[^>]+src=["\']([^"\']+)', INDEX_HTML)
        self.assertTrue(script_sources)
        self.assertTrue(all(not source.startswith(("http://", "https://")) for source in script_sources))
        self.assertIn('src="./vendor/fflate-0.8.2.min.js"', INDEX_HTML)
        for storage_api in ("document.cookie", "localStorage", "sessionStorage", "indexedDB", "sendBeacon"):
            self.assertNotIn(storage_api, INDEX_HTML)
        self.assertIn('href="./privacy.html"', INDEX_HTML)
        privacy = (ROOT / "privacy.html").read_text()
        self.assertIn("does not set or read cookies", privacy)
        self.assertIn("Cloudflare", privacy)
        self.assertIn("not a complete", privacy)

    def test_html_proxy_errors_are_reduced_to_useful_eas_exception_text(self):
        self.assertIn("function summarizeProxyErrorResponse(responseText, fallbackText)", INDEX_HTML)
        self.assertIn("/^Exception\\s*:/i.test(item)", INDEX_HTML)
        self.assertIn("summarizeProxyErrorResponse(text, response.statusText)", INDEX_HTML)


if __name__ == "__main__":
    unittest.main()
