// Offline checks for the real page. All proxy traffic is intercepted before leaving Chromium.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const { chromium } = require("playwright-core");

const root = path.resolve(__dirname, "..");
const idField = "Header.ProductId.LimitedString";
const fileField = "Data.DataStorage.DataContainer.FileName";
const sheProduct = "DpdSheMetaCalFinalCatalog";
const sheField = "Data.Measurements.DataStorage.DataContainer.FileName";
const shePlan = "SHE_EmpiricalCalibMetaCal_EUCLID_1.0.6-DATA_RELEASE-example-PLAN-000002";
const sheXml = id => `<?xml version="1.0" encoding="utf-8"?>
  <she:DpdSheMetaCalFinalCatalog xmlns:she="urn:she">
    <Header><ProductId><LimitedString>${id}</LimitedString></ProductId></Header>
    <Data><Measurements><DataStorage>
      <DataContainer checksumMethod="MD5" checksumValue="0123456789abcdef0123456789abcdef">
        <FileName>${id}.fits</FileName>
      </DataContainer>
    </DataStorage></Measurements></Data>
    <Parameters><Parameter><Files><FileName>settings.xml</FileName></Files></Parameter></Parameters>
  </she:DpdSheMetaCalFinalCatalog>`;
const ids = Array.from({ length: 12057 }, (_, index) => "prod-" + index);
const idList = [idField, ...ids].map(id => '"' + id + '"').join("\r\n");
const listing = products => [idField + "," + fileField, ...products.map(id => id + "," + id + ".fits")].join("\n");
const metadata = products => '<?xml version="1.0"?>' + products.map(id =>
  `<vis:Frame xmlns:vis="urn:vis"><Header><ProductId>${id}</ProductId></Header><Data>
    <PsfModelStorage><DataContainer><FileName>psf.fits</FileName></DataContainer></PsfModelStorage>
    <DataStorage><DataContainer checksumMethod="MD5" checksumValue="0123456789abcdef0123456789abcdef">
      <FileName>${id}.fits</FileName></DataContainer></DataStorage>
  </Data></vis:Frame>`
).join("");
let browser;

before(async () => { browser = await chromium.launch(); });
after(async () => { await browser?.close(); });

async function openPage(t, reply, maximum = "10") {
  const page = await browser.newPage({ viewport: { width: 1600, height: 1100 }, reducedMotion: "reduce" });
  const errors = [];
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  page.setDefaultTimeout(5000);
  page.on("pageerror", e => errors.push(e.message));
  const requests = [];
  const assets = [];
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.host === "localhost") {
      const file = decodeURIComponent(url.pathname.slice(1)) || "index.html";
      assets.push(file);
      return route.fulfill({ path: path.join(root, file) });
    }
    if (url.host !== "eas-downloader-proxy.cylammarco.workers.dev") {
      // No third-party scripts are needed for query or script generation.
      return route.fulfill({ body: "", contentType: "application/javascript" });
    }
    const headers = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type" };
    if (request.method() === "OPTIONS") return route.fulfill({ headers, status: 204 });
    const target = new URL(request.postDataJSON().url);
    requests.push(target);
    const response = await reply(target, requests.length);
    return route.fulfill({ headers, ...response });
  });
  await page.goto("http://localhost/");
  await page.fill("#username", "fixture");
  await page.fill("#password", "dummy-browser-password");
  await page.selectOption("#dataProductType", "VIS");
  await page.selectOption("#dataProduct", "DpdVisCalibratedQuadFrame");
  await page.fill("#query", "Header.DataSetRelease = DR1_R1");
  await page.fill("#maximumFiles", maximum);
  // Speed up poll and retry delays while preserving the independent job deadline.
  await page.evaluate(() => {
    const timer = window.setTimeout;
    window.setTimeout = (fn, ms, ...args) => timer(fn, ms <= 15000 ? 2 : ms, ...args);
  });
  return { page, requests, assets };
}

async function submit(page) {
  await page.click("#submitBtn");
  await page.waitForFunction(() => !document.querySelector("#submitBtn").disabled);
}

async function selectShePlan(page) {
  await page.selectOption("#dataProductType", "SHE");
  await page.selectOption("#dataProduct", sheProduct);
  await page.fill("#query", "Header.PlanId=" + shePlan);
}

