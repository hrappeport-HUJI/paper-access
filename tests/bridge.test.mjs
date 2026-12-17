import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const t3Source = readFileSync(new URL("../skills/paper-access/t3.js", import.meta.url), "utf8");
// The T3 code-mode isolate offers ECMAScript built-ins and setTimeout only: no URL, fetch,
// Buffer, process, window or document. Run the helper exactly there.
const isolate = (extra = {}) => vm.runInNewContext(t3Source, {setTimeout, ...extra});
const capture = isolate();
const plain = v => JSON.parse(JSON.stringify(v));
const extractSource = readFileSync(new URL("../paper_access/extract.js", import.meta.url), "utf8");
const doi = "10.1126/demo";
const url = "https://www.science.org/doi/" + doi;
const wrap = value => ({structuredContent:value});
const value = v => wrap({value:v});
const secret = Buffer.from("secret ✓").toString("base64");

test("the helper never relies on host globals", () => {
  const context = {setTimeout};
  vm.runInNewContext(t3Source, context);
  for (const name of ["URL", "fetch", "Buffer", "process", "window", "document"])
    assert.equal(vm.runInNewContext("typeof " + name, context), "undefined");
});

function mock({mode = "html", pageUrl = url, planDoi = doi} = {}) {
  const log = {closed:0, read:0, sent:"", commands:[], clicks:[]};
  const tools = {
    mcp__t3_code__preview_status:async () => wrap({available:true, url:pageUrl, title:"Article", downloads:log.downloads || []}),
    mcp__t3_code__preview_open:async () => wrap({tabId:"new"}),
    mcp__t3_code__t3_preview_close:async () => { log.closed++; },
    mcp__t3_code__preview_evaluate:async () => {
      log.read++;
      return value({state:"ready", chunk:secret, size:secret.length, hash:"a".repeat(64)});
    },
    mcp__t3_code__preview_act:async ({selector}) => { log.clicks.push(selector); return {}; },
    exec_command:async ({cmd, tty}) => {
      assert(!cmd.includes(secret));
      log.commands.push(cmd);
      if (tty) return {session_id:17, output:"READY\r\n"};
      if (cmd.includes("--pdf") || cmd.includes("--article-pdf")) return {exit_code:0, output:JSON.stringify({status:"ok", files:[]})};
      return {exit_code:0, output:JSON.stringify({url, doi:planDoi, mode, script:"fn"})};
    },
    write_stdin:async ({chars}) => {
      log.sent += chars;
      return chars.endsWith("\n") ?
        {exit_code:0, output:JSON.stringify({status:"captured", files:["test.pdf", "b(1).pdf"]})} :
        {session_id:17, output:""};
    }
  };
  // The evaluate mock answers the article read first, then DOM queries.
  const evaluate = tools.mcp__t3_code__preview_evaluate;
  tools.answer = fn => {
    tools.mcp__t3_code__preview_evaluate = async args =>
      args.expression.startsWith("fn(") ? evaluate(args) : value(fn(args.expression));
  };
  return {tools, log};
}

test("transfers base64, returns just a receipt and closes its own tab", async () => {
  const {tools, log} = mock();
  const receipt = await capture(tools, ".", doi);
  assert.equal(receipt.status, "captured");
  assert(!JSON.stringify(receipt).includes(secret));
  assert.equal(log.sent, secret + "\n");
  assert(log.commands.some(c => c.includes("--encoding base64 --digest")));
  assert.equal(log.closed, 1);
});

test("leaves caller tab alone", async () => {
  const {tools, log} = mock();
  await capture(tools, ".", doi, {tabId:"caller"});
  assert.equal(log.closed, 0);
});

test("never reads the login page and keeps the tab open on handoff", async () => {
  const {tools, log} = mock({pageUrl:"https://login.example/"});
  const result = await capture(tools, ".", doi);
  assert.deepEqual(plain(result), {status:"handoff", tabId:"new", url});
  assert.equal(log.read, 0);
  assert.equal(log.sent, "");
  assert.equal(log.closed, 0);
});

test("accepts canonical /doi/full/ redirects", async () => {
  const {tools} = mock({pageUrl:url.replace("/doi/", "/doi/full/").toUpperCase()});
  assert.equal((await capture(tools, ".", doi)).status, "captured");
});

test("retries transient waiting states", async () => {
  const {tools, log} = mock();
  const ready = tools.mcp__t3_code__preview_evaluate;
  let n = 0;
  tools.mcp__t3_code__preview_evaluate = async args => ++n < 3 ? value({state:"waiting"}) : ready(args);
  assert.equal((await capture(tools, ".", doi)).status, "captured");
  assert.equal(log.sent, secret + "\n");
});

