"""Fixed destinations. No browser cookies or arbitrary URLs from tool callers."""

import json
import os
import re
import subprocess
from functools import lru_cache
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

import requests
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .documents import (
    elsevier,
    jats,
    nature,
    nature_preview,
    normalize,
    pdf_document,
    pdftotext,
)
from .publishers import (
    ELSEVIER_API,
    EUROPE_PMC,
    LIMITS,
    OPEN_PDF_HOSTS,
    PMC_BUCKET,
    PMC_EUTILS,
    PMC_IDCONV,
    PREPRINT_HOSTS,
    SAFE_FILE,
    article_url,
    publisher,
    redirect_hosts,
    validate_https_url,
)

ERRORS = (
    OSError,  # includes requests.RequestException
    subprocess.SubprocessError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    ParseError,
    DefusedXmlException,
)


DEFAULT_REDIRECTOR = "https://go.openathens.net/redirector/huji.ac.il?url="


def huji_link(doi):
    """Institutional redirector link for a DOI (configurable via PAPER_ACCESS_REDIRECTOR)."""
    base = os.getenv("PAPER_ACCESS_REDIRECTOR")
    if base is None:
        base = DEFAULT_REDIRECTOR
    if not base:
        return article_url(doi)
    return base + quote(article_url(doi), safe="")


class Unavailable(Exception):
    pass


def is_pdf(data):
    return b"%PDF-" in bytes(data[:1024])


def download(
    url,
    params=None,
    limit=LIMITS["response"],
    seconds=15,
    reject_pdf=False,
    headers=None,
):
    """The body of one https response. reject_pdf refuses a PDF served in place of XML,
    by its Content-Type or its first bytes, before reading the rest of it."""
    start = monotonic()
    allowed = redirect_hosts(urlsplit(url).hostname)
    if not validate_https_url(url, allowed):
        raise Unavailable("url")
    req_headers = {
        "User-Agent": "paper-access/0.2 (https://github.com/hrappeport-HUJI/paper-access)"
    }
    if headers:
        req_headers.update(headers)
    with requests.Session() as s:
        # Ignore proxy variables, but honour a custom certificate bundle.
        s.trust_env = False
        s.verify = os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("SSL_CERT_FILE") or True

        def redirect(r, *args, **kwargs):
            if not r.is_redirect:
                return
            dest = urljoin(r.url, r.headers["Location"])
            if not validate_https_url(dest, allowed) or monotonic() - start > 12:
                raise Unavailable("redirect")

        s.hooks["response"] = [redirect]
        s.max_redirects = 4
        with s.get(
            url,
            params=params,
            timeout=(3, 7),
            allow_redirects=True,
            stream=True,
            headers=req_headers,
        ) as r:
            if r.status_code != 200:
                raise Unavailable(f"http_{r.status_code}")
            kind = (r.headers.get("Content-Type") or "").lower()
            if reject_pdf and "pdf" in kind:
                raise Unavailable("pdf_not_xml")
            data = bytearray()
            for block in r.iter_content(65536):
                data.extend(block)
                if reject_pdf and len(data) - len(block) < 1024 and is_pdf(data):
                    raise Unavailable("pdf_not_xml")
                if len(data) > limit or monotonic() - start > seconds:
                    raise Unavailable("limit")
            return bytes(data)


def elsevier_api(doi):
    """Fetch full-text XML via the official Elsevier Article Retrieval API (needs ELSEVIER_API_KEY)."""
    key = (os.getenv("ELSEVIER_API_KEY") or "").strip()
    if not key or not doi.startswith("10.1016/"):
        return None
    headers = {"Accept": "text/xml", "X-ELS-APIKey": key}
    if token := (os.getenv("ELSEVIER_INSTTOKEN") or "").strip():
        headers["X-ELS-Insttoken"] = token
    raw = download(
        ELSEVIER_API + quote(doi, safe="/"),
        limit=LIMITS["xml"],
        reject_pdf=True,
        headers=headers,
    )
    return elsevier(doi, raw)


def campus(doi, notes=None):
    if doi.startswith("10.1016/"):
        return elsevier_api(doi)
    found = publisher(doi)
    if not found or not found[1]["campus"]:
        return None
    raw = download(article_url(doi))
    doc = nature(doi, raw)
    if doc:
        return doc
    if notes is not None and (prev := nature_preview(doi, raw)):
        notes["preview"] = prev
        if prev.get("paywalled"):
            notes["campus_reason"] = "paywall_preview"
    return None