test("a SHE plan streams 7,000 products in one REST job and changes limits without more queries", async t => {
  const replies = [
    { json: { status: "RUNNING", url: "/REST?job_id=she" } },
    { json: { status: "FINISHED", url: "/REST?result=she" } },
    { body: ids.slice(0, 7000).map(sheXml).join(""), contentType: "application/xml" },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 500 }, "");
  page.setDefaultTimeout(15000);
  await selectShePlan(page);
  assert.match(await page.innerText("#fileLimitHint"), /One REST job reads product XML/);
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 3);
  assert.deepEqual(Object.fromEntries(requests[0].searchParams), {
    class_name: sheProduct, "Header.PlanId": shePlan, PROJECT: "EUCLID", make_asy: "True",
  });
  assert.match(await page.innerText("#statusText"), /Product XML complete .*1 EAS job.*7000 matching products/);
  assert.equal(await page.innerText("#queryJobCount"), "1");
  assert.equal(await page.innerText("#queryReturnedRows"), "7000");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "7000");
  assert.equal(await page.locator(".download-item").count(), 500);
  assert.equal(await page.evaluate(() => querySession.xmlText), null);
  assert.equal(await page.evaluate(() => querySession.files.every((file, i) =>
    file.fileName === `prod-${i}.fits` && file.md5 === "0123456789abcdef0123456789abcdef")), true);
  assert.equal(await page.evaluate(() => copyableScript.includes("settings.xml")), false);
  await page.uncheck("#download-product-1");
  await page.fill("#maximumFiles", "10");
  await page.press("#maximumFiles", "Enter");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "10");
  assert.equal(await page.innerText("#downloadSelectedBtn"), "Download Selected (9)");
  await page.fill("#maximumFiles", "");
  assert.equal(await page.innerText("#downloadSelectedBtn"), "Download Selected (6999)");
  assert.match(await page.innerText("#statusText"), /No new EAS request/);
  assert.equal(requests.length, 3);
});

test("explicit SHE modes use the measurement field and generated query scripts preserve the choice", async t => {
  const { page, requests } = await openPage(t, target => target.searchParams.get("fields") === sheField
    ? { body: `"${sheField}"\r\n"one.fits"\r\n"two.fits"\r\n"one.fits"` }
    : { body: `${idField},${sheField}\na,one.fits\nb,two.fits` }, "1");
  await selectShePlan(page);
  await page.selectOption("#lookupMode", "links");
  const [download] = await Promise.all([page.waitForEvent("download"), page.click("#saveQueryBtn")]);
  const source = fs.readFileSync(await download.path(), "utf8");
  assert.match(source, /"lookup": "links"/);
  assert.doesNotMatch(source, /dummy-browser-password/);
  assert.equal(requests.length, 0);
  await submit(page);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].searchParams.get("fields"), sheField);
  assert.equal(await page.innerText("#queryReturnedRows"), "—");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "1");
  assert.ok(await page.isDisabled("#downloadSelectedXmlBtn"));
  await page.fill("#maximumFiles", "");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "2");
  await page.selectOption("#lookupMode", "table");
  await submit(page);
  assert.equal(requests.length, 2);
  assert.equal(requests[1].searchParams.get("fields"), idField + ":" + sheField);
  assert.equal(await page.innerText("#queryReturnedRows"), "2");
});

test("exact product IDs skip the initial search and reuse complete XML for ZIP", async t => {
  const { page, requests } = await openPage(t, () => ({ body: sheXml("one") }), "1");
  await selectShePlan(page);
  await page.fill("#query", idField + "=one");
  await submit(page);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].searchParams.has("fields"), false);
  assert.equal(requests[0].searchParams.get(idField), "one");
  assert.equal(await page.evaluate(() => querySession.xmlText), sheXml("one"));
  await page.evaluate(() => {
    window.createZipBuilder = () => ({
      addText(name, text) { window.savedXml = { name, text }; },
      finish() { return new Blob(); },
    });
    window.downloadBlob = () => {};
  });
  await page.click("#downloadSelectedXmlBtn");
  const saved = await page.evaluate(() => window.savedXml);
  assert.equal(saved.name, "one.xml");
  assert.match(saved.text, /<FileName>one\.fits/);
  assert.equal(requests.length, 1);
});

test("native DbView export opens only on click, limits rows and sends filters without credentials", async t => {
  const { page, requests } = await openPage(t, () => ({ status: 500 }), "");
  await selectShePlan(page);
  await page.evaluate(() => { window.open = (...args) => { window.dbExport = args; }; });
  await page.click("#fileTools summary");
  await page.click("#dbViewExportBtn");
  const [url, target, features] = await page.evaluate(() => window.dbExport);
  const link = new URL(url);
  assert.equal(link.origin + link.pathname, "https://eas-dps-cus-ops.esac.esa.int/DbView");
  assert.equal(target, "_blank");
  assert.equal(features, "noopener,noreferrer");
  assert.deepEqual(Object.fromEntries(link.searchParams), {
    [sheProduct + ".Header.PlanId"]: shePlan, [sheProduct + ".Header.PlanId.op"]: "=",
    project: "EUCLID", mainpref_numrows: "10000", mainpref_fcontext_project_only: "yes",
    class_str: sheProduct, mode: "table_res", Exportselect: "FITS",
  });
  assert.doesNotMatch(url, /dummy-browser-password|fixture/);
  await page.fill("#maximumFiles", "10");
  await page.click("#dbViewExportBtn");
  assert.equal(new URL(await page.evaluate(() => window.dbExport[0])).searchParams.get("mainpref_numrows"), "10");
  assert.equal(requests.length, 0);
});

