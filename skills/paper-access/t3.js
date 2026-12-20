// Run in a T3 code-mode tool. Only the DOI, public publisher URL and receipt
// need to appear in model context. A caller-supplied tab stays with its owner.
// Options: tabId, home, supplement (number from the capture), file (exact supplement
// filename), mode ("pdf" imports the article PDF; automatic outside Nature, PNAS and Science).
// Uses only ECMAScript built-ins and setTimeout: the code-mode isolate has no URL or fetch.
(async function capture(tools, root, requested, {tabId, home, supplement, file, mode} = {}) {
  const quote = s => "'" + String(s).replaceAll("'", "'\\''") + "'";
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const bare = u => String(u || "").split(/[?#]/)[0];
  const unfragment = u => String(u || "").split("#")[0];
  const decodePart = s => {
    try { return decodeURIComponent(s.replace(/\+/g, " ")); } catch { return null; }
  };
  const queryPairs = u => {
    const s = unfragment(u);
    const q = s.indexOf("?");
    if (q < 0) return [];
    const pairs = [];
    for (const part of s.slice(q + 1).split("&")) {
      if (!part) continue;
      const eq = part.indexOf("=");
      const key = decodePart(eq < 0 ? part : part.slice(0, eq));
      const val = eq < 0 ? "" : decodePart(part.slice(eq + 1));
      if (key === null || val === null) return null;
      pairs.push([key, val]);
    }
    return pairs;
  };
  const hostOf = u => ((/^https:\/\/([a-z0-9.-]+)(?::443)?(?:[/?#]|$)/i.exec(String(u || "")) || [])[1] || "").toLowerCase();
  const originOf = u => hostOf(u) ? "https://" + hostOf(u) : "";
  const base = doi => ".venv/bin/python -m paper_access.browser " + quote(doi) +
    (home ? " --home " + quote(home) : "");
  const MAX_BASE64 = Math.ceil(2800000 / 3) * 4;
  const SAFE_FILE = /^[A-Za-z0-9_.()+-]{1,200}$/;
  const start = Date.now();
  const status = () => tools.mcp__t3_code__preview_status({tabId});

  // Run a local command to completion. PDF extraction can take 30 s, longer than one yield.
  async function runCommand(cmd, timeoutMs = 60000) {
    let result = await tools.exec_command({cmd, workdir:root, yield_time_ms:1000});
    let output = result.output || "";
    const session_id = result.session_id;
    for (const until = Date.now() + timeoutMs; result.exit_code == null;) {
      if (session_id == null || Date.now() > until) return {exit_code:null, output};
      result = await tools.write_stdin({session_id, chars:"", yield_time_ms:1000});
      output += result.output || "";
    }
    return {exit_code:result.exit_code, output};
  }
  const lastLine = output => JSON.parse(output.trim().split(/\r?\n/).pop());

  const initial = await tools.mcp__t3_code__preview_status(tabId ? {tabId} : {});
  if (!initial.structuredContent?.available) return {status:"browser_unavailable"};
  const local = await runCommand(base(requested), 30000);
  if (local.exit_code !== 0) return {status:"unsupported", detail:local.output.slice(-150)};
  const plan = lastLine(local.output);
  // The normalized DOI from here on: doi.org links and upper case never cause mismatches.
  const doi = plan.doi;
  const cmd = base(doi);
  const {url, script} = plan;
  mode = mode === "pdf" ? "pdf" : plan.mode;
  const ownsTab = !tabId;
  let keepTab = false;
  if (ownsTab) {
    const opened = await tools.mcp__t3_code__preview_open({url, open:false, reuseExistingTab:false});
    tabId = opened.structuredContent?.tabId;
    if (!tabId) return {status:"open_failed", url};
  }
  // Never close a tab at a sign-in or challenge page: the user continues there.
  const handoff = () => { keepTab = true; return {status:"handoff", tabId, url}; };
  const variants = [url];
  if (url.includes("/doi/")) for (const k of ["full", "abs"]) variants.push(url.replace("/doi/", `/doi/${k}/`));
  const article = here => variants.some(v => v.toLowerCase() === here);
  const read = async offset => (await tools.mcp__t3_code__preview_evaluate({
    tabId, expression:script + "(" + JSON.stringify({url, doi, offset, mode}) + ")"
  })).structuredContent?.value;
  const evaluate = async expression =>
    (await tools.mcp__t3_code__preview_evaluate({tabId, expression})).structuredContent?.value;

  // The one new download that accept() attributes to the click. Two candidates are ambiguous.
  async function download(click, accept) {
    const prior = (await status()).structuredContent?.downloads || [];
    const clicked = await tools.mcp__t3_code__preview_act({tabId, action:"click", selector:click, timeoutMs:4000});
    if (clicked.isError) return "click_failed";
    for (const until = Date.now() + 20000; Date.now() < until;) {
      const state = (await status()).structuredContent;
      const fresh = (state?.downloads || []).filter(f => !prior.some(old => old.path === f.path) && accept(f));
      if (fresh.length > 1) return "download_ambiguous";
      if (fresh.length === 1 && fresh[0].completedAt) return fresh[0];
      await sleep(400);
    }
    return "download_incomplete";
  }

  try {
    let page;
    for (const deadline = start + 30000;;) {
      const current = (await status()).structuredContent;
      if (!current || current.control?.owner === "human") return handoff();
      const here = current.url?.split(/[?#]/)[0].toLowerCase() || "";
      const settled = !current.loading && current.title && !/^Just a moment/i.test(current.title);
      if (settled && (mode === "pdf" ? here.startsWith("https:") : article(here))) {
        page = await read(0);
        // Rendering can lag behind the load event. Retry transient states.
        if (page && !["waiting", "handoff"].includes(page.state)) {
          page.pageUrl = here;
          break;
        }
      } else if (settled && mode !== "pdf" && here.startsWith("https:") && Date.now() - start > 2000) {
        return handoff();  // A sign-in page or another site.
      }
      if (Date.now() > deadline) return handoff();
      await sleep(400);
    }
    if (mode === "pdf") return await articlePdf(page);
    if (page.state !== "ready") return {status:page.state, url};

    let raw = "";
    const {hash, size} = page;
    for (;;) {
      if (!/^[a-f0-9]{64}$/.test(page.hash) || !page.chunk || page.size > MAX_BASE64 ||
          page.hash !== hash || page.size !== size) return {status:"inconsistent"};
      raw += page.chunk;
      if (raw.length >= size) break;
      page = await read(raw.length);
      if (page?.state !== "ready") return {status:page?.state || "read_failed", url};
    }
    if (raw.length !== size) return {status:"incomplete", url};
    const readMs = Date.now() - start;

    const receiver = await tools.exec_command({
      cmd:cmd + " --encoding base64 --digest " + quote(hash), workdir:root, tty:true, yield_time_ms:400
    });
    const session_id = receiver.session_id;
    if (!session_id) return {status:"receiver_unavailable"};
    let output = receiver.output || "";
    for (const until = Date.now() + 5000; !/READY/.test(output);) {
      if (Date.now() > until) return {status:"receiver_unavailable"};
      const more = await tools.write_stdin({session_id, chars:"", yield_time_ms:250});
      if (more.exit_code != null) return {status:"receiver_unavailable"};
      output += more.output || "";
    }
    let result, sent = "";
    for (let i = 0; i < raw.length; i += 240000) {
      const chars = raw.slice(i, i + 240000) + (i + 240000 >= raw.length ? "\n" : "");
      result = await tools.write_stdin({session_id, chars, yield_time_ms:i + 240000 >= raw.length ? 1500 : 50});
      sent += result.output || "";
    }
    for (const until = Date.now() + 30000; result.exit_code == null;) {
      if (Date.now() > until) return {status:"receiver_timeout"};
      result = await tools.write_stdin({session_id, chars:"", yield_time_ms:1000});
      sent += result.output || "";
    }
    if (result.exit_code !== 0) return {status:"rejected", url};
    const receipt = lastLine(sent);
    const files = receipt.files || [];
    delete receipt.files;
    const summary = {...receipt, readMs, elapsedMs:Date.now() - start};
    if (!supplement && !file) return summary;

    // Bind the click to one exact approved filename from this capture.
    const name = file || files[supplement - 1];
    if (!files.includes(name) || (file && supplement && files[supplement - 1] !== file))
      return {...summary, pdf:"unmatched_file"};
    if (!SAFE_FILE.test(name) || !/\.pdf$/i.test(name) || !/^https:\/\/www\.(science|pnas)\.org\//i.test(url))
      return {...summary, pdf:"unsupported"};
    const expected = originOf(url) + "/doi/suppl/" + doi + "/suppl_file/" + name;
    const selector = 'a[download][href$="/' + name + '"]';
    const matches = await evaluate("Array.from(document.querySelectorAll(" + JSON.stringify(selector) + "),a=>a.href)");
    if (!Array.isArray(matches) || !matches.length ||
        !matches.every(m => String(m).toLowerCase() === expected.toLowerCase() && String(m).endsWith("/" + name)))
      return {...summary, pdf:"unmatched_link"};
    const done = await download(selector, f => f.fileName === name);
    if (typeof done === "string") return {...summary, pdf:done};
    // No size check here: the importer drops an older extraction of an oversized file.
    if (!/^https:\/\/www\.(science|pnas)\.org\/(doi\/suppl\/[^?#]+|action\/downloadSupplement\?(doi|file)=[^&#]+&(doi|file)=[^&#]+)$/i.test(done.url))
      return {...summary, pdf:"unmatched_download"};
    const input = await runCommand(
      cmd + " --pdf " + quote(name) + " " + quote(done.path) + " " + quote(done.url), 120000);
    return {...summary, pdf:input.exit_code === 0 ? lastLine(input.output) : "rejected",
            totalMs:Date.now() - start};
  } finally {
    if (ownsTab && !keepTab) {
      const state = (await status()).structuredContent;
      if (state?.control?.owner !== "human") await tools.mcp__t3_code__t3_preview_close({tabId});
    }
  }

  // Any publisher: click the page's own citation_pdf_url link and import that download.
  async function articlePdf(page) {
    if (page.state !== "pdf") return {status:page.state, url};
    const pdf = String(page.pdf || "");
    const pdfHost = hostOf(pdf);
    const pageHost = hostOf(page.pageUrl);
    // The PDF link must stay on the article's site (www.cell.com and cell.com, not elsewhere).
    const site = h => h.replace(/^www\./, "");
    if (!pdfHost || !pageHost || !(site(pdfHost) === site(pageHost) || pdfHost.endsWith("." + site(pageHost))))
      return {status:"pdf_link_untrusted", url, pdf:bare(pdf)};
    // Pages often repeat the Download PDF button. Mark the first visible matching link.
    const nonce = "pa" + Date.now().toString(36) + Math.floor(Math.random() * 1e9).toString(36);
    const marked = await evaluate("(() => {const want = " + JSON.stringify(pdf) + ";" +
      "document.querySelectorAll('a[data-paper-access-pdf]').forEach(a => a.removeAttribute('data-paper-access-pdf'));" +
      "const links = Array.from(document.querySelectorAll('a[href]')).filter(a => a.href === want &&" +
      " a.getClientRects().length > 0 && getComputedStyle(a).visibility === 'visible');" +
      "if (!links.length) return null;" +
      "links[0].setAttribute('data-paper-access-pdf', " + JSON.stringify(nonce) + ");" +
      "return {count: links.length, href: links[0].href};})()");
    if (!marked || marked.href !== pdf) return {status:"pdf_link_missing", url, pdf:bare(pdf)};
    const selector = 'a[data-paper-access-pdf="' + nonce + '"]';
    // Only the intended PDF: page.pdf itself (ignoring a fragment), or its exact scheme, host
    // and path with the exact ordered decoded values of every original query key (extra signing
    // keys allowed; malformed percent-encoding or conflicting values for original keys rejected).
    const wantPairs = queryPairs(pdf);
    if (wantPairs === null) return {status:"pdf_link_untrusted", url, pdf:bare(pdf)};
    const wantKeys = Array.from(new Set(wantPairs.map(p => p[0])));
    const vals = (pairs, k) => pairs.filter(p => p[0] === k).map(p => p[1]);
    const sameList = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
    const done = await download(selector, f => {
      const got = String(f.url || "");
      if (!got) return false;
      if (unfragment(got) === unfragment(pdf)) return true;
      if (hostOf(got) !== pdfHost || bare(got) !== bare(pdf)) return false;
      const have = queryPairs(got);
      if (have === null) return false;
      return wantKeys.every(k => sameList(vals(have, k), vals(wantPairs, k)));
    });
    if (typeof done === "string") {
      keepTab = true;  // The PDF may have opened in a viewer. Leave it to the user.
      return {status:done, tabId, url, pdf:bare(pdf)};
    }
    if (done.sizeBytes > 40000000) return {status:"too_large", url};
    // Verified against page.pdf above. Signed query strings never enter argv.
    const source = bare(done.url);
    const title = String(page.title || "").replace(/\s+/g, " ").trim().slice(0, 300);
    const input = await runCommand(cmd + " --article-pdf " + quote(done.path) + " " + quote(source) +
      (title ? " --title " + quote(title) : ""), 120000);
    if (input.exit_code !== 0) return {status:"rejected", url, detail:input.output.slice(-150)};
    const receipt = lastLine(input.output);
    delete receipt.files;
    return {...receipt, elapsedMs:Date.now() - start};
  }
})
