// Run in a T3 code-mode tool. Only the DOI, public publisher URL and receipt
// need to appear in model context. A caller-supplied tab stays with its owner.
(async function capture(tools, root, doi, {tabId, home, supplement} = {}) {
  const quote = s => "'" + s.replaceAll("'", "'\\''") + "'";
  const cmd = ".venv/bin/python -m paper_access.browser " + quote(doi) +
    (home ? " --home " + quote(home) : "");
  const start = Date.now();
  const initial = await tools.mcp__t3_code__preview_status(tabId ? {tabId} : {});
  if (!initial.structuredContent?.available) return {status:"browser_unavailable"};
  const local = await tools.exec_command({cmd, workdir:root});
  if (local.exit_code !== 0) return {status:"unsupported", detail:local.output.slice(-150)};
  const {url,script} = JSON.parse(local.output);
  const ownsTab = !tabId;
  if (ownsTab) {
    const opened = await tools.mcp__t3_code__preview_open({url, open:false, reuseExistingTab:false});
    tabId = opened.structuredContent?.tabId;
    if (!tabId) return {status:"open_failed", url};
  }
  try {
    let raw = "", hash, size;
    for (let attempt=0; attempt<85; attempt++) {
      const current = (await tools.mcp__t3_code__preview_status({tabId})).structuredContent;
      if (!current || current.control?.owner==="human") return {status:"handoff",url};
      const samePage = current.url?.split(/[?#]/)[0].toLowerCase() === url.toLowerCase();
      if (!samePage || current.loading || !current.title || /^Just a moment/i.test(current.title)) {
        if (Date.now()-start > 20000 || (!samePage && !current.loading && current.url?.startsWith("https:"))) {
          return {status:"handoff",url};
        }
        await new Promise(r=>setTimeout(r,400));
        continue;
      }
      const read=await tools.mcp__t3_code__preview_evaluate({
        tabId,expression:script+"("+JSON.stringify(url)+","+raw.length+")"
      });
      const page=read.structuredContent?.value;
      if (!page || page.state!=="ready") return {status:page?.state||"read_failed",url};
      if (!/^[a-f0-9]{64}$/.test(page.hash) || !page.chunk || page.size>700000 ||
          (hash && (page.hash!==hash || page.size!==size))) return {status:"inconsistent"};
      hash=page.hash;
      size=page.size;
      raw+=page.chunk;
      if (raw.length===size) break;
    }
    if (!hash || raw.length!==size) return {status:"incomplete",url};
    const readMs=Date.now()-start;
    const receiver=await tools.exec_command({
      cmd:cmd+" --digest "+quote(hash),workdir:root,tty:true,yield_time_ms:400
    });
    if (!receiver.session_id) return {status:"receiver_unavailable"};
    let ready=receiver.output;
    if (!ready.trim()) {
      ready+=(await tools.write_stdin({session_id:receiver.session_id,chars:"",yield_time_ms:500})).output;
    }
    if (ready.trim()!=="READY") return {status:"receiver_unavailable"};
    let receipt=await tools.write_stdin({
      session_id:receiver.session_id,chars:raw+"\n",yield_time_ms:1500
    });
    if (receipt.session_id) {
      const done=await tools.write_stdin({session_id:receipt.session_id,chars:"",yield_time_ms:2000});
      receipt={...done, output:receipt.output+done.output};
    }
    if (receipt.exit_code!==0) return {status:"rejected",url};
    const result = JSON.parse(receipt.output);
    const name = result.files[supplement - 1];
    delete result.files;
    const summary = {...result, readMs, elapsedMs:Date.now()-start};
    if (!supplement) return summary;
    if (!Number.isInteger(supplement) || !/^[\w.-]+\.pdf$/i.test(name || "") ||
        !/^https:\/\/www\.(science|pnas)\.org\//.test(url)) return {...summary, pdf:"unsupported"};
    const selector = 'a[download][href$="/' + name + '"]';
    const check = await tools.mcp__t3_code__preview_evaluate({
      tabId, expression:"Array.from(document.querySelectorAll("+JSON.stringify(selector)+"),a=>a.href)"
    });
    const matches=check.structuredContent?.value;
    if (matches?.length!==1 || matches[0]!==url.replace("/doi/","/doi/suppl/")+"/suppl_file/"+name)
      return {...summary, pdf:"unmatched_link"};
    const prior = (await tools.mcp__t3_code__preview_status({tabId})).structuredContent?.downloads || [];
    const click = await tools.mcp__t3_code__preview_act({tabId,action:"click",selector,timeoutMs:4000});
    if (click.isError) return {...summary,pdf:"click_failed"};
    for (let retry=0;retry<30;retry++) {
      const state = (await tools.mcp__t3_code__preview_status({tabId})).structuredContent;
      const file = state?.downloads?.find(f=>f.fileName===name && f.completedAt &&
        !prior.some(old=>old.path===f.path));
      if (file) {
        if (file.sizeBytes>16000000) return {...summary,pdf:"too_large"};
        if (!/^https:\/\/www\.(science|pnas)\.org\/(doi\/suppl\/[^?#]+|action\/downloadSupplement\?(doi|file)=[^&#]+&(doi|file)=[^&#]+)$/.test(file.url))
          return {...summary, pdf:"unmatched_download"};
        const input = await tools.exec_command({
          cmd:cmd+" --pdf "+supplement+" "+quote(file.path)+" "+quote(file.url),workdir:root
        });
        return {...summary,pdf:input.exit_code===0 ? JSON.parse(input.output) : "rejected",
                totalMs:Date.now()-start};
      }
      await new Promise(r=>setTimeout(r,400));
    }
    return {...summary,pdf:"download_incomplete"};

  } finally {
    if (ownsTab) {
      const state=(await tools.mcp__t3_code__preview_status({tabId})).structuredContent;
      if (state?.control?.owner!=="human") await tools.mcp__t3_code__t3_preview_close({tabId});
    }
  }
})