test("saved Shell and plain DbView lists merge offline and do not execute or allow foreign links", async t => {
  const { page, requests } = await openPage(t, () => ({ status: 500 }), "");
  const url = "https://euclidsoc.esac.esa.int/";
  await page.fill("#username", "");
  await page.fill("#password", "");
  await page.click("#fileTools summary");
  const list = (name, data) => ({ name, mimeType: "text/plain", buffer: Buffer.from(data) });
  await page.setInputFiles("#fileListInput", [
    list("export.txt", `${url}a.fits\r\n${url}b.fits\r\n`),
    list("eas_download.sh", `false\nremote-name-all\nurl = "${url}a.fits"\nurl = "${url}c.fits"\nEOF\nexit 1`),
  ]);
  await page.waitForFunction(() => document.querySelector("#queryDownloadableFiles").textContent === "3");
  assert.equal(await page.innerText("#queryJobCount"), "0");
  assert.equal(await page.innerText("#queryReturnedRows"), "—");
  assert.equal(await page.isDisabled("#commandDownloadXmlBtn"), true);
  assert.equal(await page.isDisabled("#commandDownloadBothBtn"), true);
  const expected = ["a", "b", "c"].map(name => url + name + ".fits");
  assert.deepEqual(await page.evaluate(() => querySession.files.map(f => f.url)), expected);
  const script = await page.evaluate(() => copyableScript);
  const check = spawnSync("python3", ["-", "--list_only"], { input: script, encoding: "utf8",
    env: { PATH: process.env.PATH }, timeout: 3000 });
  assert.equal(check.status, 0, check.stderr);
  assert.deepEqual(check.stdout.trim().split("\n"), expected);
  await page.fill("#username", "new-user");
  await page.fill("#password", "new-password");
  await page.press("#password", "Enter");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "3");
  for (const bad of ["https://example.org/a", url + "private?query", "remote-name-all\nurl = \"a\""]) {
    await page.setInputFiles("#fileListInput", list("bad.txt", bad));
    await page.waitForFunction(() => document.querySelector("#errorText").textContent.length > 0);
    assert.equal(await page.innerText("#queryDownloadableFiles"), "3");
  }
  assert.equal(requests.length, 0);
});

test("a preview link preselects the limit and filters without accepting credentials or running a job", async t => {
  const { page, requests } = await openPage(t, () => ({ status: 500 }));
  await page.goto("http://localhost/index.html#project=EUCLID&dataProductType=VIS&dataProduct=DpdVisCalibratedQuadFrame&query=Header.DataSetRelease%3DDR1_R1&maximumFiles=10" +
    "&username=ignored&password=ignored&submit=1");
  assert.equal(await page.inputValue("#project"), "EUCLID");
  assert.equal(await page.inputValue("#dataProductType"), "VIS");
  assert.equal(await page.inputValue("#dataProduct"), "DpdVisCalibratedQuadFrame");
  assert.equal(await page.inputValue("#query"), "Header.DataSetRelease=DR1_R1");
  assert.equal(await page.inputValue("#maximumFiles"), "10");
  assert.equal(await page.inputValue("#username"), "");
  assert.equal(await page.inputValue("#password"), "");
  assert.match(await page.innerText("#fileLimitHint"), /Preview up to 10 files/);
  await page.reload();
  assert.equal(await page.inputValue("#maximumFiles"), "10");
  await page.fill("#maximumFiles", "");
  assert.match(await page.innerText("#fileLimitHint"), /No file limit/);
  await page.fill("#maximumFiles", "26");
  assert.match(await page.innerText("#fileLimitHint"), /full file listing/);
  assert.equal(requests.length, 0);
});

test("saving a query script works without signing in or submitting any request", async t => {
  const { page, requests } = await openPage(t, () => ({ status: 500 }));
  await page.fill("#username", "");
  await page.fill("#password", "");
  const [download] = await Promise.all([page.waitForEvent("download"), page.click("#saveQueryBtn")]);
  assert.equal(download.suggestedFilename(), "eas_query.py");
  const source = fs.readFileSync(await download.path(), "utf8");
  assert.ok(source.includes('"max_files": 10'));
  assert.ok(source.includes('"download": "data"'));
  assert.ok(source.includes('"query": "Header.DataSetRelease = DR1_R1"'));
  assert.ok(source.includes('"data_product": "DpdVisCalibratedQuadFrame"'));
  assert.ok(!source.includes("dummy-browser-password"));
  assert.equal(requests.length, 0);
});

