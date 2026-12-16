"""Fixed destinations. No browser cookies or arbitrary URLs from tool callers."""

import json
import os
import re
from functools import lru_cache
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

import requests
from bs4 import BeautifulSoup
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .documents import jats, nature, normalize, pmc_article, publisher_pdf


def publisher(doi):
    if (
        not re.fullmatch(
            r"(?:10\.\d{4}/[a-z0-9][a-z0-9._()-]{0,219}|10\.1093/[a-z0-9-]{1,40}/[a-z0-9][a-z0-9._-]{0,159})",
            doi,
        )
        or ".." in doi
    ):
        return "https://doi.org/" + quote(doi, safe="/")
    if doi.startswith("10.1093/"):
        return (
            "https://academic.oup.com/"
            + doi.split("/")[1].split(".")[0]
            + "/article-lookup/doi/"
            + doi
        )

    for prefix, base in [
        ("10.1007/", "https://link.springer.com/article/10.1007/"),
        ("10.1002/", "https://onlinelibrary.wiley.com/doi/10.1002/"),
        ("10.1111/", "https://onlinelibrary.wiley.com/doi/10.1111/"),
        ("10.1128/", "https://journals.asm.org/doi/10.1128/"),
        ("10.1038/", "https://www.nature.com/articles/"),
        ("10.1073/", "https://www.pnas.org/doi/10.1073/"),
        ("10.1126/", "https://www.science.org/doi/10.1126/"),
    ]:
        if doi.startswith(prefix):
            return base + doi[len(prefix) :]
    return "https://doi.org/" + quote(doi, safe="/")


def browser_supported(doi):
    return not publisher(doi).startswith("https://doi.org/") or bool(
        re.fullmatch(r"10\.(?:1109|1016)/[a-z0-9][a-z0-9._()-]{0,219}", doi)
        and ".." not in doi
    )


def huji_link(doi):
    return "https://go.openathens.net/redirector/huji.ac.il?url=" + quote(
        publisher(doi), safe=""
    )


class Unavailable(Exception):
    pass


def download(url, params=None, limit=8_000_000):
    start = monotonic()
    with requests.Session() as s:
        s.trust_env = False

        def redirect(r, *args, **kwargs):
            if not r.is_redirect:
                return
            dest = urlsplit(urljoin(r.url, r.headers["Location"]))
            source = urlsplit(url)
            allowed = {
                "www.nature.com": {"www.nature.com", "idp.nature.com"},
                "link.springer.com": {"link.springer.com", "idp.springer.com"},
            }.get(source.netloc, set())
            if (
                dest.scheme != "https"
                or dest.netloc not in allowed
                or (dest.netloc == "idp.springer.com" and dest.path != "/authorize")
                or (
                    dest.netloc == "link.springer.com"
                    and dest.path.lower() != source.path.lower()
                )
                or monotonic() - start > 12
            ):
                raise Unavailable("redirect")

        s.hooks["response"] = [redirect]
        s.max_redirects = 4
        with s.get(
            url,
            params=params,
            timeout=(3, 7),
            allow_redirects=True,
            stream=True,
            headers={
                "User-Agent": "paper-access/0.4 (https://github.com/hrappeport-HUJI/paper-access)"
            },
        ) as r:
            if r.status_code != 200:
                raise Unavailable(f"http_{r.status_code}")
            data = bytearray()
            for block in r.iter_content(65536):
                data.extend(block)
                if len(data) > limit or monotonic() - start > 15:
                    raise Unavailable("limit")
            return bytes(data)


def campus(doi):
    url = publisher(doi)
    if url.startswith("https://link.springer.com/"):
        raw = download(url)
        soup = BeautifulSoup(raw, "lxml")
        meta = {n["name"]: n["content"] for n in soup.select("meta[name][content]")}
        if meta.get("citation_doi", "").lower() != doi:
            return None
        pdf = meta.get("citation_pdf_url", "")
        if (
            pdf.lower() == "https://link.springer.com/content/pdf/" + doi + ".pdf"
            and not soup.select_one(".c-pdf-download__restricted")
            and "preview of subscription content"
            not in soup.get_text(" ", strip=True).lower()
        ):
            result = publisher_pdf(
                doi, meta.get("citation_title", ""), download(pdf, limit=16_000_000)
            )
            if result:
                return result
        return nature(doi, raw)
    if not url.startswith("https://www.nature.com/"):
        return None
    return nature(doi, download(url))


BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"


def pmc_cloud(doi, pmcid):
    """Use the newest available version from NLM and pair media with that exact version."""
    listing = fromstring(
        download(BUCKET, {"list-type": "2", "prefix": pmcid + ".", "delimiter": "/"})
    )
    versions = [
        int(v.text.split(".")[1].rstrip("/"))
        for v in listing.findall("{*}CommonPrefixes/{*}Prefix")
        if re.fullmatch(pmcid + r"\.\d+/", v.text or "")
    ]
    if not versions:
        return None
    key = f"{pmcid}.{max(versions)}"
    base = f"{BUCKET}{key}/{key}"
    meta = json.loads(download(base + ".json"))
    if meta.get("is_retracted"):
        raise Unavailable("retracted")
    if (meta.get("doi") or "").lower() != doi:
        raise Unavailable("doi_mismatch")
    doc = jats(doi, download(base + ".xml"))
    if not doc:
        return None
    doc.source = "NLM PMC " + key
    if meta.get("is_manuscript"):
        doc.version = "author manuscript"
    elif doc.version != "preprint" and meta.get("is_pmc_openaccess"):
        doc.version = "published"
    urls = {urlsplit(u).path for u in meta.get("media_urls", [])}
    for item in doc.supplements:
        name = item["file"]
        if f"/{key}/{name}" in urls and re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
            item["url"] = f"{BUCKET}{key}/{name}"
    return doc


