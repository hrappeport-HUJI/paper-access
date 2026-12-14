// No model-supplied URLs, scripts, tab IDs or filenames. Reconstruct the route
// independently, even though the local host has already validated the request.
const hosts = {
  "10.1038": "www.nature.com",
  "10.1073": "www.pnas.org",
  "10.1126": "www.science.org"
};
export function address(doi) {
  if (typeof doi !== "string" || !/^10\.(1038|1073|1126)\/[a-z0-9][a-z0-9._-]{0,219}$/.test(doi)
      || doi.includes("..")) throw Error("unsupported");
  const [prefix, suffix] = doi.split("/");
  return "https://" + hosts[prefix] + (prefix === "10.1038" ? "/articles/" + suffix : "/doi/" + doi);
}

export async function capture(api, reader, job, pause = ms => new Promise(r => setTimeout(r, ms))) {
  const url = address(job.doi);
  const origin = new URL(url).origin;
  const allowed = () => api.permissions.contains({origins: [origin + "/*"]});
  if (!(await allowed())) return {state: "disabled"};
  if (job.pdf) {
    const prefix = origin + "/doi/suppl/" + job.doi + "/suppl_file/";
    if (origin === "https://www.nature.com" || typeof job.pdf !== "string" ||
        !job.pdf.startsWith(prefix) || !/^[\w.()+-]+\.pdf$/i.test(job.pdf.slice(prefix.length)) ||
        job.pdf.includes("..")) return {state: "invalid"};
    return await pdf(job.pdf);
  }
  const {id} = await api.tabs.create({url, active: false});
  let owns = true;
  try {
    for (let i = 0; i < 50; i++) {
      await pause(300);
      const tab = await api.tabs.get(id);
      if (tab.active) { owns = false; return {state: "handoff"}; }
      if (!(await allowed())) return {state: "disabled"};
      if (tab.status !== "complete") continue;
      // A redirect to a login or an ungranted site has no readable URL.
      if (tab.url !== url) return {state: "handoff"};
      const [frame] = await api.scripting.executeScript({
        target: {tabId: id}, func: reader, args: [url, 0, true]
      });
      const answer = frame?.result;
      if (answer && answer.state !== "waiting") {
        return await allowed() ? answer : {state: "disabled"};
      }
    }
    return {state: "timeout"};
  } finally {
    if (owns) {
      const tab = await api.tabs.get(id).catch(() => null);
      if (tab && !tab.active && (!tab.url || tab.url === url))
        await api.tabs.remove(id).catch(() => {});
    }
  }
}

async function pdf(url) {
  const r = await fetch(url, {credentials: "include", redirect: "error",
    signal: AbortSignal.timeout(14000), cache: "no-store"});
  if (!r.ok || !r.body || Number(r.headers.get("content-length")) > 16000000)
    return {state: "handoff"};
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
    if (!new TextDecoder().decode(bytes.slice(0, 1024)).includes("%PDF-"))
      return {state: "handoff"};
    let binary = "";
    for (let i = 0; i < size; i += 16384)
      binary += String.fromCharCode(...bytes.subarray(i, i + 16384));
    return {state: "pdf", data: btoa(binary)};
  } finally { await reader.cancel(); }
}