test("ten-file preview uses two sequential REST jobs and pins the returned files", async t => {
  const replies = [
    { json: { status: "RUNNING", url: "/REST?job_id=1" } },
    { status: 520, body: "error code: 520" },
    { json: { status: "FINISHED", url: "/REST?result=1" } },
    { body: idList },
    { json: { status: "FINISHED", url: "/REST?result=2" } },
    { body: metadata(ids.slice(0, 10)) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 });
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 6);
  assert.equal(requests[0].searchParams.get("fields"), idField);
  assert.equal(requests[0].searchParams.get("Header.DataSetRelease"), "DR1_R1");
  assert.equal(requests[1].href, requests[2].href);
  const lookup = requests[4].searchParams;
  assert.equal(lookup.get("PROJECT"), "EUCLID");
  assert.equal(lookup.get("class_name"), "DpdVisCalibratedQuadFrame");
  assert.equal(lookup.get(idField), "includes(" + ids.slice(0, 10).join(",") + ")");
  assert.equal(lookup.has("fields"), false);
  assert.equal(lookup.get("make_asy"), "True");
  assert.ok(requests[4].href.includes("=includes("));
  assert.equal(await page.innerText("#queryReturnedRows"), String(ids.length));
  assert.match(await page.innerText("#statusText"), /XML preview complete/);
  assert.equal(await page.innerText("#queryJobCount"), "2");
  assert.equal(await page.locator(".download-item").count(), 10);
  const script = await page.evaluate(() => copyableScript);
  assert.ok(script.includes("downloads = ["));
  assert.ok(script.includes("/prod-9.fits"));
  assert.ok(script.includes('"md5": "0123456789abcdef0123456789abcdef"'));
  assert.ok(script.includes("0123456789abcdef0123456789abcdef"));
  assert.ok(!script.includes("psf.fits"));
  assert.ok(!script.includes("dummy-browser-password"));
  assert.ok(!script.includes('"fixture"'));
  // Execute the generated standalone script offline. A pinned preview must not contact EAS again.
  const check = spawnSync("python3", ["-c", [
    "import sys",
    "def offline(event, args):",
    "    if event.startswith('socket.'): raise RuntimeError('unexpected network access')",
    "sys.addaudithook(offline)",
    "exec(compile(sys.stdin.read(), 'preview.py', 'exec'))",
  ].join("\n"), "--list_only"], {
    input: script, encoding: "utf8", timeout: 5000,
    env: { PATH: process.env.PATH, EAS_USERNAME: "test", EAS_PASSWORD: "dummy" }
  });
  assert.equal(check.status, 0, check.stderr);
  assert.deepEqual(check.stdout.trim().split("\n"), ids.slice(0, 10).map(id => `https://euclidsoc.esac.esa.int/${id}.fits`));
  assert.equal(await page.evaluate(() => "auth" in querySession), false);
  await page.fill("#maximumFiles", "2");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "2");
  await page.fill("#maximumFiles", "10");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "10");
  await page.fill("#maximumFiles", "");
  assert.match(await page.innerText("#statusText"), /earlier preview/);
  assert.equal(requests.length, 6);
});

test("a file shared by two products is downloaded once without losing the product count", async t => {
  const { page } = await openPage(t, () => ({ body: `${idField},${fileField}\na,same.fits\nb,same.fits\nc,` }), "");
  await submit(page);
  assert.equal(await page.innerText("#queryReturnedRows"), "3");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "1");
});

test("unlimited query accepts CSV directly from a poll, with no row cap", async t => {
  const { page, requests } = await openPage(t, (_, n) => n === 1
    ? { json: { status: "RUNNING", url: "/REST?job_id=1" } }
    : { body: listing(ids) }, "");
  await submit(page);
  assert.equal(requests.length, 2);
  assert.equal(await page.innerText("#queryDownloadableFiles"), String(ids.length));
  assert.match(await page.innerText("#statusText"), /Full file listing complete/);
  // If the optional ZIP library did not load, the script still pins all DSS URLs.
  assert.ok(await page.evaluate(() => copyableScript.includes("/prod-12056.fits")));
  assert.equal(await page.locator(".download-item").count(), 500);
  await page.click("#showMoreBtn");
  assert.equal(await page.locator(".download-item").count(), 1000);
  assert.equal(requests.length, 2);
});

test("a Python full listing keeps every URL readable without another search", async t => {
  const { page, requests } = await openPage(t, () => ({ body: listing(ids) }), "");
  const expected = ids.map(id => "https://euclidsoc.esac.esa.int/" + id + ".fits").join("\n");
  await submit(page);
  const script = await page.evaluate(() => copyableScript);
  const downloads = JSON.parse(script.match(/downloads = (\[[\s\S]*?\n\])/)[1]);
  assert.equal(downloads.map(file => file.url).join("\n"), expected);
  assert.equal(downloads.every(file => file.md5 === ""), true);
  assert.match(await page.innerText("#commandOutput"), /Use Copy Script or Save Script for the complete script/);
  assert.equal(requests.length, 1);
});