def open_text(doi):
    record, _error = attempt(openalex, doi)
    if record:
        if record.get("is_retracted"):
            raise Unavailable("retracted")
        pmc = (record.get("ids") or {}).get("pmcid") or ""
        m = re.search(r"/(?:PMC)?([0-9]+)/?$", pmc)
        if m:
            pmcid = "PMC" + m[1]
            doc, error = attempt(lambda key: pmc_cloud(doi, key), pmcid)
            if error in ("retracted", "doi_mismatch"):
                raise Unavailable(error)
            if doc:
                return doc
            doc, error = attempt(
                lambda url: pmc_article(doi, pmcid, download(url)),
                "https://pmc.ncbi.nlm.nih.gov/articles/" + pmcid + "/",
            )
            if doc:
                return doc
            if error == "http_429":
                raise Unavailable(error)
        elif not record.get("open_access", {}).get("is_oa"):
            return None
    return europe_pmc(doi)


def europe_pmc(doi):
    base = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
    result = json.loads(
        download(base + "search?query=DOI:" + quote(doi, safe="/") + "&format=json")
    )
    for item in result["resultList"]["result"]:
        pmcid = item.get("pmcid", "")
        if item.get("doi", "").lower() == doi and re.fullmatch(r"PMC\d+", pmcid):
            try:
                doc = pmc_cloud(doi, pmcid)
            except (requests.RequestException, Unavailable) as e:
                if str(e) in ("retracted", "doi_mismatch"):
                    raise
                doc = None
            if not doc and item.get("isOpenAccess") == "Y":
                doc = jats(doi, download(base + pmcid + "/fullTextXML"))
            if doc:
                return doc
    return None


@lru_cache(maxsize=64)
def openalex(doi):
    result = json.loads(
        download(
            "https://api.openalex.org/works/https://doi.org/" + quote(doi, safe="/")
        )
    )
    if normalize(result.get("doi", "")) != doi:
        raise Unavailable("doi_mismatch")
    return {
        k: result.get(k) for k in ("locations", "ids", "open_access", "is_retracted")
    }


def unpaywall(doi):
    email = os.environ.get("PAPER_ACCESS_UNPAYWALL_EMAIL", "").strip()
    if not email or "@" not in email:
        return []
    record = json.loads(
        download(
            "https://api.unpaywall.org/v2/" + quote(doi, safe="/"), {"email": email}
        )
    )
    if normalize(record.get("doi", "")) != doi:
        return []
    return record.get("oa_locations") or []


def scholarly_locations(doi):
    """Ask for article and author-copy links. Do not fetch arbitrary destinations."""
    fields = "externalIds,openAccessPdf"
    record = json.loads(
        download(
            "https://api.semanticscholar.org/graph/v1/paper/DOI:"
            + quote(doi, safe="/"),
            {"fields": fields},
        )
    )
    ids = record.get("externalIds") or {}
    if str(ids.get("DOI", "")).lower() != doi:
        return []
    locations = []
    if re.fullmatch(r"[0-9]{4}\.[0-9]{4,5}(?:v\d+)?", str(ids.get("ArXiv", ""))):
        locations.append(
            {
                "is_oa": True,
                "version": "preprint",
                "pdf_url": "https://arxiv.org/pdf/" + ids["ArXiv"],
            }
        )
    pdf = record.get("openAccessPdf") or {}
    if pdf.get("status") in {"GREEN", "GOLD", "HYBRID", "BRONZE"}:
        locations.append(
            {"is_oa": True, "version": "unverified", "pdf_url": pdf.get("url")}
        )
    return locations


def alternatives(doi, *, extended=False):
    """Return discovery leads only. Never fetch a URL supplied by a remote index."""
    record, error = attempt(openalex, doi)
    if (record or {}).get("is_retracted") or error == "doi_mismatch":
        return []
    extra, _ = attempt(unpaywall, doi)
    links = {}
    more, _ = attempt(scholarly_locations, doi) if extended else ([], None)
    for loc in [
        *(more or []),
        *((record or {}).get("locations") or []),
        *(extra or []),
    ]:
        if not isinstance(loc, dict):
            continue
        version = loc.get("version") or "unknown"
        source = loc.get("source") or {}
        for key in (
            "pdf_url",
            "url_for_pdf",
            "landing_page_url",
            "url_for_landing_page",
            "url",
        ):
            url = loc.get(key)
            if (
                not isinstance(url, str)
                or len(url) > 350
                or not re.fullmatch(
                    r"https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}/[A-Za-z0-9_./()+%:~-]+", url
                )
                or ".." in url
            ):
                continue
            host = urlsplit(url).hostname
            if host in {"doi.org", "pubmed.ncbi.nlm.nih.gov"}:
                continue
            if (
                not loc.get("is_oa")
                and not loc.get("host_type")
                and (not isinstance(source, dict) or source.get("type") != "repository")
            ):
                continue
            links[url] = {"url": url, "version": str(version)[:40]}
    return list(links.values())[:5]


def attempt(fn, doi):
    try:
        return fn(doi), None
    except Unavailable as e:
        return None, str(e)
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        ParseError,
        DefusedXmlException,
    ):
        return None, "unavailable"