def pmc_cloud(doi, pmcid, notes=None):
    """Use the newest available version from NLM and pair media with that exact version.

    A retraction is noted in notes even when no body can be extracted.
    """
    listing = fromstring(
        download(
            PMC_BUCKET, {"list-type": "2", "prefix": pmcid + ".", "delimiter": "/"}
        )
    )
    versions = [
        int(v.text.split(".")[1].rstrip("/"))
        for v in listing.findall("{*}CommonPrefixes/{*}Prefix")
        if re.fullmatch(pmcid + r"\.\d+/", v.text or "")
    ]
    if not versions:
        return None
    key = f"{pmcid}.{max(versions)}"
    base = f"{PMC_BUCKET}{key}/{key}"
    meta = json.loads(download(base + ".json"))
    if (meta.get("doi") or "").lower() != doi:
        raise Unavailable("doi_mismatch")
    if meta.get("is_retracted") and notes is not None:
        notes.setdefault("retraction_source", "NLM PMC")
    doc = jats(doi, download(base + ".xml", limit=LIMITS["xml"], reject_pdf=True))
    if not doc:
        return None
    doc.source = "NLM PMC " + key
    if meta.get("is_manuscript"):
        doc.version = "author manuscript"
    elif doc.version != "preprint" and meta.get("is_pmc_openaccess"):
        doc.version = "published"
    if meta.get("is_retracted"):
        doc.retracted, doc.retraction_source = True, "NLM PMC"
    urls = {urlsplit(u).path for u in meta.get("media_urls") or []}
    for item in doc.supplements:
        name = item["file"]
        if f"/{key}/{name}" in urls and SAFE_FILE.fullmatch(name):
            item["url"] = f"{PMC_BUCKET}{key}/{name}"
    return doc


def pmc_eutils(doi, pmcid):
    """Fetch JATS XML directly from NCBI E-utilities for a known PMCID."""
    if not re.fullmatch(r"PMC\d+", pmcid):
        return None
    doc = jats(
        doi,
        download(
            PMC_EUTILS,
            {"db": "pmc", "id": pmcid, "retmode": "xml"},
            limit=LIMITS["xml"],
            reject_pdf=True,
        ),
    )
    if doc:
        doc.source = "NCBI PMC " + pmcid
    return doc


def ncbi_pmc(doi, notes=None):
    """Resolve a PMCID via NCBI's ID Converter and fetch from NLM PMC / E-utilities."""
    result = json.loads(download(PMC_IDCONV, {"ids": doi, "format": "json"}))
    for rec in result.get("records") or []:
        pmcid = rec.get("pmcid") or ""
        if (rec.get("doi") or "").lower() == doi and re.fullmatch(r"PMC\d+", pmcid):
            doc = quietly(pmc_cloud, doi, pmcid, notes) or quietly(
                pmc_eutils, doi, pmcid
            )
            if doc:
                return doc
    return None


def quietly(fn, *args):
    """Run one fallback. Only a DOI mismatch stops the remaining fallbacks."""
    try:
        return fn(*args)
    except Unavailable as e:
        if str(e) == "doi_mismatch":
            raise
    except ERRORS:
        pass
    return None


def open_text(doi, *, allow_open_pdf=True, notes=None):
    """A repository copy. notes receives retraction_source whenever a source reports one,
    with or without a body. Batch review passes allow_open_pdf=False: it never downloads
    journal PDFs."""
    notes = {} if notes is None else notes
    record, error = attempt(lambda d: metadata(d, notes), doi)
    is_preprint = doi.startswith(("10.1101/", "10.64898/"))
    if error == "doi_mismatch" and not is_preprint:
        raise Unavailable(error)
    record = record or {}
    doc = None
    pmc = (record.get("ids") or {}).get("pmcid") or ""
    if m := re.search(r"(?:^|/)(?:PMC)?([0-9]+)/?$", pmc):
        pmcid = "PMC" + m[1]
        doc = quietly(pmc_cloud, doi, pmcid, notes) or quietly(pmc_eutils, doi, pmcid)
    else:
        doc = quietly(ncbi_pmc, doi, notes)
    # OpenAlex can miss open copies or merge published preprints, so check repositories directly.
    doc = doc or quietly(europe_pmc, doi, notes) or quietly(preprint, doi)
    if allow_open_pdf:
        doc = doc or quietly(open_pdf, doi, record)
    if not doc and error == "doi_mismatch":
        raise Unavailable(error)
    if doc and notes.get("retraction_source") and not doc.retracted:
        doc.retracted, doc.retraction_source = True, notes["retraction_source"]
    return doc


