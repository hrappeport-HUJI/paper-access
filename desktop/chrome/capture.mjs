// No model-supplied URLs, scripts, tab IDs or filenames. Reconstruct the route
// independently, even though the local host has already validated the request.
const hosts = {
  "10.1038": "www.nature.com", "10.1073": "www.pnas.org", "10.1126": "www.science.org",
  "10.1007": "link.springer.com", "10.1002": "onlinelibrary.wiley.com",
  "10.1111": "onlinelibrary.wiley.com", "10.1093": "academic.oup.com",
  "10.1128": "journals.asm.org", "10.1109": "ieeexplore.ieee.org",
  "10.1016": "www.sciencedirect.com"
};
export function site(doi) {
  if (typeof doi !== "string" || !/^(?:10\.\d{4}\/[a-z0-9][a-z0-9._()-]{0,219}|10\.1093\/[a-z0-9-]{1,40}\/[a-z0-9][a-z0-9._-]{0,159})$/.test(doi)
      || doi.includes("..")) throw Error("unsupported");
  const host = hosts[doi.split("/")[0]];
  if (!host) throw Error("unsupported");
  return "https://" + host;
}

export function address(doi) {
  const origin = site(doi);
  const [prefix,suffix] = doi.split("/");
  switch(prefix) {
    case "10.1038": return origin + "/articles/" + suffix;
    case "10.1007": return origin + "/article/" + doi;
    case "10.1093": return origin + "/" + suffix.split(".")[0] + "/article-lookup/doi/" + doi;
    case "10.1109": case "10.1016": return "https://doi.org/" + doi;
    default: return origin + "/doi/" + doi;
  }
}

