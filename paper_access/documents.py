"""Conservative document identity checks. Never infer full text from response status."""

import hashlib
import json
import re
import subprocess
import threading
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup
from defusedxml.ElementTree import fromstring

from .publishers import LIMITS, file_name, supplement_origin

# Bump when extraction output changes so local cache entries are rebuilt.
PARSER = 2

DOI = re.compile(r"10\.\d{4,9}/[a-z0-9._;()/:+<>\[\]-]{1,220}", re.IGNORECASE)
DOI_PREFIX = re.compile(
    r"^(?:(?:https?://)?(?:www\.|dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE
)
# Supplement filename conventions, matched against a file stem. Separator-anchored tokens
# (paper_supp, mmc1, SI, ESM_1), the words Supplementary, Supplemental, Suppl. and
# Supporting Information, or a PLOS file number (journal.pone.0105501.s001). A title word
# such as "Supplement" or "Supplementation" never matches.
SUPP = re.compile(
    r"(?:^|[_.\d-])(?:supp(?:l(?:ement(?:ary|al)?)?)?|supporting[_-]?(?:info(?:rmation)?"
    r"|materials?|text|data)|mdar|moesm\d*|sapp|mmc\d+|(?-i:SI|si|SM|sm|ESM|esm))(?=$|[_.\d-])"
    r"|(?:^|\s)(?:suppl\.?|supplementa(?:ry|l)|supporting\s+(?:info(?:rmation)?|materials?"
    r"|text|data)|supplement\s+\d+|(?-i:SI|ESM))(?=$|[\s_.\d-])"
    r"|\.s\d{3,}$",
    re.IGNORECASE,
)
# Numbered figures and tables. A panel letter may follow the number (Fig. 1b, Figure 1(a)),
# a range may follow in mentions (Figs. 1-3), and PLOS numbers supplements first (S1 Fig).
FLOAT = re.compile(
    r"(?<![a-z])(?:(?P<prefix>extended[\s-]+data\s+|supplementa(?:ry|l)\s+)?"
    r"(?P<kind>fig(?:ure)?s?\.?|tables?)\s*(?P<s>s)?(?P<n>\d{1,4})"
    r"(?:[a-z](?![a-z])|\s?\([a-z](?:\s*[,–—-]\s*[a-z])*\))?"
    r"(?:\s*(?:[–—-]|to)\s*(?P=s)?(?P<to>\d{1,4}))?"
    r"|s(?P<sn>\d{1,4})\s+(?P<skind>fig(?:ure)?\.?|table))"
    r"(?=$|[\s.,:;|)\]]|[a-z](?![a-z]))",
    re.IGNORECASE,
)
# Headings that are not evidence of an article body behind a paywall.
NON_BODY = re.compile(
    r"^(?:abstract|summary|significance|author summary|editors?'?s?'? summary|teaser"
    r"|structured abstract|one[- ]sentence summary|keywords?|references?|bibliography"
    r"|acknowledge?ments?)\b",
    re.IGNORECASE,
)


def normalize(value):
    value = (
        unquote(DOI_PREFIX.sub("", value.strip())).lower()
        if isinstance(value, str)
        else ""
    )
    if not DOI.fullmatch(value) or ".." in value or "//" in value:
        raise ValueError("Provide one DOI or doi.org link")
    return value


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def valid_pairs(items):
    return isinstance(items, list) and all(
        isinstance(p, list) and len(p) == 2 and all(isinstance(v, str) for v in p)
        for p in items
    )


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
    retracted: bool = False
    retraction_source: str = ""
    # pdftotext output reached its size cap, so later pages are missing.
    truncated: bool = False
    # Local inputs that produced this edition (parser version, title, file stamps).
    stamp: list = field(default_factory=list)

    @property
    def revision(self):
        """Content hash of everything a caller can cite from this edition."""
        canon = [
            self.doi,
            self.title,
            self.source,
            self.version,
            self.identity,
            self.access,
            self.retracted,
            self.retraction_source,
            self.truncated,
            self.sections,
            self.supplements,
        ]
        return hashlib.sha256(canonical_json(canon).encode()).hexdigest()

    def record(self):
        return asdict(self)

    @classmethod
    def load(cls, data):
        """Read a cache record, ignoring legacy keys. Raise ValueError or TypeError if malformed."""
        names = {f.name for f in fields(cls)}
        doc = cls(
            **{
                k: v
                for k, v in (data if isinstance(data, dict) else {}).items()
                if k in names
            }
        )
        if (
            not all(isinstance(v, str) for v in (doc.doi, doc.title, doc.source))
            or not valid_pairs(doc.sections)
            or not isinstance(doc.supplements, list)
            or not all(isinstance(s, dict) for s in doc.supplements)
            or not isinstance(doc.truncated, bool)
        ):
            raise ValueError("Invalid cache record")
        return doc