test("offline Shell and Python exports each retain all 127,712 URLs without another search", async t => {
  const products = Array.from({ length: 127712 }, (_, i) => "vis-" + i);
  const { page, requests } = await openPage(t, () => ({ body: listing(products) }), "");
  page.setDefaultTimeout(15000);
  await submit(page);
  await page.context().setOffline(true);
  await page.fill("#scriptFilename", "vis_dr1");
  await page.click("#commandFormatShellBtn");
  assert.equal(await page.innerText("#scriptFilenameExtension"), ".sh");
  const [download] = await Promise.all([page.waitForEvent("download"), page.click("#saveScriptBtn")]);
  assert.equal(download.suggestedFilename(), "vis_dr1.sh");
  const saved = await download.path();
  const script = fs.readFileSync(saved, "utf8");
  assert.ok(script.startsWith("# Project: EUCLID\n# Data product: DpdVisCalibratedQuadFrame\n# Query: Header.DataSetRelease = DR1_R1\n"));
  assert.doesNotMatch(script, /dummy-browser-password|fixture|\/REST\?/);
  assert.match(script, /--fail-early/);
  assert.equal(requests.length, 1);
  const check = spawnSync("python3",
    [path.join(root, "download_eas_script.py"), "--from_shell", saved, "--list_only"],
    { encoding: "utf8", env: { PATH: process.env.PATH }, timeout: 10000, maxBuffer: 16 * 1024 * 1024 });
  assert.equal(check.status, 0, check.stderr);
  const urls = check.stdout.trimEnd().split("\n");
  assert.equal(urls.length, products.length);
  assert.ok(urls.every((url, i) => url === "https://euclidsoc.esac.esa.int/" + products[i] + ".fits"));
  await page.click("#commandFormatPythonBtn");
  assert.equal(await page.innerText("#scriptFilenameExtension"), ".py");
  await page.fill("#scriptFilename", "vis_dr1.sh");
  const [pythonDownload] = await Promise.all([page.waitForEvent("download"), page.click("#saveScriptBtn")]);
  assert.equal(pythonDownload.suggestedFilename(), "vis_dr1.py");
  const pythonPath = await pythonDownload.path();
  const pythonScript = fs.readFileSync(pythonPath, "utf8");
  assert.ok(pythonScript.startsWith("#!/usr/bin/env python3\n# Project: EUCLID\n# Data product: DpdVisCalibratedQuadFrame\n# Query: Header.DataSetRelease = DR1_R1\n"));
  assert.match(pythonScript, /downloads = \[\s+\{\s+"url": "https:\/\/euclidsoc\.esac\.esa\.int\/vis-0\.fits"/);
  assert.match(pythonScript, /"url": "https:\/\/euclidsoc\.esac\.esa\.int\/vis-127711\.fits"/);
  assert.doesNotMatch(pythonScript, /dummy-browser-password|\/REST\?/);
  const downloads = JSON.parse(pythonScript.match(/downloads = (\[[\s\S]*?\n\])/)[1]);
  assert.equal(downloads.length, products.length);
  assert.equal("files_gzip" in downloads, false);
  const pythonCheck = spawnSync("python3", [pythonPath, "--list_only"], {
    encoding: "utf8", env: { PATH: process.env.PATH }, timeout: 25000, maxBuffer: 32 * 1024 * 1024,
  });
  assert.equal(pythonCheck.status, 0, pythonCheck.stderr);
  const pythonUrls = pythonCheck.stdout.trimEnd().split("\n");
  assert.equal(pythonUrls.length, products.length);
  assert.ok(pythonUrls.every((url, i) => url === "https://euclidsoc.esac.esa.int/" + products[i] + ".fits"));
  await page.fill("#scriptFilename", "../bad-name");
  await page.click("#saveScriptBtn");
  assert.match(await page.innerText("#errorText"), /filename without a folder path/);
  assert.equal(requests.length, 1);
});

test("the largest preview fits one metadata request, larger limits keep one bulk request", async t => {
  const longIds = Array.from({ length: 25 }, (_, n) => String(n).padStart(296, "x"));
  const replies = [
    { body: [idField, ...longIds].join("\n") },
    { body: metadata(longIds) },
    { body: listing(ids) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 }, "25");
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 2);
  assert.ok(requests[1].href.length < 8000);
  assert.equal(await page.locator(".download-item").count(), 25);
  await page.fill("#maximumFiles", "26");
  await submit(page);
  assert.equal(requests.length, 3);
  assert.equal(requests[2].searchParams.get("fields"), idField + ":" + fileField);
  assert.equal(await page.innerText("#queryJobCount"), "1");
  assert.equal(await page.innerText("#queryReturnedRows"), String(ids.length));
  assert.equal(await page.locator(".download-item").count(), 26);
});

test("an empty ID result or duplicate IDs never cause a full-release file request", async t => {
  const replies = [
    { body: idField + "\n" },
    { body: idField + '\r\n"p1"\r\n"p1"\r\n' },
    { body: metadata(["p1"]) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 });
  await submit(page);
  assert.equal(requests.length, 1);
  assert.equal(await page.innerText("#queryReturnedRows"), "0");
  await submit(page);
  assert.equal(requests.length, 3);
  assert.equal(requests[2].searchParams.get(idField), "p1");
  assert.equal(await page.innerText("#queryDownloadableFiles"), "1");
});

test("unsupported bulk file field falls back to XML with the same release filter", async t => {
  const replies = [
    { status: 400, body: "Unsupported field " + fileField },
    { body: ["p1", "p2"].map(id =>
      `<?xml version="1.0"?><Product><ProductId>${id}</ProductId><FileName>${id}.fits</FileName></Product>`
    ).join("") },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 }, "");
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 2);
  assert.equal(requests[1].searchParams.get("Header.DataSetRelease"), "DR1_R1");
  assert.equal(requests[1].searchParams.has("fields"), false);
  assert.equal(await page.innerText("#queryDownloadableFiles"), "2");
  assert.equal(await page.innerText("#queryReturnedRows"), "2");
});