test("waits for a slow READY", async () => {
  const {tools, log} = mock();
  const exec = tools.exec_command;
  const write = tools.write_stdin;
  tools.exec_command = async args => args.tty ? {session_id:17, output:""} : exec(args);
  let polls = 0;
  tools.write_stdin = async args => args.chars === "" && !log.ready ?
    (++polls === 3 ? (log.ready = true, {session_id:17, output:"READY\n"}) : {session_id:17, output:""}) :
    write(args);
  assert.equal((await capture(tools, ".", doi)).status, "captured");
  assert.equal(polls, 3);
});

test("waits for the receiver to exit", async () => {
  const {tools} = mock();
  let waits = 0;
  tools.write_stdin = async ({chars}) => chars === "" && ++waits < 3 ? {session_id:17, output:""} :
    waits >= 3 ? {exit_code:0, output:JSON.stringify({status:"captured", files:[]})} : {session_id:17, output:""};
  assert.equal((await capture(tools, ".", doi)).status, "captured");
});

test("rejects cross-navigation captures", async () => {
  const {tools, log} = mock();
  let n = 0;
  tools.mcp__t3_code__preview_evaluate = async () => value({state:"ready", hash:String(++n).repeat(64), chunk:"a", size:2});
  assert.equal((await capture(tools, ".", doi)).status, "inconsistent");
  assert.equal(log.sent, "");
});

test("only clicks an approved file on the expected DOI and publisher", async () => {
  const {tools} = mock();
  tools.answer(() => ["https://other.org/test.pdf"]);
  assert.equal((await capture(tools, ".", doi, {supplement:1})).pdf, "unmatched_link");
  assert.equal((await capture(tools, ".", doi, {file:"evil.pdf"})).pdf, "unmatched_file");
  assert.equal((await capture(tools, ".", doi, {supplement:2, file:"test.pdf"})).pdf, "unmatched_file");
});

test("downloads the exact approved filename", async () => {
  const {tools, log} = mock();
  const href = "https://www.science.org/doi/suppl/" + doi + "/suppl_file/b(1).pdf";
  tools.answer(() => [href]);
  tools.mcp__t3_code__preview_act = async ({selector}) => {
    log.clicks.push(selector);
    log.downloads = [{fileName:"b(1).pdf", completedAt:1, path:"/tmp/b(1).pdf", sizeBytes:10, url:href}];
    return {};
  };
  const result = await capture(tools, ".", doi, {file:"b(1).pdf"});
  assert.equal(result.pdf.status, "ok");
  assert.deepEqual(log.clicks, ['a[download][href$="/b(1).pdf"]']);
  assert(log.commands.some(c => c.includes("--pdf 'b(1).pdf' '/tmp/b(1).pdf'")));
});

test("an oversized supplement still reaches the importer, which drops stale text", async () => {
  const {tools, log} = mock();
  const href = "https://www.science.org/doi/suppl/" + doi + "/suppl_file/test.pdf";
  tools.answer(() => [href]);
  tools.mcp__t3_code__preview_act = async () => {
    log.downloads = [{fileName:"test.pdf", completedAt:1, path:"/tmp/test.pdf", sizeBytes:20000000, url:href}];
    return {};
  };
  const exec = tools.exec_command;
  tools.exec_command = async args => args.cmd.includes("--pdf ") ?
    (log.commands.push(args.cmd), {exit_code:0, output:JSON.stringify({status:"too_large", file:"test.pdf"})}) : exec(args);
  const result = await capture(tools, ".", doi, {file:"test.pdf"});
  assert.equal(result.pdf.status, "too_large");
  assert(log.commands.some(c => c.includes("--pdf 'test.pdf' '/tmp/test.pdf'")));
});

test("supplement download waits for slow extraction", async () => {
  const {tools, log} = mock();
  const href = "https://www.science.org/doi/suppl/" + doi + "/suppl_file/test.pdf";
  tools.answer(() => [href, href]);  // Two identical links are fine.
  tools.mcp__t3_code__preview_act = async () => {
    log.downloads = [{fileName:"test.pdf", completedAt:1, path:"/tmp/test.pdf", sizeBytes:10, url:href}];
    return {};
  };
  const exec = tools.exec_command;
  tools.exec_command = async args => args.cmd.includes("--pdf ") ? {session_id:5, output:""} : exec(args);
  const write = tools.write_stdin;
  let polls = 0;
  tools.write_stdin = async args => args.session_id === 5 ?
    (++polls < 4 ? {session_id:5, output:""} : {exit_code:0, output:JSON.stringify({status:"supplement_text"})}) :
    write(args);
  const result = await capture(tools, ".", doi, {supplement:1});
  assert.equal(result.pdf.status, "supplement_text");
  assert.equal(polls, 4);
});