def europe_pmc(doi, notes=None):
    result = json.loads(
        download(EUROPE_PMC + "search", {"query": f'DOI:"{doi}"', "format": "json"})
    )
    for item in (result.get("resultList") or {}).get("result") or []:
        pmcid = item.get("pmcid") or ""
        if (item.get("doi") or "").lower() == doi and re.fullmatch(r"PMC\d+", pmcid):
            doc = quietly(pmc_cloud, doi, pmcid, notes)
            if not doc and item.get("isOpenAccess") == "Y":
                doc = quietly(
                    lambda p=pmcid: jats(
                        doi,
                        download(
                            EUROPE_PMC + p + "/fullTextXML",
                            limit=LIMITS["xml"],
                            reject_pdf=True,
                        ),
                    )
                )
            if not doc:
                doc = quietly(pmc_eutils, doi, pmcid)
            if doc:
                return doc
    return None


def preprint(doi):
    """bioRxiv and medRxiv publish JATS for each preprint version."""
    if not doi.startswith("10.1101/"):
        return None
    for server in ("biorxiv", "medrxiv"):
        # One server failing never stops the other.
        doc = quietly(preprint_server, doi, server)
        if doc:
            return doc
    return None


def preprint_server(doi, server):
    api = f"https://api.biorxiv.org/details/{server}/" + quote(doi, safe="/")
    data = json.loads(download(api))
    records = [
        r for r in data.get("collection") or [] if (r.get("doi") or "").lower() == doi
    ]
    if not records:
        return None
    latest = records[-1]
    url = latest.get("jatsxml") or ""
    if not validate_https_url(url, PREPRINT_HOSTS) or not jats_path(url):
        return None
    doc = jats(doi, download(url, limit=LIMITS["xml"], reject_pdf=True))
    if doc:
        doc.source = {"biorxiv": "bioRxiv", "medrxiv": "medRxiv"}[server]
        doc.version = f"preprint v{latest.get('version') or '?'}"
    return doc


def jats_path(url):
    """Whether a URL names an XML file: no query or fragment, a .xml or .jats path."""
    u = urlsplit(url)
    path = u.path.lower()
    return (
        not u.query
        and not u.fragment
        and not path.endswith(".pdf")
        and path.endswith((".xml", ".jats", "/xml"))
    )


VERSIONS = {
    "publishedVersion": "published",
    "acceptedVersion": "author manuscript",
    "submittedVersion": "preprint",
}


def open_pdf(doi, record):
    """An allowlisted open PDF. Its opening pages must print the DOI or the exact title."""
    loc = record.get("best_oa_location") or {}
    url = loc.get("pdf_url") or ""
    if not validate_https_url(url, OPEN_PDF_HOSTS) or len(url) > 1024:
        return None
    u = urlsplit(url)
    raw = download(url, limit=LIMITS["open_pdf"], seconds=40)
    if b"%PDF-" not in raw[:1024]:
        return None
    return pdf_document(
        doi,
        record.get("title") or "",
        pdftotext(raw),
        source="open PDF " + u.hostname.lower(),
        version=VERSIONS.get(loc.get("version"), "unknown"),
        title_only="OpenAlex title only",
    )


@lru_cache(maxsize=64)
def openalex(doi):
    result = json.loads(
        download(
            "https://api.openalex.org/works/https://doi.org/" + quote(doi, safe="/")
        )
    )
    if normalize(result.get("doi") or "") != doi:
        raise Unavailable("doi_mismatch")
    keys = (
        "locations",
        "ids",
        "open_access",
        "is_retracted",
        "best_oa_location",
        "title",
    )
    return {k: result.get(k) for k in keys}


def metadata(doi, notes):
    """Verified OpenAlex metadata. Every caller notes a retraction it reports."""
    record = openalex(doi)
    if record.get("is_retracted"):
        notes.setdefault("retraction_source", "OpenAlex")
    return record


def alternatives(doi, notes=None):
    """Open landing pages from OpenAlex. notes receives retraction_source, as in open_text."""
    links = []
    for loc in metadata(doi, {} if notes is None else notes).get("locations") or []:
        url = loc.get("landing_page_url") or ""
        if (
            loc.get("is_oa")
            and url.startswith("https://")
            and "?" not in url
            and len(url) < 350
        ):
            links.append({"url": url, "version": loc.get("version") or "unknown"})
    return links[:3]


def attempt(fn, doi):
    try:
        return fn(doi), None
    except Unavailable as e:
        return None, str(e)
    except ERRORS:
        return None, "unavailable"