// Some publishers use internal article IDs. Constrain both the landing path
// and the DOI in the rendered metadata. Never pass query strings to the host.
export function articlePath(doi, actual) {
  const origin=site(doi), exact=address(doi);
  if (!actual?.startsWith(origin+"/") || /[?#]/.test(actual)) return false;
  if (actual.toLowerCase()===exact) return true;
  const path=actual.slice(origin.length);
  switch(doi.split("/")[0]) {
    case "10.1109": return /^\/document\/\d{1,14}\/?$/.test(path);
    case "10.1016": return /^\/science\/article\/(?:abs\/)?pii\/[A-Za-z0-9]{8,30}$/.test(path);
    case "10.1093": return /^\/[a-z0-9-]+\/(?:advance-)?article\/[a-z0-9./_-]+$/i.test(path) && !path.includes("..");
    case "10.1002": case "10.1111": case "10.1128":
      return path.toLowerCase()==="/doi/full/"+doi || path.toLowerCase()==="/doi/abs/"+doi;
    default: return false;
  }
}

export async function capture(api, reader, job, pause = ms => new Promise(r => setTimeout(r, ms))) {
  const url = address(job.doi);
  const origin = site(job.doi);
  const allowed = () => api.permissions.contains({origins: [origin + "/*"]});
  if (!(await allowed())) return {state: "disabled"};
  // The native host allows 24 s per response. Reserve time for serialization.
  const deadline = performance.now() + 20000;
  let download;
  if (job.pdf !== undefined) {
    const prefix = origin + "/doi/suppl/" + job.doi + "/suppl_file/";
    if (!["www.science.org","www.pnas.org","journals.asm.org","onlinelibrary.wiley.com"].includes(new URL(origin).hostname) || typeof job.pdf !== "string" ||
        !job.pdf.startsWith(prefix) || !/^[\w.()+-]+\.pdf$/i.test(job.pdf.slice(prefix.length)) ||
        job.pdf.includes("..")) return {state: "invalid"};
    // Atypon's /suppl_file/ links redirect. Construct the known same-site
    // endpoint ourselves, never follow a Location supplied by a page or server.
    const file = job.pdf.slice(prefix.length);
    download = origin + "/action/downloadSupplement?doi=" + encodeURIComponent(job.doi)
      + "&file=" + encodeURIComponent(file);
    const answer = await pdf(download, 14000);
    if (!(await allowed())) return {state: "disabled"};
    // Some subscriptions require first-party context. Only try that on a
    // forbidden response, never after a redirect, login page or rate limit.
    if (answer.state !== "first_party") return answer;
  }
  const {id} = await api.tabs.create({url, active: false});
  let owns = true, cleaned = false;
  try {
    while (performance.now() < deadline) {
      await pause(300);
      const tab = await api.tabs.get(id);
      if (tab.active) { owns = false; return {state: "handoff"}; }
      if (!(await allowed())) return {state: "disabled"};
      if (tab.status !== "complete") continue;
      // A redirect to a login or an ungranted site has no readable URL.
      if (!articlePath(job.doi,tab.url)) {
        // Some DOI resolvers add tracking to the canonical destination.
        // Discard the whole query before navigating. Never read the tagged page.
        const path=tab.url?.split(/[?#]/)[0];
        if (!cleaned && /^(10\.1016|10\.1109|10\.1007|10\.1093)\//.test(job.doi)
            && articlePath(job.doi,path)) {
          cleaned=true;
          await api.tabs.update(id,{url:path});
          continue;
        }
        if (tab.url?.startsWith(origin + "/") && /maintenance|bad gateway|service unavailable|error 5\d\d|unknown error/i.test(tab.title || ""))
          return {state: "publisher_error"};
        if (tab.url?.startsWith(origin + "/action/showLogin") || tab.url?.startsWith(origin + "/login"))
          return {state: "access_required"};
        return {state: "handoff"};
      }
      const remaining = Math.floor(deadline - performance.now());
      if (remaining <= 0) break;
      const [frame] = await api.scripting.executeScript({
        target: {tabId: id}, func: download ? pdf : reader,
        args: download ? [download, remaining, tab.url, job.doi, job.pdf] : (tab.url === url && /^(10\.1038|10\.1073|10\.1126)\//.test(job.doi) ? [url, 0, true] : [tab.url, 0, true, job.doi])
      });
      const answer = frame?.result;
      if (answer && answer.state !== "waiting") {
        if (!(await allowed())) return {state:"disabled"};
        if (answer.state==="springer_pdf" && origin==="https://link.springer.com" &&
            answer.pdf?.toLowerCase()===origin+"/content/pdf/"+job.doi+".pdf") {
          const left=Math.floor(deadline-performance.now());
          if (left<1) return {state:"timeout"};
          const file=await pdf(answer.pdf,left);
          if (!(await allowed())) return {state:"disabled"};
          if (file.state==="pdf") return {state:"article_pdf",data:file.data,title:answer.title};
          return file.state==="first_party"?{state:"access_required"}:file;
        }
        if (answer.state==="challenge" && job.onChallenge && await job.onChallenge(id)) {
          owns=false;
          return {state:"verification_pending"};
        }
        return answer;
      }
    }
    return {state: "timeout"};
  } finally {
    if (owns) {
      const tab = await api.tabs.get(id).catch(() => null);
      if (tab && !tab.active && (!tab.url || articlePath(job.doi,tab.url)))
        await api.tabs.remove(id).catch(() => {});
    }
  }
}

// Self-contained so Chrome can also run it in the article's isolated world.
async function pdf(url, timeout, article, doi, link) {
  if (article) {
    const meta = document.querySelector('meta[name="citation_doi"],meta[name="publication_doi"]');
    if (location.href !== article || new URL(url).origin !== location.origin ||
        meta?.content?.toLowerCase() !== doi ||
        !Array.from(document.querySelectorAll("a[href]")).some(a => a.href === link))
      return {state: "handoff"};
  }
  const r = await fetch(url, {credentials: article ? "same-origin" : "include",
    mode: article ? "same-origin" : "cors", redirect: "error",
    signal: AbortSignal.timeout(timeout), cache: "no-store"});
  if (!r.ok || !r.body || r.redirected || Number(r.headers.get("content-length")) > 16000000) {
    await r.body?.cancel();
    if (r.redirected) return {state: "handoff"};
    if (r.status === 429) return {state: "rate_limited"};
    if (r.status >= 500) return {state: "publisher_error"};
    if (r.status === 403 && !article) return {state: "first_party"};
    if (r.status === 401 || r.status === 403) return {state: "access_required"};
    return {state: "handoff"};
  }
  const reader = r.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      size += value.length;
      if (size > 16000000) return {state: "oversize"};
      chunks.push(value);
    }
    const bytes = new Uint8Array(await new Blob(chunks).arrayBuffer());
    if (!new TextDecoder().decode(bytes.slice(0, 5)).startsWith("%PDF-"))
      return {state: "handoff"};
    let binary = "";
    for (let i = 0; i < size; i += 16384)
      binary += String.fromCharCode(...bytes.subarray(i, i + 16384));
    return {state: "pdf", data: btoa(binary)};
  } finally { await reader.cancel(); }
}
