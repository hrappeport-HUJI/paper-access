"""Fixed destinations, supplement URL rules and size limits shared by every route."""

import re
from urllib.parse import quote, unquote, urlsplit

MB = 1_000_000
LIMITS = {
    "response": 8 * MB,  # HTML and JSON API responses
    "xml": 16 * MB,
    "supplement_pdf": 16 * MB,
    "open_pdf": 40 * MB,
    "local_pdf": 60 * MB,
    "capture": 2_800_000,  # UTF-8 bytes of a rendered browser capture
    "pdf_text": 4 * MB,  # pdftotext output kept per document
}

# One record per publisher that this tool reads directly or through the browser.
# supplement_path is a lower-case path prefix after percent-decoding.
PUBLISHERS = {
    "nature": {
        "prefix": "10.1038/",
        "article": "https://www.nature.com/articles/{suffix}",
        "hosts": {"www.nature.com", "idp.nature.com"},
        "campus": True,
        "supplement_hosts": {"static-content.springer.com", "media.springernature.com"},
        "supplement_path": "/esm/art:{doi}/",
        # Public CDN files can be fetched without a browser session.
        "supplement_source": "nature",
    },
    "pnas": {
        "prefix": "10.1073/",
        "article": "https://www.pnas.org/doi/{doi}",
        "hosts": {"www.pnas.org"},
        "campus": False,
        "supplement_hosts": {"www.pnas.org"},
        "supplement_path": "/doi/suppl/{doi}/suppl_file/",
        "supplement_source": "browser",
    },
    "science": {
        "prefix": "10.1126/",
        "article": "https://www.science.org/doi/{doi}",
        "hosts": {"www.science.org"},
        "campus": False,
        "supplement_hosts": {"www.science.org"},
        "supplement_path": "/doi/suppl/{doi}/suppl_file/",
        "supplement_source": "browser",
    },
}

PMC_BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"
PMC_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
PMC_IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
ELSEVIER_API = "https://api.elsevier.com/content/article/doi/"
PREPRINT_HOSTS = {"www.biorxiv.org", "www.medrxiv.org"}

# A request may only redirect within the provider group of its starting host.
PROVIDERS = {
    "nature": PUBLISHERS["nature"]["hosts"],
    "springer_files": PUBLISHERS["nature"]["supplement_hosts"],
    "openalex": {"api.openalex.org"},
    "arxiv": {"arxiv.org", "www.arxiv.org", "export.arxiv.org"},
    "zenodo": {"zenodo.org", "www.zenodo.org"},
    "plos": {"journals.plos.org"},
    "elife": {"elifesciences.org", "www.elifesciences.org", "cdn.elifesciences.org"},
    "europepmc": {"europepmc.org", "www.europepmc.org", "www.ebi.ac.uk"},
    "pmc": {
        "pmc.ncbi.nlm.nih.gov",
        "www.ncbi.nlm.nih.gov",
        "cdn.ncbi.nlm.nih.gov",
        "eutils.ncbi.nlm.nih.gov",
        "pmc-oa-opendata.s3.amazonaws.com",
    },
    "rxiv": {
        "biorxiv.org",
        "www.biorxiv.org",
        "medrxiv.org",
        "www.medrxiv.org",
        "api.biorxiv.org",
        "connect.biorxiv.org",
        "connect.medrxiv.org",
    },
    "tokenizer": {"openaipublic.blob.core.windows.net"},
    "elsevier": {"api.elsevier.com"},
}
REDIRECT_GROUPS = list(PROVIDERS.values())

# Open-access PDF hosts accepted from OpenAlex best_oa_location.pdf_url.
OPEN_PDF_HOSTS = (
    PROVIDERS["arxiv"]
    | PROVIDERS["zenodo"]
    | PROVIDERS["plos"]
    | PROVIDERS["elife"]
    | {"europepmc.org", "www.europepmc.org"}
    | {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}
    | {"biorxiv.org", "www.biorxiv.org", "medrxiv.org", "www.medrxiv.org"}
)

SAFE_FILE = re.compile(r"[A-Za-z0-9_.()+-]{1,200}")
SAFE_PATH = re.compile(r"/[A-Za-z0-9._:/()+-]+")


def publisher(doi):
    """The publisher record for a DOI, or None."""
    for name, pub in PUBLISHERS.items():
        suffix = doi[len(pub["prefix"]) :]
        if doi.startswith(pub["prefix"]) and re.fullmatch(r"[\w.-]+", suffix):
            return name, pub
    return None


def article_url(doi):
    if found := publisher(doi):
        pub = found[1]
        return pub["article"].format(doi=doi, suffix=doi[len(pub["prefix"]) :])
    return "https://doi.org/" + quote(doi, safe="/")


def redirect_hosts(host):
    """The starting host and the hosts of its provider group."""
    allowed = {host}
    for group in REDIRECT_GROUPS:
        if host in group:
            allowed |= group
    return allowed


def validate_https_url(url, allowed_hosts):
    """Whether url is a plain https URL on one of allowed_hosts: no port, not even an
    empty one (https://host:/), and no user info."""
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii():
        return False
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return False
    return (
        u.scheme == "https"
        and port is None
        and u.username is None
        and u.password is None
        and "@" not in u.netloc
        and ":" not in u.netloc
        and (u.hostname or "") in allowed_hosts
    )


def open_pdf_host(host):
    return (host or "").lower() in OPEN_PDF_HOSTS


def supplement_origin(doi, link):
    """Classify a supplement URL as 'nature', 'browser' or 'pmc', or None if unsafe."""
    if not isinstance(link, str) or len(link) > 1024 or not link.isascii():
        return None
    u = urlsplit(link)
    path = unquote(u.path)
    name = path.rsplit("/", 1)[-1]
    if (
        u.scheme != "https"
        or u.query
        or u.fragment
        or u.username
        or u.password
        or u.port
        or ".." in path
        or not SAFE_PATH.fullmatch(path)
        or not SAFE_FILE.fullmatch(name)
    ):
        return None
    if link.startswith(PMC_BUCKET) and re.fullmatch(r"/PMC\d+\.\d+/[^/]+", u.path):
        return "pmc"
    found = publisher(doi)
    if not found:
        return None
    pub = found[1]
    if u.hostname in pub["supplement_hosts"] and path.lower().startswith(
        pub["supplement_path"].format(doi=doi)
    ):
        return pub["supplement_source"]
    return None


def file_name(item):
    return item.get("file") or unquote(item.get("url", "")).rsplit("/", 1)[-1]