def clean(text):
    return " ".join(text.split())


def clean_paragraphs(text):
    """Collapse line wraps inside a paragraph and keep blank lines between paragraphs."""
    paragraphs = (clean(p) for p in re.split(r"\n[ \t\r\v]*\n", text))
    return "\n\n".join(p for p in paragraphs if p)


def folded(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKD", text).casefold())


def non_body(heading):
    return bool(NON_BODY.match(heading.strip().replace("’", "'").replace("‘", "'")))


def body_chars(sections):
    """Characters of prose outside abstracts, references and float captions."""
    return sum(
        len(text)
        for heading, text in sections
        if not non_body(heading) and not figure_label(heading)
    )


def substantial(sections, minimum=1600):
    return body_chars(sections) >= minimum


def _float_names(match):
    """Canonical labels for one match: several for a range such as Figs. 1-3."""
    if match["sn"]:
        kind = "Table" if match["skind"].lower() == "table" else "Figure"
        return [f"Supplementary {kind} {int(match['sn'])}"]
    kind = "Table" if match["kind"].lower().startswith("table") else "Figure"
    prefix = (match["prefix"] or "").lower()
    if prefix.startswith("extended"):
        prefix = "Extended Data "
    elif prefix or match["s"]:
        prefix = "Supplementary "
    first = int(match["n"])
    last = int(match["to"]) if match["to"] else first
    if not first < last <= first + 20:
        last = first
    return [f"{prefix}{kind} {n}" for n in range(first, last + 1)]


def figure_label(text, whole=False):
    """Canonical 'Figure N', 'Extended Data Figure N', 'Supplementary Table N' or None.

    The label must open the text. With whole=True nothing but punctuation may follow.
    """
    text = text.strip()
    match = FLOAT.match(text)
    if not match or match["to"] or (whole and text[match.end() :].strip(" .:")):
        return None
    return _float_names(match)[0]


def figure_mentions(text):
    return {name for m in FLOAT.finditer(text) for name in _float_names(m)}


def _clean_caption(text):
    text = text.replace("Full size image", "")
    text = re.sub(r"(?:\s+Source data)+\s*$", "", text, flags=re.IGNORECASE)
    return clean(text)


def _nature_supplements(doi, soup):
    supplements = {}
    for node in soup.select("section[data-title]"):
        if node["data-title"].lower() in (
            "supplementary information",
            "supplementary material",
        ):
            for a in node.select("a[href]"):
                if supplement_origin(doi, a["href"]) == "nature":
                    rec = {
                        "label": clean(a.get_text(" ", strip=True))[:150],
                        "url": a["href"],
                    }
                    if name := file_name(rec):
                        rec["file"] = name
                    supplements[a["href"]] = rec
    return list(supplements.values())


def nature(doi, data):
    s = BeautifulSoup(data, "lxml")
    tag = s.select_one('meta[name="citation_doi"]')
    title = s.select_one('meta[name="citation_title"]')
    if not tag or not title or tag.get("content", "").lower() != doi:
        return None
    if "preview of subscription content" in s.get_text(" ", strip=True).lower():
        return None
    sections = []
    for node in s.select("section[data-title]"):
        label = node["data-title"]
        if label.lower() in {
            "references",
            "acknowledgements",
            "author information",
            "ethics declarations",
            "additional information",
            "supplementary information",
            "supplementary material",
            "rights and permissions",
            "about this article",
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
    # Topical articles, reviews and perspectives use free headings. Require prose instead.
    if not substantial(sections):
        return None
    seen = set()
    for fig in s.select("figure"):
        cap = fig.select_one("figcaption")
        label = figure_label(cap.get_text(" ", strip=True)) if cap else None
        if label and label not in seen:
            seen.add(label)
            sections.append([label, _clean_caption(fig.get_text(" ", strip=True))])
    for item in s.select('[data-test="supp-item"]'):
        head = item.select_one("h3")
        label = figure_label(head.get_text(" ", strip=True)) if head else None
        if label and label.startswith("Extended Data") and label not in seen:
            seen.add(label)
            sections.append([label, _clean_caption(item.get_text(" ", strip=True))])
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
        _nature_supplements(doi, s),
        "HUJI" if granted else "publisher",
    )


def nature_preview(doi, data):
    """Extract publicly visible metadata, Extended Data captions, and supplement links
    from a Nature page whose full body is paywalled or non-article (e.g. Journal Club).
    Never claims a verified body; only surfaces what Nature serves publicly."""
    s = BeautifulSoup(data, "lxml")
    tag = s.select_one('meta[name="citation_doi"]')
    title = s.select_one('meta[name="citation_title"]')
    if not tag or not title or tag.get("content", "").lower() != doi:
        return None
    art_type = ""
    if tmeta := s.select_one('meta[name="citation_article_type"]'):
        art_type = clean(tmeta.get("content", ""))
    if not art_type:
        for li in s.select("li.c-article-identifiers__item"):
            label_text = clean(li.get_text(" ", strip=True))
            if label_text and not label_text.lower().startswith("published:"):
                art_type = label_text
                break
    if not art_type and (tmeta := s.select_one('meta[name="dc.type"]')):
        art_type = clean(tmeta.get("content", ""))
    paywalled = "preview of subscription content" in s.get_text(
        " ", strip=True
    ).lower() or bool(s.select_one('[data-test="access-options"]'))
    abstract = ""
    if abs_sec := s.select_one('section[data-title="Abstract"]'):
        paras = [clean(p.get_text(" ", strip=True)) for p in abs_sec.select("p")]
        abstract = "\n".join(p for p in paras if p)[:1800]
    extended = []
    seen = set()
    for item in s.select('[data-test="supp-item"]'):
        head = item.select_one("h3")
        label = figure_label(head.get_text(" ", strip=True)) if head else None
        if label and label.startswith("Extended Data") and label not in seen:
            seen.add(label)
            extended.append([label, _clean_caption(item.get_text(" ", strip=True))])
    return {
        "title": clean(title["content"])[:240],
        "article_type": art_type,
        "paywalled": paywalled,
        "abstract": abstract,
        "extended_data": extended,
        "supplements": _nature_supplements(doi, s),
    }


def _local(node):
    tag = node.tag if isinstance(node.tag, str) else ""
    return tag.rsplit("}", 1)[-1]


# Elements whose text is a separate block. Their neighbours must not run together.
BLOCKS = {
    "p", "title", "label", "caption", "list-item", "tr", "td", "th", "disp-formula",
    "term", "def", "attrib", "fn", "table-wrap-foot", "sec", "boxed-text",
}  # fmt: skip
FLOATS = {
    "fig",
    "fig-group",
    "table-wrap",
    "table-wrap-group",
    "supplementary-material",
}
PROSE = {
    "p", "list", "def-list", "disp-formula", "disp-quote", "statement",
    "verse-group", "preformat", "speech",
}  # fmt: skip
NESTED = {"sec": "Section", "boxed-text": "Box", "app": "Appendix", "app-group": ""}
# Body sections that summarize or describe the article rather than report it. They stay
# readable but never show that a body is present, titled or not.
NOT_PROSE = {
    "abstract": "Abstract",
    "summary": "Summary",
    "significance": "Significance",
    "author-summary": "Author Summary",
    "teaser": "Teaser",
    "data-availability": "Data availability",
}


def txt(node, skip=FLOATS):
    """Text of a JATS element with block separators. Floats nested in prose are skipped."""
    if node is None:
        return ""
    parts = []

    def visit(n):
        tag = _local(n)
        if n is not node and tag in skip:
            return
        if tag in BLOCKS:
            parts.append(" ")
        parts.append(n.text or "")
        for child in n:
            visit(child)
            parts.append(child.tail or "")
        if tag in BLOCKS:
            parts.append(" ")

    visit(node)
    return clean("".join(parts))


def jats(doi, data):
    root = fromstring(data)
    if _local(root) == "pmc-articleset":
        articles = [c for c in root if _local(c) == "article"]
        root = next(
            (
                a
                for a in articles
                if (
                    a.findtext("./front/article-meta/article-id[@pub-id-type='doi']")
                    or ""
                )
                .strip()
                .lower()
                == doi
            ),
            articles[0] if articles else None,
        )
        if root is None:
            return None
    meta = root.find("./front/article-meta")
    body = root.find("body")
    if (
        meta is None
        or body is None
        or (meta.findtext("article-id[@pub-id-type='doi']") or "").strip().lower()
        != doi
    ):
        return None

    def child(node, name):
        return next((c for c in node if _local(c) == name), None)

    title = txt(meta.find("title-group/article-title"))
    sections = []
    for abstract in meta.findall("abstract"):
        kind = (abstract.get("abstract-type") or "").lower()
        if kind in ("graphical", "teaser", "toc"):
            continue
        label = txt(child(abstract, "title")) or {
            "significance": "Significance",
            "author-summary": "Author Summary",
            "summary": "Summary",
            "editor-summary": "Editor's Summary",
        }.get(kind, "Abstract")
        text = "\n".join(
            filter(
                None, (txt(c) for c in abstract if _local(c) not in ("title", "label"))
            )
        )
        if text:
            sections.append([label, text])
    abstracts = len(sections)

    # Sections whose prose does not count as article body.
    summaries = set()

    # Visit prose once, preserving hierarchy for nested methods, boxes and appendices.
    def walk(node, path, prose=True, counts=True):
        lines = []

        def flush():
            if lines:
                if not counts:
                    summaries.add(len(sections))
                sections.append([path or "Body", "\n".join(lines)])
                lines.clear()

        for c in node:
            tag = _local(c)
            if tag in PROSE and prose:
                if line := txt(c):
                    lines.append(line)
            elif tag in NESTED:
                flush()
                kind = (c.get("sec-type") or "").strip().lower()
                label = txt(child(c, "title")) or NOT_PROSE.get(kind) or NESTED[tag]
                walk(
                    c,
                    (f"{path} / {label}" if path else label) if label else path,
                    counts=counts and kind not in NOT_PROSE,
                )
        flush()

    walk(body, "")
    # Abstracts can carry any heading (Background, Editor's Summary). Only prose in <body>
    # shows that the article is here: back matter (data, acknowledgements) never does.
    if not title or not substantial(
        [s for i, s in enumerate(sections) if i >= abstracts and i not in summaries]
    ):
        return None
    back = root.find("back")
    if back is not None:
        walk(back, "", prose=False)
    seen = set()
    for node in root.iter():
        tag = _local(node)
        if tag not in ("fig", "table-wrap"):
            continue
        raw = txt(child(node, "label"))
        label = figure_label(raw, whole=True) or raw or tag.title().replace("-", " ")
        parts = [txt(child(node, "caption"))]
        if tag == "table-wrap":
            parts += [txt(child(node, "table")), txt(child(node, "table-wrap-foot"))]
        text = "\n".join(filter(None, parts))
        if text and (label, text) not in seen:
            seen.add((label, text))
            sections.append([label, text])
    files = {}
    for node in list(root.iter("supplementary-material")) + list(
        root.iter("inline-supplementary-material")
    ):
        for sub in node.iter():
            name = sub.get("{http://www.w3.org/1999/xlink}href")
            if name and "/" not in name and "?" not in name:
                files[name] = {
                    "file": name,
                    "label": (txt(child(node, "label")) or txt(child(node, "caption")))[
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


ELSEVIER_FLOATS = {"figure", "table", "floats"}


def elsevier(doi, data):
    """Parse an Elsevier Article Retrieval API XML response (full-text-retrieval-response)."""
    root = fromstring(data)
    core = next((n for n in root if _local(n) == "coredata"), None)
    if core is None:
        return None
    found_doi = ""
    for node in core.iter():
        if _local(node) == "doi" and (node.text or "").strip():
            found_doi = node.text.strip().lower()
            break
    if found_doi != doi:
        return None
    title = ""
    for node in core:
        if _local(node) == "title" and txt(node):
            title = txt(node)
            break
    original = next((n for n in root if _local(n) == "originalText"), None)
    if original is None:
        return None

    sections = []
    # Abstract from coredata description or ce:abstract.
    abs_text = ""
    for node in original.iter():
        if _local(node) == "abstract":
            paras = [
                txt(p, skip=ELSEVIER_FLOATS)
                for p in node.iter()
                if _local(p) in ("simple-para", "para")
            ]
            abs_text = "\n".join(filter(None, paras))
            if abs_text:
                break
    if not abs_text:
        for node in core:
            if _local(node) == "description" and txt(node):
                abs_text = txt(node)
                break
    if abs_text:
        sections.append(["Abstract", abs_text])

    # Walk body sections (ce:sections / ce:section).
    body_sections = []
    body_node = next((n for n in original.iter() if _local(n) == "body"), None)
    if body_node is not None:

        def walk(node, path):
            lines = []

            def flush():
                if lines:
                    body_sections.append([path or "Body", "\n".join(lines)])
                    lines.clear()

            for c in node:
                tag = _local(c)
                if tag in ("para", "simple-para"):
                    if line := txt(c, skip=ELSEVIER_FLOATS):
                        lines.append(line)
                elif tag == "sections":
                    flush()
                    walk(c, path)
                elif tag == "section":
                    flush()
                    st = next((x for x in c if _local(x) == "section-title"), None)
                    label = txt(st) or "Section"
                    walk(c, f"{path} / {label}" if path else label)
            flush()

        walk(body_node, "")

    if not title or not substantial(body_sections):
        return None
    sections.extend(body_sections)

    seen = set()
    for node in original.iter():
        tag = _local(node)
        if tag not in ("figure", "table"):
            continue
        lbl = next((x for x in node if _local(x) == "label"), None)
        cap = next((x for x in node if _local(x) == "caption"), None)
        raw = txt(lbl)
        label = figure_label(raw, whole=True) or raw or tag.title()
        parts = [txt(cap, skip=set())]
        if tag == "table":
            tgroup = next((x for x in node.iter() if _local(x) == "tgroup"), None)
            if tgroup is not None:
                parts.append(txt(tgroup, skip=set()))
        text = "\n".join(filter(None, parts))
        if text and (label, text) not in seen:
            seen.add((label, text))
            sections.append([label, text])

    return Document(
        doi,
        title,
        "elsevier",
        "published",
        sections,
        [],
        access="Elsevier API",
    )


def pdftotext(source, *, limit=LIMITS["pdf_text"], timeout=30):
    """Pages of a PDF given as bytes or a path. Output is capped at limit bytes."""
    data = source if isinstance(source, bytes) else None
    args = ["pdftotext", "-enc", "UTF-8"]
    args += ["-", "-"] if data is not None else [str(Path(source).resolve()), "-"]
    expired = threading.Event()
    with subprocess.Popen(
        args,
        stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:

        def stop():
            expired.set()
            proc.kill()

        def feed():
            try:
                proc.stdin.write(data)
            except OSError:
                pass  # pdftotext stopped reading. Its exit status decides the result.
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        timer = threading.Timer(timeout, stop)
        timer.start()
        try:
            if data is not None:
                threading.Thread(target=feed, daemon=True).start()
            out = proc.stdout.read(limit)
            truncated = bool(proc.stdout.read(1))
            if truncated:
                proc.kill()
            code = proc.wait()
        finally:
            timer.cancel()
    if expired.is_set():
        raise subprocess.TimeoutExpired(args, timeout)
    if code and not truncated:
        raise subprocess.CalledProcessError(code, args)
    if truncated:
        out = complete_utf8(out)
    pages = Pages(out.decode("utf-8", errors="replace").split("\f"))
    pages.truncated = truncated
    return pages


class Pages(list):
    """pdftotext pages. truncated is True when output reached the size cap."""

    truncated = False


def complete_utf8(data):
    """Drop a multi-byte character cut off at the end of data."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte < 0x80:
            return data
        if byte >= 0xC0:  # Lead byte: keep it only with all its continuation bytes.
            size = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data if back >= size else data[:-back]
    return data


COVER = re.compile(
    r"^(?:electronic )?(?:supplementary|supporting|supplemental)\s+"
    r"(?:information|materials?|appendix|data)",
    re.IGNORECASE,
)


# A heading line that starts the reference list. Identifiers after it are citations.
REFERENCES = re.compile(
    r"^[ \t]*(?:references?(?:\s+and\s+notes)?|bibliography|literature\s+cited"
    r"|works\s+cited|references\s+cited)[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# Notices that name another article's title: a title after one never identifies the PDF.
NOTICE = tuple(
    folded(p)
    for p in (
        "Correction to",
        "Correction",
        "Erratum",
        "Corrigendum",
        "Author Correction",
        "Publisher Correction",
        "Retraction Note",
        "Retraction",
        "Expression of Concern",
        "Original article",
        "Letter to the editor",
        "Matters Arising",
        "Comment on",
        "Reply to",
        "Response to",
    )
)
# Document-level notice headers in the opening lines of a page (reject even without a
# known title, unless the requested title itself starts with such a notice).
NOTICE_HEAD = re.compile(
    r"^[ \t]*(?:author\s+correction|publisher\s+correction|correction(?:\s+to)?|"
    r"erratum|corrigendum|retraction(?:\s+note)?|expression\s+of\s+concern|"
    r"letter\s+to\s+the\s+editor|matters\s+arising|comment\s+on|"
    r"reply\s+to|response\s+to)(?:\s*[:.\-\n]|\b)",
    re.IGNORECASE | re.MULTILINE,
)
# Citation phrases immediately preceding a DOI that refer to another article.
CITED_DOI = re.compile(
    r"(?:original\s+article|retracted\s+article|correction\s+to|"
    r"comment\s+on|reply\s+to|response\s+to|following\s+study)\s*:?\s*"
    r"(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)?$",
    re.IGNORECASE,
)
CLOSERS = {")": "(", "]": "[", ">": "<"}
# Paths that publishers append to the article's own DOI. HighWire supplement links (PNAS:
# doi:10.1073/pnas.123/-/DCSupplemental) and component DOIs of the same article (eLife
# 10.7554/eLife.123.001, PLOS 10.1371/journal.pone.123.g001) never name another work.
OWN_PATH = re.compile(r"/-(?:/dc[a-z0-9]*)?$")
COMPONENT = {
    "10.7554/": re.compile(r"\.\d{3}"),
    "10.1371/": re.compile(r"\.[gstv]\d{3}"),
}


def own_doi(doi, token):
    """Whether a printed DOI token is the requested DOI or one of its own components."""
    token = OWN_PATH.sub("", token)
    if token == doi:
        return True
    rule = next((r for p, r in COMPONENT.items() if doi.startswith(p)), None)
    return bool(rule and token.startswith(doi) and rule.fullmatch(token[len(doi) :]))


def trim(token):
    """A printed DOI without trailing sentence punctuation or unmatched closing brackets."""
    while token:
        last = token[-1]
        if last in ".,;:" or (
            last in CLOSERS and token.count(CLOSERS[last]) < token.count(last)
        ):
            token = token[:-1]
        else:
            break
    return token


# The start of the next line, after a DOI broken at a line end.
WRAP = re.compile(
    r"[ \t\u00ad\u200b]*\r?\n[ \t]*([a-z0-9._;()/:+<>\[\]-]+)", re.IGNORECASE
)
# A normal sentence-opening Title-Case word after a period (e.g. "Introduction", "We").
# Everything else wrapped after a trailing period (digits, mixed case like Part2 or 2024A,
# all caps, lower case, or punctuation) is treated as a DOI continuation suffix.
PROSE_WORD = re.compile(r"[A-Z][a-z]+")


def _continue_wrapped(doi, raw, rest):
    """Whether a line-wrapped token continues a DOI rather than starting new prose."""
    if doi.startswith(raw) and raw != doi:
        return True
    if raw[-1] in ":/-+_;(":
        return True
    if raw[-1] == ".":
        return not PROSE_WORD.fullmatch(rest)
    return False


def printed_dois(doi, text):
    """(requested DOI printed, set of other complete DOIs printed), lower case.

    Every DOI is taken whole: 10.1038/abc:part2, 10.1038/abc(2) and 10.1038/abc.2024 are DOIs
    of their own, and so is 10.1038/ab followed by a space. Line-wrapped prefixes and
    continuation suffixes (such as D:\\npart2 or D.\\n2024) are joined before trimming.
    """
    found, others = False, set()
    for m in DOI.finditer(text):
        raw = m.group().lower()
        token = trim(raw)
        if (rest := WRAP.match(text, m.end())) and _continue_wrapped(doi, raw, rest[1]):
            token = trim(raw + rest[1].lower())
        if own_doi(doi, token):
            # A component DOI or a DOI explicitly attributed to an original/cited article
            # does not identify this PDF as the requested work.
            prefix = clean(text[max(0, m.start() - 80) : m.start()])
            if CITED_DOI.search(prefix):
                others.add(token)
                continue
            found = found or OWN_PATH.sub("", token) == doi
        else:
            others.add(token)
    return found, others


def before_references(page):
    """Page text before a reference-list heading, and whether such a heading was found."""
    m = REFERENCES.search(page)
    return (page[: m.start()], True) if m else (page, False)


def titled(wanted, page, limit=2000):
    """Whether folded title wanted opens within limit folded characters of page, and no
    occurrence follows a correction, erratum, retraction or comment notice."""
    text, head = folded(page), len(folded(page[:limit]))
    hit = False
    at = text.find(wanted)
    while at >= 0:
        if text[:at].endswith(NOTICE):
            return False
        hit = hit or at + len(wanted) <= head
        at = text.find(wanted, at + 1)
    return hit


def pdf_identity(doi, title, pages, title_only="indexed title only"):
    """How the opening pages identify this DOI, or None.

    Text from a References or Bibliography heading on is ignored. Page 1 must print no DOI
    other than this one, complete: any other DOI there is a conflict, whatever else matches.
    Page 2 counts only when page 1 prints no DOI and no reference list, as behind a
    repository cover sheet, and then under the same rule. Correction, erratum, retraction
    and letter-to-the-editor notices are rejected unless the requested title opens with one.
    """
    raw_first = pages[0] if pages else ""
    if COVER.search(clean(raw_first)[:250]):
        return None
    allow_notice = bool(title and NOTICE_HEAD.match(clean(title)))
    first, cut = before_references(raw_first)
    if not allow_notice and NOTICE_HEAD.search(first[:500]):
        return None
    found, others = printed_dois(doi, first)
    if others:
        return None
    second = ""
    if not found and not cut and len(pages) > 1:
        raw_second = before_references(pages[1])[0]
        if not allow_notice and NOTICE_HEAD.search(raw_second[:500]):
            return None
        second = raw_second
        found, others = printed_dois(doi, second)
        if others:
            second, found = "", False
    first, second = clean(first), clean(second)
    wanted = folded(title or "")
    if found and not wanted:
        return "opening-page DOI"
    if found and any(titled(wanted, p, len(p) + 1) for p in (first, second) if p):
        return "opening-page DOI and title"
    # Older PDFs can predate DOIs. Require a long exact title near the top of a page.
    if len(wanted) >= 30 and any(titled(wanted, p) for p in (first, second) if p):
        return title_only
    return None


def pdf_document(
    doi, title, pages, *, source, version, title_only="indexed title only"
):
    identity = pdf_identity(doi, title, pages, title_only)
    if not identity:
        return None
    sections = [
        [f"Page {i}", text]
        for i, page in enumerate(pages, 1)
        if (text := clean_paragraphs(page))
    ]
    chars = body_chars(sections)
    # A one-page letter is acceptable when its DOI is printed on it.
    if not sections or not (chars >= 1600 or (chars >= 600 and "DOI" in identity)):
        return None
    if len(sections) == 1 and chars < 1600 and "DOI" not in identity:
        return None
    return Document(
        doi,
        title,
        source,
        version,
        sections,
        identity=identity,
        truncated=getattr(pages, "truncated", False),
    )


def read_pdf(doi, title, path):
    """A local main PDF. Indexed supplements are listed from the index, never embedded."""
    path = Path(path)
    if SUPP.search(path.stem) or path.stat().st_size > LIMITS["local_pdf"]:
        return None
    preprint = doi.startswith(("10.1101/", "10.64898/"))
    return pdf_document(
        doi,
        title,
        pdftotext(path),
        source="local",
        version="preprint" if preprint else "local copy",
    )