test("unrelated XML cannot turn an ID preview into downloads from another product", async t => {
  const { page, requests } = await openPage(t, (_, n) => n === 1
    ? { body: idField + "\np1\np2" } : { body: metadata(["p3"]) });
  await submit(page);
  assert.equal(requests.length, 2);
  assert.match(await page.innerText("#errorText"), /did not match/);
  assert.equal(await page.locator(".download-item").count(), 0);
});

test("builder uses available product fields, common header fallback, and DR1 card links", async t => {
  const { page, assets, requests } = await openPage(t, () => ({ status: 500 }));
  await page.click("#queryBuilder summary");
  await page.waitForFunction(() => /fields for DpdVisCalibratedQuadFrame/.test(document.querySelector("#builderStatus").innerText));
  await page.fill("#query", "");
  await page.fill("#builderFilter", "DataSetRelease");
  await page.selectOption("#builderField", "Header.DataSetRelease");
  await page.fill("#builderValue", "DR1_R1");
  await page.click("#builderAddBtn");
  assert.equal(await page.inputValue("#query"), "Header.DataSetRelease=DR1_R1");
  await page.selectOption("#dataProduct", "DpdCTICalibrationResults");
  await page.waitForFunction(() => /common Header fields/.test(document.querySelector("#builderStatus").innerText));
  assert.equal(assets.filter(file => file === "fields/header.json").length, 1);
  assert.ok(!assets.includes("fields/_header.json"));
  assert.ok(!assets.includes("fields/DpdCTICalibrationResults.json"));
  assert.equal(await page.getAttribute("#dataProductDocLink", "href"),
    "http://st-dm.pages.euclid-sgs.uk/data-product-doc/dmdr1/");
  await page.selectOption("#dataProductType", "SHE");
  await page.selectOption("#dataProduct", "DpdSheMetaCalFinalCatalog");
  assert.equal(await page.getAttribute("#dataProductDocLink", "href"),
    "http://st-dm.pages.euclid-sgs.uk/data-product-doc/dmdr1/shedpd/dpcards/she_metacalfinalcatalog.html");
  assert.equal(requests.length, 0);
});

test("aborted, unknown and malformed job statuses stop without starting another query", async t => {
  const { page, requests } = await openPage(t, (_, n) => ({
    json: { status: ["ABORTED", "UNKNOWN", undefined][n - 1], url: "/REST?job_id=2" }
  }));
  for (const [index, expected] of ["ABORTED", "UNKNOWN", "(missing)"].entries()) {
    await submit(page);
    assert.equal(requests.length, index + 1);
    assert.ok((await page.innerText("#errorText")).includes(expected));
  }
});

test("relative job results stay on the EAS node that processed the query", async t => {
  const node = "eas-dps-rest-ops-node02.esac.esa.int";
  const replies = [
    { json: { status: "RUNNING", url: `https://${node}/REST?job_id=1` } },
    { json: { status: "RUNNING", url: "?job_id=2" } },
    { json: { status: "FINISHED", url: "/REST?result=2" } },
    { body: listing(["p1"]) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 }, "");
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 4);
  assert.ok(requests.slice(1).every(url => url.host === node && url.pathname === "/REST"));
  assert.equal(requests[2].search, "?job_id=2");
});

test("a missing job during registration uses the same poll URL, even if no new URL is sent", async t => {
  const replies = [
    { json: { status: "RUNNING", url: "/REST?job_id=1" } },
    { json: { status: "ERROR", message: "No such job_id" } },
    { json: { status: "RUNNING" } },
    { body: listing(["p1"]) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 }, "");
  await submit(page);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 4);
  assert.ok(requests.slice(1).every(url => url.search === "?job_id=1"));
});

test("a lost submission, login failure or unexpected login page cannot generate another job", async t => {
  const replies = [
    { status: 520, body: "error code: 520" },
    { status: 403, body: "Secure server - provide authorization" },
    { body: "<!DOCTYPE html><html><body>Login</body></html>" },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 }, "");
  for (const [index, expected] of [/520/, /403/, /login/].entries()) {
    await submit(page);
    assert.equal(requests.length, index + 1);
    assert.match(await page.innerText("#errorText"), expected);
    assert.ok(await page.isHidden("#resumeQueryBtn"));
  }
});