const CELL = "10.1016/j.cell.2020.01.001";
const PDF = "https://www.cell.com/action/showPdf?pii=1";

function pdfMock({downloads, title = "Cell  title\nhere"} = {}) {
  const {tools, log} = mock({mode:"pdf", pageUrl:"https://www.cell.com/article", planDoi:CELL});
  log.reads = [];
  tools.mcp__t3_code__preview_evaluate = async ({expression}) => {
    if (expression.startsWith("fn(")) {
      log.reads.push(JSON.parse(expression.slice(3, -1)));
      return value({state:"pdf", pdf:PDF, title});
    }
    log.mark = expression;
    const nonce = expression.match(/setAttribute\('data-paper-access-pdf', "([^"]+)"\)/)[1];
    log.nonce = nonce;
    return value({count:2, href:PDF});
  };
  tools.mcp__t3_code__preview_act = async ({selector}) => {
    log.clicks.push(selector);
    log.downloads = downloads;
    return {};
  };
  return {tools, log};
}

test("imports the article PDF for other publishers", async () => {
  const downloads = [{fileName:"main.pdf", completedAt:1, path:"/tmp/main.pdf", sizeBytes:10, url:PDF + "&token=SECRET#x"}];
  const {tools, log} = pdfMock({downloads});
  // A doi.org link in any case: the plan's normalized DOI is used from then on.
  const result = await capture(tools, ".", "https://doi.org/10.1016/J.CELL.2020.01.001");
  assert.equal(result.status, "ok");
  assert.equal(log.reads[0].doi, CELL);
  // Two identical buttons: the first visible one is marked and clicked.
  assert(log.mark.includes("getClientRects"));
  assert.deepEqual(log.clicks, ['a[data-paper-access-pdf="' + log.nonce + '"]']);
  const command = log.commands.find(c => c.includes("--article-pdf"));
  assert(command.startsWith(".venv/bin/python -m paper_access.browser '" + CELL + "'"));
  assert(command.includes("--article-pdf '/tmp/main.pdf' 'https://www.cell.com/action/showPdf'"));
  assert(command.endsWith("--title 'Cell title here'"));
  assert(!command.includes("SECRET"));
  assert.equal(log.closed, 1);
});

test("article PDF import ignores unrelated downloads", async () => {
  let now = 0;
  const FakeDate = {now:() => (now += 1000)};
  const fast = isolate({Date:FakeDate, setTimeout:fn => fn()});
  const downloads = [{fileName:"other.pdf", completedAt:1, path:"/tmp/other.pdf", sizeBytes:10,
    url:"https://evil.example/other.pdf"}];
  const {tools, log} = pdfMock({downloads});
  const result = await fast(tools, ".", CELL);
  assert.equal(result.status, "download_incomplete");
  assert(!log.commands.some(c => c.includes("--article-pdf")));
});

test("article PDF import never takes an earlier or unrelated PDF from the same host", async () => {
  const earlier = {fileName:"main.pdf", completedAt:1, path:"/tmp/earlier.pdf", sizeBytes:10, url:PDF};
  const other = {fileName:"other.pdf", completedAt:2, path:"/tmp/other.pdf", sizeBytes:10,
    url:"https://www.cell.com/action/showPdf?pii=2"};
  const intended = {fileName:"main.pdf", completedAt:3, path:"/tmp/main (1).pdf", sizeBytes:10,
    url:PDF + "&token=SECRET"};
  const {tools, log} = pdfMock({downloads:[earlier, other, intended]});
  log.downloads = [earlier];  // Already in the browser before the click.
  const result = await capture(tools, ".", CELL);
  assert.equal(result.status, "ok");
  const command = log.commands.find(c => c.includes("--article-pdf"));
  assert(command.includes("--article-pdf '/tmp/main (1).pdf' 'https://www.cell.com/action/showPdf'"));
  assert(!command.includes("SECRET") && !command.includes("earlier"));

  let now = 0;
  const fast = isolate({Date:{now:() => (now += 1000)}, setTimeout:fn => fn()});
  const second = pdfMock({downloads:[earlier, other]});
  second.log.downloads = [earlier];
  assert.equal((await fast(second.tools, ".", CELL)).status, "download_incomplete");
  assert(!second.log.commands.some(c => c.includes("--article-pdf")));
});

