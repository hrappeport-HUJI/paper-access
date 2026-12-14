"""Conservative document identity checks. Never infer full text from response status."""

import re
import subprocess
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from defusedxml.ElementTree import fromstring

DOI = re.compile(r"10\.\d{4,9}/[a-z0-9._;()/+:-]{1,220}", re.IGNORECASE)
SUPP = re.compile(
    r"suppl|supporting|moesm|_esm|\.sapp|_sm\b|_si\b|_mdar|_mmc", re.IGNORECASE
)


def normalize(value):
    value = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
        "",
        value.strip(),
        flags=re.IGNORECASE,
    )
    value = unquote(value).lower()
    if not DOI.fullmatch(value) or ".." in value or "//" in value:
        raise ValueError("Provide one DOI or doi.org link")
    return value


@dataclass
class Document:
    doi: str
    title: str
    source: str
    version: str
    sections: list[list[str]]
    supplements: list[dict] = field(default_factory=list)
    access: str = ""
    identity: str = "article DOI"
    extracted_utc: str = ""
    text_sha256: str = ""

    def record(self):
        return asdict(self)


def clean(text):
    return " ".join(text.split())


def folded(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKD", text).casefold())


def substantial(sections):
    return sum(len(text) for _, text in sections) >= 1600


def nature(doi, data):
    s = BeautifulSoup(data, "lxml")
    tag = s.select_one('meta[name="citation_doi"]')
    title = s.select_one('meta[name="citation_title"]')
    if not tag or not title or tag.get("content", "").lower() != doi:
        return None
    sections, supplements = [], {}
    for node in s.select("section[data-title]"):
        label = node["data-title"]
        if label.lower() in ("supplementary information", "supplementary material"):
            for a in node.select("a[href]"):
                url = a["href"]
                parsed = urlsplit(url)
                if (
                    parsed.scheme == "https"
                    and parsed.netloc
                    in {"static-content.springer.com", "media.springernature.com"}
                    and not parsed.query
                    and doi in unquote(parsed.path).lower()
                ):
                    supplements[url] = {
                        "label": clean(a.get_text(" ", strip=True))[:150],
                        "url": url,
                    }
        if label.lower() in {
            "references",
            "acknowledgements",
            "author information",
            "ethics declarations",
            "additional information",
            "supplementary information",
            "rights and permissions",
            "about this article",
            "abstract",
            "inline recommendations",
            "powerpoint slides",
            "extended data figures and tables",
        }:
            continue
        paras = [
            clean(p.get_text(" ", strip=True))
            for p in node.select("p")
            if p.find_parent("section") == node and not p.find_parent("figure")
        ]
        if paras:
            sections.append([label, "\n".join(paras)])
    if not substantial(sections) or not any(
        re.match(r"^(main|results|discussion|methods|introduction)\b", k, re.IGNORECASE)
        for k, _ in sections
    ):
        return None
    if "preview of subscription content" in s.get_text(" ", strip=True).lower():
        return None
    for fig in s.select("figure"):
        cap = fig.select_one("figcaption")
        if cap and cap.get_text(strip=True):
            label = clean(cap.get_text(" ", strip=True))
            match = re.match(
                r"^(?:Extended Data )?(?:Figure|Fig\.?)\s*\d+\b", label, re.IGNORECASE
            )
            if match:
                caption = clean(fig.get_text(" ", strip=True)).replace(
                    "Full size image", ""
                )
                sections.append([match[0], caption])
    granted = bool(
        re.search(
            r"full access to this article via (?:the )?Hebrew University",
            clean(s.get_text(" ", strip=True)),
            re.IGNORECASE,
        )
    )
    return Document(
        doi,
        title["content"],
        "nature",
        "published",
        sections,
        list(supplements.values()),
        "HUJI" if granted else "publisher",
    )


def jats(doi, data):
    root = fromstring(data)
    meta = root.find("./front/article-meta")
    body = root.find("body")
    if (
        meta is None
        or body is None
        or (meta.findtext("article-id[@pub-id-type='doi']") or "").strip().lower()
        != doi
    ):
        return None

    def txt(node):
        return clean("".join(node.itertext())) if node is not None else ""

    title = txt(meta.find("title-group/article-title"))
    sections = []

    # Visit body paragraphs exactly once, preserving hierarchy for nested methods.
    def walk(node, name):
        lines = []
        for child in node:
            if child.tag == "p":
                lines.append(txt(child))
            elif child.tag == "sec":
                if lines:
                    sections.append([name, "\n".join(lines)])
                    lines = []
                label = txt(child.find("title")) or "Section"
                walk(child, label if name == "Body" else name + " / " + label)
        if lines:
            sections.append([name, "\n".join(lines)])

    walk(body, "Body")
    if not title or not substantial(sections):
        return None
    for fig in body.iter("fig"):
        if caption := txt(fig.find("caption")):
            sections.append([txt(fig.find("label")) or "Figure", caption])
    files = {}
    for node in list(root.iter("supplementary-material")) + list(
        root.iter("inline-supplementary-material")
    ):
        for sub in node.iter():
            name = sub.get("{http://www.w3.org/1999/xlink}href")
            if name and "/" not in name and "?" not in name:
                files[name] = {
                    "file": name,
                    "label": (txt(node.find("label")) or txt(node.find("caption")))[
                        :120
                    ],
                }
    pmcid = (
        meta.findtext("article-id[@pub-id-type='pmcid']")
        or meta.findtext("article-id[@pub-id-type='pmc']")
        or ""
    )
    if re.fullmatch(r"(?:PMC)?\d+", pmcid):
        for item in files.values():
            item["article"] = (
                "https://pmc.ncbi.nlm.nih.gov/articles/PMC"
                + pmcid.removeprefix("PMC")
                + "/"
            )
    version = (
        "preprint"
        if root.get("article-type") == "preprint"
        or doi.startswith(("10.1101/", "10.64898/"))
        else "repository copy"
    )
    return Document(doi, title, "europe_pmc", version, sections, list(files.values()))


def read_pdf(doi, title, path, supplements):
    path = Path(path)
    if SUPP.search(path.stem) or path.stat().st_size > 60_000_000:
        return None
    result = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", "-raw", str(path.resolve()), "-"],
        capture_output=True,
        timeout=12,
        check=True,
    )
    pages = result.stdout.decode("utf-8", errors="replace").split("\f")
    first = clean(pages[0])
    if re.search(
        r"^(?:electronic )?(?:supplementary|supporting|supplemental)\s+(?:information|materials?|appendix|data)",
        first[:250],
        re.IGNORECASE,
    ):
        return None
    title_match = len(folded(title)) >= 16 and folded(title) in folded(first[:3200])
    doi_match = bool(
        re.search(re.escape(doi) + r"(?![a-z0-9_-])", first, re.IGNORECASE)
    )
    # Some older PDFs predate DOIs. Require the curated mapping and a long
    # exact title in the opening text. Report that weaker evidence explicitly.
    long_title = len(folded(title)) >= 30 and folded(title) in folded(first[:2000])
    if not title_match or not (doi_match or long_title):
        return None
    sections = [
        [f"Page {i}", clean(page)] for i, page in enumerate(pages, 1) if clean(page)
    ]
    if len(sections) < 2 or not substantial(sections):
        return None
    return Document(
        doi,
        title,
        "local",
        "preprint" if doi.startswith(("10.1101/", "10.64898/")) else "local copy",
        sections,
        supplements,
        identity="first-page DOI and title" if doi_match else "indexed title only",
    )