test("stop cancels pending work without starting a second job", async t => {
  const { page, requests } = await openPage(t, () => ({ json: { status: "RUNNING", url: "/REST?job_id=1" } }));
  await page.evaluate(() => {
    const timer = window.setTimeout;
    window.setTimeout = (fn, ms, ...args) => timer(fn, ms === 2000 ? 60000 : ms, ...args);
  });
  await page.click("#submitBtn");
  await page.waitForFunction(() => document.querySelector("#statusText").textContent.includes("RUNNING"));
  assert.ok(await page.isDisabled("#builderAddBtn"));
  assert.ok(await page.isDisabled("#builderField"));
  await page.click("#stopQueryBtn");
  await page.waitForFunction(() => !document.querySelector("#submitBtn").disabled);
  assert.match(await page.innerText("#statusText"), /Stopped polling/);
  assert.ok(await page.isEnabled("#builderField"));
  assert.equal(requests.length, 1);
  assert.ok(await page.isVisible("#resumeQueryBtn"));
  await page.fill("#maximumFiles", "5");
  assert.ok(await page.isHidden("#resumeQueryBtn"));
  assert.equal(await page.evaluate(() => interruptedQuery), null);
});

test("after 88 polls, Stop preserves the last reply and Enter resumes the same bulk job", async t => {
  const { page, requests } = await openPage(t, async (_, n) => {
    if (n === 89) {
      // One submission and 88 polls. Hold the next delay so we can pause at the reported time.
      await page.evaluate(() => {
        window.elapsedSeconds = 1443;
        const timer = window.setTimeout;
        window.setTimeout = (fn, ms, ...args) => timer(fn, ms <= 15000 ? 60000 : ms, ...args);
      });
    }
    return n <= 90
      ? { json: { status: "RUNNING", url: "/REST?job_id=bulk" } }
      : { body: listing(["p1"]) };
  }, "");
  await page.evaluate(() => {
    const start = Date.now();
    window.elapsedSeconds = 0;
    Date.now = () => start + window.elapsedSeconds * 1000;
  });
  await page.press("#password", "Enter");
  await page.waitForFunction(() => document.querySelector("#statusText").textContent.includes("88 polls"),
    null, { timeout: 15000 });
  await page.click("#stopQueryBtn");
  await page.waitForSelector("#resumeQueryBtn");
  const paused = await page.innerText("#statusText");
  assert.match(paused, /Full file listing \(no file limit\): RUNNING · 1443s elapsed · 88 polls/);
  assert.doesNotMatch(paused, /next check|job_id|dummy-browser-password|fixture/);
  assert.equal(requests.length, 89);
  assert.deepEqual(await page.evaluate(() => [localStorage.length, sessionStorage.length]), [0, 0]);
  const [download] = await Promise.all([page.waitForEvent("download"), page.click("#saveQueryBtn")]);
  const script = fs.readFileSync(await download.path(), "utf8");
  assert.doesNotMatch(script, /job_id=bulk|dummy-browser-password/);
  assert.match(await page.innerText("#statusText"), /separate search.*1443s elapsed · 88 polls/);

  await page.evaluate(() => { window.elapsedSeconds = 3600; });
  await page.press("#password", "Enter");
  await page.waitForFunction(() => document.querySelector("#statusText").textContent.includes("89 polls"));
  assert.match(await page.innerText("#statusText"), /3600s elapsed · 89 polls · next check in 15s/);
  await page.click("#stopQueryBtn");
  await page.click("#resumeQueryBtn");
  await page.waitForSelector("#downloadPanel");
  assert.equal(requests.length, 91);
  assert.ok(requests.slice(1).every(url => url.search === "?job_id=bulk"));
  assert.match(await page.innerText("#statusText"), /3600s \(including pauses\) using 1 EAS job/);
  assert.equal(await page.innerText("#queryDownloadableFiles"), "1");
});

test("a failed poll while offline pauses immediately and can resume without another submission", async t => {
  const { page, requests } = await openPage(t, (_, n) => n === 1
    ? { json: { status: "RUNNING", url: "/REST?job_id=offline" } }
    : { body: listing(["p1"]) }, "");
  await page.evaluate(() => {
    const original = window.fetch;
    window.offlineAttempts = 0;
    window.fetch = async (url, opts) => {
      if (opts?.body && JSON.parse(opts.body).url.includes("job_id=")) {
        Object.defineProperty(navigator, "onLine", { configurable: true, value: false });
        window.offlineAttempts++;
        throw new TypeError("Failed to fetch");
      }
      return original(url, opts);
    };
    window.reconnect = () => {
      delete navigator.onLine;
      window.fetch = original;
    };
  });
  await submit(page);
  assert.equal(await page.evaluate(() => window.offlineAttempts), 1);
  assert.match(await page.innerText("#statusText"), /Stopped polling.*RUNNING.*Resume Query/);
  await page.evaluate(() => window.reconnect());
  await page.click("#resumeQueryBtn");
  await page.waitForSelector("#downloadPanel");
  assert.equal(requests.length, 2);
  assert.equal(requests[1].search, "?job_id=offline");
  assert.equal(await page.innerText("#queryJobCount"), "1");
});