test("article PDF downloads with a different path, missing query or conflicting query key are refused", async () => {
  let now = 0;
  const fast = isolate({Date:{now:() => (now += 1000)}, setTimeout:fn => fn()});
  for (const got of [
    "https://www.cell.com/action/showPdf",
    "https://www.cell.com/action/showPdf/x?pii=1",
    "https://cell.com/action/showPdf?pii=1",
    "https://www.cell.com/action/showPdf?pii=2&pii=1",
    "https://www.cell.com/action/showPdf?pii=1&pii=2",
    "https://www.cell.com/action/showPdf?pii=1&%70ii=2",
    "https://www.cell.com/action/showPdf?%70ii=2&pii=1",
    "https://www.cell.com/action/showPdf?pii=1&sig=abc?xyz&pii=2",
  ]) {
    const {tools, log} = pdfMock({downloads:[{fileName:"m.pdf", completedAt:1, path:"/tmp/m.pdf", sizeBytes:10, url:got}]});
    assert.equal((await fast(tools, ".", CELL)).status, "download_incomplete", got);
    assert(!log.commands.some(c => c.includes("--article-pdf")));
  }
});

test("article PDF links must stay on the article's site", async () => {
  const {tools, log} = pdfMock({downloads:[]});
  const evaluate = tools.mcp__t3_code__preview_evaluate;
  tools.mcp__t3_code__preview_evaluate = async args => args.expression.startsWith("fn(") ?
    value({state:"pdf", pdf:"https://evil.example/a.pdf"}) : evaluate(args);
  assert.equal((await capture(tools, ".", CELL)).status, "pdf_link_untrusted");
  assert.deepEqual(log.clicks, []);
});

test("article PDF import waits for slow extraction", async () => {
  const downloads = [{fileName:"main.pdf", completedAt:1, path:"/tmp/main.pdf", sizeBytes:10, url:PDF}];
  const {tools} = pdfMock({downloads});
  const exec = tools.exec_command;
  tools.exec_command = async args => args.cmd.includes("--article-pdf") ? {session_id:9, output:""} : exec(args);
  let polls = 0;
  tools.write_stdin = async ({session_id}) => {
    assert.equal(session_id, 9);
    return ++polls < 5 ? {session_id:9, output:""} : {exit_code:0, output:JSON.stringify({status:"captured"})};
  };
  assert.equal((await capture(tools, ".", CELL)).status, "captured");
  assert.equal(polls, 5);
});

// extract.js against a minimal page.
function page({href, metas = {}}) {
  const u = new URL(href);
  globalThis.location = {href, origin:u.origin, pathname:u.pathname, hostname:u.hostname};
  globalThis.window = globalThis;
  delete globalThis.__paperAccessCapture;
  globalThis.document = {
    querySelector:s => {
      const name = s.match(/meta\[name="([^"]+)"\]/)?.[1];
      return name && metas[name] ? {content:metas[name]} : null;
    },
    querySelectorAll:() => [],
  };
  return eval(extractSource);
}

test("extract: canonical URL waits for render instead of handing off", async () => {
  const run = page({href:url.replace("/doi/", "/doi/abs/")});
  assert.equal((await run({url, doi})).state, "waiting");
  const other = page({href:"https://www.science.org/action/ssostart"});
  assert.equal((await other({url, doi})).state, "handoff");
});

test("extract: PDF mode checks the DOI case-insensitively", async () => {
  const metas = {citation_doi:"10.1016/J.CELL.1", citation_pdf_url:"/pdf/1"};
  let run = page({href:"https://www.cell.com/fulltext", metas});
  assert.deepEqual(await run({url:"https://doi.org/10.1016/j.cell.1", doi:"10.1016/j.cell.1", mode:"pdf"}),
    {state:"pdf", pdf:"https://www.cell.com/pdf/1", title:""});
  run = page({href:"https://www.cell.com/fulltext",
    metas:{...metas, citation_doi:"https://doi.org/10.1016/j.cell.1", citation_title:" A  title "}});
  assert.equal((await run({url:"x", doi:"10.1016/j.cell.1", mode:"pdf"})).title, "A title");
  run = page({href:"https://www.cell.com/fulltext", metas:{citation_doi:"10.1016/other"}});
  assert.equal((await run({url:"x", doi:"10.1016/j.cell.1", mode:"pdf"})).state, "doi_mismatch");
});

test("extract: later chunks come from the cached snapshot", async () => {
  const run = page({href:url});
  globalThis.__paperAccessCapture = {url, hash:"f".repeat(64), base64:"x".repeat(100000)};
  const second = await run({url, doi, offset:48000});
  assert.equal(second.chunk.length, 48000);
  assert.equal(second.size, 100000);
  const last = await run({url, doi, offset:96000});
  assert.equal(last.chunk.length, 4000);
});
