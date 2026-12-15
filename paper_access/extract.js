// Pure reader. Return only the visible article, public file links and article metadata.
// Pages are untrusted. The local importer independently checks identifiers and hosts.
(async (expected, offset = 0, complete = false) => {
  if (complete && location.href !== expected) return {state:"handoff"};
  const q = (s, root = document) => root.querySelector(s);
  const all = (s, root = document) => Array.from(root.querySelectorAll(s));
  const text = node => (node?.innerText || "").replace(/\s+/g, " ").trim();
  const origin = location.origin;
  const host = location.hostname;
  const nature = host === "www.nature.com";
  const url = origin + location.pathname;
  if (url.toLowerCase() !== expected.toLowerCase()) return {state:"handoff"};
  const doi = q('meta[name="citation_doi"],meta[name="publication_doi"]')?.content;
  const title = text(q("h1"));
  const status = globalThis.performance?.getEntriesByType?.("navigation")[0]?.responseStatus;
  if (status >= 500 || (!doi && /maintenance|service unavailable|bad gateway|error 5\d\d|unknown error/i.test(title)))
    return {state:"publisher_error"};
  if (status === 429 || (!doi && /too many requests/i.test(title))) return {state:"rate_limited"};
  if (!doi && /verify you are human|just a moment|security check/i.test(document.title || ""))
    return {state:"challenge"};
  if (!doi || !title) return {state:"waiting"};
  const identity = nature ? "10.1038/" + location.pathname.slice("/articles/".length)
    : location.pathname.slice("/doi/".length);
  if (doi.toLowerCase() !== identity.toLowerCase()) return {state:"invalid"};
  const banner = document.body?.innerText || "";
  const denied = /your institution (?:does not|doesn't) have access|not included in your (?:institution.s )?subscription/i.test(banner);
  const gated = /preview of subscription content|access through your institution|log in (?:to|for) (?:view|access)|get full access|subscribe to (?:read|access)|purchase this article/i.test(banner);
  const partial = () => ({state:denied ? "subscription_denied" : gated ? "access_required" : "no_body"});
  const sections = [], figures = [], supplements = [];
  const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === "visible";
  const add = (name, lines) => {
    const prose = lines.filter(Boolean).join("\n");
    if (prose) sections.push([name, prose]);
  };
  if (nature) {
    for (const section of all("section[data-title]")) {
      const name = section.dataset.title;
      if (/^(Abstract|Inline Recommendations|Significance)$/i.test(name)) continue;
      if (/^(References|Acknowledgements|Supplementary Information|Author information)$/i.test(name)) break;
      const lines = all("p", section).filter(p => visible(p) && !p.closest("figure") &&
        p.closest("section[data-title]") === section).map(text);
      add(name, lines);
    }
  } else {
    const container = q("#bodymatter > .core-container");
    if (!container) return partial();
    let main = [];
    for (const child of container.children) {
      if (!visible(child) || child.matches(".figure-wrap,figure,script,style")) continue;
      if (child.matches("section")) {
        add("Main", main);
        main = [];
        const label = text(q("h2,h3", child)) || "Body";
        if (/^(Supplementary|Supporting Information|References)/i.test(label)) continue;
        // Keep visible subheadings and inline formula text together with the prose.
        add(label, [text(child)]);
      } else if (child.matches("p,div")) main.push(text(child));
    }
    add("Main", main);
  }
  for (const fig of all(nature ? "section[data-title] figure" : "#bodymatter figure")) {
    if (!visible(fig)) continue;
    const caption = text(fig).replace(/Full size image/gi, "").trim();
    const match = nature ? caption.match(/^(?:Fig\.?|Figure)\s*(\d+)\b/i) :
      fig.id.match(/^(?:fig|F)0*(\d+)$/i);
    if (match && caption) figures.push(["Figure " + Number(match[1]), caption]);
  }
  const links = nature ? 'section[data-title="Supplementary information" i] a[href]' :
    'a[href*="/suppl_file/"]';
  for (const link of all(links)) {
    const file = new URL(link.href);
    if (file.protocol !== "https:" || file.search || file.hash || file.username || file.password) continue;
    if (nature && !file.pathname.includes("/esm/")) continue;
    supplements.push(file.origin + file.pathname);
  }
  if (/preview of subscription content/i.test(banner) ||
      sections.reduce((size, [, prose]) => size + prose.length, 0) < 1600) return partial();
  const huji = /full access to this article via (?:the )?Hebrew University/i.test(banner);
  const payload = JSON.stringify({url, doi, title, sections, figures, supplements, huji});
  if (payload.length > 700000) return {state:"oversize"};
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(payload));
  const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2,"0")).join("");
  return {state:"ready",hash,size:payload.length,chunk:complete ? payload : payload.slice(offset, offset + 12000)};
})
