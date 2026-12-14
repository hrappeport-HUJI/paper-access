"""Fixed destinations. No browser cookies or arbitrary URLs from tool callers."""

import json
import re
from functools import lru_cache
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

import requests
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from .documents import jats, nature, normalize


def publisher(doi):
    for prefix, base in [
        ("10.1038/", "https://www.nature.com/articles/"),
        ("10.1073/", "https://www.pnas.org/doi/10.1073/"),
        ("10.1126/", "https://www.science.org/doi/10.1126/"),
    ]:
        if doi.startswith(prefix) and re.fullmatch(r"[\w.-]+", doi[len(prefix) :]):
            return base + doi[len(prefix) :]
    return "https://doi.org/" + quote(doi, safe="/")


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
            if (
                urlsplit(url).hostname != "www.nature.com"
                or dest.scheme != "https"
                or dest.netloc not in {"www.nature.com", "idp.nature.com"}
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
                "User-Agent": "paper-access/0.1 (https://github.com/hrappeport-HUJI/paper-access)"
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
            doc = pmc_cloud(doi, "PMC" + m[1])
            if doc:
                return doc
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


def alternatives(doi):
    result = openalex(doi)
    links = []
    for loc in result.get("locations", []):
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
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        ParseError,
        DefusedXmlException,
    ):
        return None, "unavailable"
