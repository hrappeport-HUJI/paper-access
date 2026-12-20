// Pure reader. Return only the visible article, public file links and article metadata.
// Pages are untrusted. The local importer independently checks identifiers and hosts.
(async ({url: expected, doi: wanted = "", offset = 0, mode = "html"}) => {
  const q = (s, root = document) => root.querySelector(s);
  const all = (s, root = document) => Array.from(root.querySelectorAll(s));
  const text = node => (node?.innerText || "").replace(/\s+/g, " ").trim();
  const meta = name => q(`meta[name="${name}"]`)?.content?.trim() || "";
  const doi = (meta("citation_doi") || meta("publication_doi"))
    .replace(/^(?:doi:\s*|https?:\/\/(?:dx\.)?doi\.org\/)/i, "");
  if (mode === "pdf") {
    // Any publisher: report the article PDF link only after the page shows the same DOI.
    if (!doi) return {state:"waiting"};
    if (doi.toLowerCase() !== wanted.toLowerCase()) return {state:"doi_mismatch"};
    let pdf;
    try { pdf = new URL(meta("citation_pdf_url"), location.href); } catch { return {state:"no_pdf"}; }
    if (!meta("citation_pdf_url") || pdf.protocol !== "https:") return {state:"no_pdf"};
    // A short title lets the importer check the PDF's opening page beside the DOI.
    const title = (meta("citation_title") || text(q("h1"))).replace(/\s+/g, " ").trim().slice(0, 300);
    return {state:"pdf", pdf:pdf.href, title};
  }
  const url = location.origin + location.pathname;
  // Publishers redirect /doi/ to canonical /doi/full/ or /doi/abs/ pages.
  const variants = [expected];
  if (expected.includes("/doi/")) for (const k of ["full", "abs"]) variants.push(expected.replace("/doi/", `/doi/${k}/`));
  if (!variants.some(v => v.toLowerCase() === url.toLowerCase())) return {state:"handoff"};
  const cached = window.__paperAccessCapture;
  if (!(offset > 0 && cached?.url === url)) {
    const title = text(q("h1"));
    if (!doi || !title) return {state:"waiting"};
    const nature = location.hostname === "www.nature.com";
    const sections = [], figures = [], supplements = [], labels = new Set();
    const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === "visible";
    const add = (name, lines) => {
      const prose = lines.filter(Boolean).join("\n");
      if (prose) sections.push([name, prose]);
    };
    const figure = (label, caption) => {
      if (caption && !labels.has(label)) { labels.add(label); figures.push([label, caption]); }
    };
    if (nature) {
      // Skip metadata sections but keep reading: Methods and Extended Data can follow them.
      const skip = /^(Inline Recommendations|References|Acknowledgements|Supplementary Information|Author information|Ethics declarations|Additional information|Rights and permissions|About this article|Peer review|Extended data figures and tables|Source data|Change history|Comments)$/i;
      for (const section of all("section[data-title]")) {
        const name = section.dataset.title;
        if (skip.test(name)) continue;
        const lines = all("p", section).filter(p => visible(p) && !p.closest("figure") &&
          p.closest("section[data-title]") === section).map(text);
        add(name, lines);
      }
    } else {
      const container = q("#bodymatter > .core-container");
      if (!container) return {state:"no_body"};
      const seen = new Set();
      for (const node of all('#abstracts [role="doc-abstract"], #abstracts > section')) {
        if (seen.has(node) || !visible(node)) continue;
        all("section", node).forEach(n => seen.add(n));
        const label = text(q("h2,h3", node)) || "Abstract";
        add(label, all('[role="paragraph"], p', node).map(text));
      }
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
      const match = nature ? caption.match(/^(Extended Data\s+)?(?:Fig\.?|Figure)\s*(\d+)\b/i) :
        fig.id.match(/^(?:fig|F)0*(\d+)$/i);
      if (!match) continue;
      figure(nature ? (match[1] ? "Extended Data Figure " : "Figure ") + Number(match[2]) :
        "Figure " + Number(match[1]), caption);
    }
    if (nature) {
      for (const item of all('[data-test="supp-item"]')) {
        const match = text(q("h3", item)).match(/^Extended Data (Fig\.?|Figure|Table)\s*(\d+)\b/i);
        if (match) figure(`Extended Data ${/^t/i.test(match[1]) ? "Table" : "Figure"} ${Number(match[2])}`, text(item));
      }
    }
    const links = nature ? 'section[data-title="Supplementary information" i] a[href]' :
      'a[href*="/suppl_file/"]';
    for (const link of all(links)) {
      const file = new URL(link.href);
      if (file.protocol !== "https:" || file.search || file.hash || file.username || file.password) continue;
      if (nature && !file.pathname.includes("/esm/")) continue;
      supplements.push(file.origin + file.pathname);
    }
    const banner = document.body?.innerText || "";
    if (/preview of subscription content/i.test(banner)) return {state:"no_body"};
    const huji = /full access to this article via (?:the )?Hebrew University/i.test(banner);
    const payload = JSON.stringify({url, doi, title, sections, figures, supplements, huji});
    const bytes = new TextEncoder().encode(payload);
    if (bytes.length > 2800000) return {state:"oversize"};
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const hash = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    // Serialize, encode and hash once. Later chunks come from the same snapshot.
    window.__paperAccessCapture = {url, hash, base64:btoa(binary)};
  }
  const {hash, base64} = window.__paperAccessCapture;
  return {state:"ready", hash, size:base64.length, chunk:base64.slice(offset, offset + 48000)};
})