test("the deadline aborts an in-flight poll and re-enables the form", async t => {
  const { page, requests } = await openPage(t, (_, n) => n === 1
    ? { json: { status: "RUNNING", url: "/REST?job_id=1" } }
    : { body: listing(["p1"]) });
  await page.evaluate(() => {
    // Hold the poll open independently of the app's timers and let the deadline abort it.
    const original = window.fetch;
    const timer = window.setTimeout;
    let expire;
    window.setTimeout = (fn, ms, ...args) => {
      if (ms === 30 * 60 * 1000) expire = fn;
      return timer(fn, ms, ...args);
    };
    window.fetch = (url, opts) => {
      if (!opts?.body || !JSON.parse(opts.body).url.includes("job_id=")) return original(url, opts);
      return new Promise((_, reject) => {
        opts.signal.addEventListener("abort", () => reject(opts.signal.reason));
        queueMicrotask(expire);
      });
    };
  });
  await submit(page);
  assert.equal(requests.length, 1);
  assert.match(await page.innerText("#errorText"), /stopped waiting after 30 minutes/);
  assert.ok(await page.isEnabled("#submitBtn"));
  assert.ok(await page.isVisible("#resumeQueryBtn"));
});

test("repeated 520s retry the active job a bounded number of times", async t => {
  const { page, requests } = await openPage(t, (_, n) => n === 1
    ? { json: { status: "RUNNING", url: "/REST?job_id=1" } }
    : { status: 520, body: "error code: 520" });
  await submit(page);
  assert.equal(requests.length, 5);
  assert.ok(requests.slice(1).every(url => url.search === "?job_id=1"));
  assert.match(await page.innerText("#errorText"), /520/);
  assert.ok(await page.isVisible("#resumeQueryBtn"));
});

for (const step of ["poll", "result"]) {
  test(`resume after a 520 at the XML ${step} skips both submissions and the ID lookup`, async t => {
    const state = step === "poll" ? "RUNNING" : "FINISHED";
    const { page, requests } = await openPage(t, (_, n) => {
      if (n === 1) return { body: idList };
      if (n === 2) return { json: { status: state, url: `/REST?${step}=2` } };
      if (n <= 6) return { status: 520, body: "error code: 520" };
      return { body: metadata(ids.slice(0, 10)) };
    });
    await submit(page);
    assert.equal(requests.length, 6);
    assert.match(await page.innerText("#errorText"), /520/);
    const progress = await page.evaluate(() => JSON.stringify(interruptedQuery));
    assert.ok(!progress.includes("dummy-browser-password"));
    assert.ok(!progress.includes("Basic "));
    await page.click("#resumeQueryBtn");
    await page.waitForFunction(() => !document.querySelector("#submitBtn").disabled);
    assert.equal(await page.innerText("#errorText"), "");
    assert.equal(requests.length, 7);
    assert.ok(requests.slice(2).every(url => url.search === `?${step}=2`));
    assert.equal(await page.innerText("#queryJobCount"), "2");
    assert.equal(await page.innerText("#queryReturnedRows"), String(ids.length));
    assert.equal(await page.locator(".download-item").count(), 10);
    assert.equal(await page.evaluate(() => interruptedQuery), null);
    assert.ok(await page.isHidden("#resumeQueryBtn"));
  });
}

test("resuming a paused ID search submits only the bounded XML request", async t => {
  const replies = [
    { json: { status: "PENDING", url: "/REST?job_id=1" } },
    ...Array.from({ length: 4 }, () => ({ status: 520, body: "busy" })),
    { body: idList },
    { body: metadata(ids.slice(0, 10)) },
  ];
  const { page, requests } = await openPage(t, () => replies.shift() || { status: 400 });
  await submit(page);
  await page.click("#resumeQueryBtn");
  await page.waitForFunction(() => !document.querySelector("#submitBtn").disabled);
  assert.equal(await page.innerText("#errorText"), "");
  assert.equal(requests.length, 7);
  assert.ok(requests.slice(1, 6).every(url => url.search === "?job_id=1"));
  assert.equal(requests[6].searchParams.get(idField), "includes(" + ids.slice(0, 10).join(",") + ")");
  assert.equal(await page.innerText("#queryJobCount"), "2");
});

test("drag, reset and keyboard resizing change actual content width and mobile view fits", async t => {
  const { page } = await openPage(t, () => ({ status: 500 }));
  const handle = page.locator("#widthHandle");
  await handle.scrollIntoViewIfNeeded();
  const box = await handle.boundingBox();
  const width = () => page.locator("main").evaluate(main => main.offsetWidth);
  assert.equal(await width(), 1176);
  await page.mouse.move(box.x + 8, box.y + 8);
  await page.mouse.down();
  await page.mouse.move(box.x + 68, box.y + 8, { steps: 4 });
  await page.mouse.up();
  assert.equal(await width(), 1296);
  await handle.dblclick();
  assert.equal(await width(), 1176);
  await page.locator("#widthHandle").press("ArrowRight");
  await page.waitForFunction(() => document.querySelector("main").offsetWidth > 1176);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.click("#queryBuilder summary");
  await page.waitForFunction(() => document.documentElement.scrollWidth === 390);
  await page.click("#fileTools summary");
  await page.setViewportSize({ width: 320, height: 740 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  assert.equal(await page.evaluate(() => document.querySelector(".brand-name").getBoundingClientRect().right <
    document.querySelector("#themeToggle").getBoundingClientRect().left), true);
});
