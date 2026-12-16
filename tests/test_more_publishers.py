import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from paper_access import companion, routes
from paper_access.browser import article_url
from paper_access.documents import Document, jats, pmc_article, publisher_pdf
from paper_access.library import Store
from paper_access.service import compare_caption, get, read_supplement

DOI = "10.1007/test"
TITLE = "A deliberately long synthetic research title"
PROSE = "A synthetic paragraph with several observations. " * 50
CAPTION = "The observed distribution across all conditions tested in the experiment."


@pytest.mark.parametrize(
    "doi,landing",
    [
        ("10.1093/test/abc", "https://academic.oup.com/test/article/30/99/77"),
        ("10.1109/article", "https://ieeexplore.ieee.org/document/4567/"),
        ("10.1016/a", "https://www.sciencedirect.com/science/article/pii/S87654321"),
        ("10.1007/bf12", "https://link.springer.com/article/10.1007/BF12"),
        ("10.1002/demo", "https://onlinelibrary.wiley.com/doi/full/10.1002/demo"),
        ("10.1093/test.x", "https://academic.oup.com/test/article/25/2/35"),
        ("10.1128/demo", "https://journals.asm.org/doi/10.1128/demo"),
    ],
)
def test_strict_landing(doi, landing):
    assert routes.browser_supported(doi) and article_url(doi, landing)
    for unsafe in (
        landing + "?secret=yes",
        landing + "#x",
        landing.replace("https://", "http://"),
        landing.replace(".org/", ".org.evil/").replace(".com/", ".com.evil/"),
        "https://doi.org/" + doi,
    ):
        assert not article_url(doi, unsafe)


def test_article_pdf(monkeypatch, tmp_path):
    pdf = "https://link.springer.com/content/pdf/10.1007/Test.pdf"
    meta = f'<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="{TITLE}"><meta name="citation_pdf_url" content="{pdf}">'

    def download(url, **kwargs):
        if url == routes.publisher(DOI):
            return meta
        assert url == pdf
        return b"%PDF-fixture"

    monkeypatch.setattr(routes, "download", download)

    def fake_pdf(first):
        text = (
            first + "\n\f" + PROSE + "\nFig. 2. A different caption\nFig. 3 " + CAPTION
        )
        monkeypatch.setattr(
            "subprocess.run", lambda *a, **kw: SimpleNamespace(stdout=text.encode())
        )

    fake_pdf(TITLE + "\nDOI 10.1007/wrong")
    assert not publisher_pdf(DOI, TITLE, b"%PDF-fixture")
    fake_pdf(TITLE)
    result = get(
        Store(tmp_path), DOI, "Figure 2", route="campus", check_caption=CAPTION
    )
    assert result["caption_comparison"] == "prefix matches published Figure 3"
    assert "A different caption" in result["text"]
    meta += "<p>This is a preview of subscription content</p>"
    assert routes.campus(DOI) is None


def test_compare_requires_published_and_unique():
    doc = Document(DOI, TITLE, "local", "preprint", [["Figure 2", CAPTION]])
    assert compare_caption(doc, "Figure 2", CAPTION) == "unverified"
    doc.version = "published"
    assert (
        compare_caption(doc, "Figure 2", "Fig. 2. " + CAPTION) == "same caption prefix"
    )
    assert compare_caption(doc, "Figure 2", "short") == "unverified"
    doc.sections.append(["Fig. 4", CAPTION])
    assert compare_caption(doc, "Figure 2", CAPTION) == "unverified"


def test_pmc_floats_and_media():
    xml = f"""<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
      <article-id pub-id-type="doi">{DOI}</article-id><title-group><article-title>{TITLE}</article-title></title-group>
      </article-meta></front><body><p>{PROSE}<media xlink:href="file_MOESM1_ESM.pdf"/></p></body>
      <floats-group><fig><label>Fig. 2</label><caption>{CAPTION}</caption></fig></floats-group>
      <back><app-group><app><fig><label>Figure 3</label><caption>Other</caption></fig></app></app-group></back></article>"""
    doc = jats(DOI, xml)
    assert doc.sections[-2:] == [["Fig. 2", CAPTION], ["Figure 3", "Other"]]
    assert doc.supplements == [{"file": "file_MOESM1_ESM.pdf"}]


def test_pmc_html_doi_and_file_scope(tmp_path, monkeypatch):
    html = f"""<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="{TITLE}">
      <article><section class="main-article-body"><p>{PROSE}</p><figure>
      <h4 class="obj_head">Fig. 2.</h4><figcaption>{CAPTION}</figcaption></figure></section>
      <a href="/articles/instance/42/bin/supp.zip">zip</a><a href="/articles/instance/43/bin/other.zip">no</a>
      <a href="/articles/instance/42/bin/supp.pdf?private=1">no</a></article>"""
    assert not pmc_article("10.1007/wrong", "PMC42", html)
    doc = pmc_article(DOI, "PMC42", html)
    assert len(doc.supplements) == 1 and doc.sections[-1][1] == CAPTION
    store = Store(tmp_path)
    store.save(doc)
    monkeypatch.setattr(
        "paper_access.service.download",
        lambda *a, **kw: b"<title>Checking your browser</title>",
    )
    result = get(store, DOI, "supplement 1 page 2", budget=300)
    assert result["status"] == "part_not_found" and result["download"].endswith(
        "supp.zip"
    )
    assert "text" not in result


def test_zip_is_bounded_and_never_extracted(tmp_path, monkeypatch):
    store = Store(tmp_path)
    item = {
        "url": "https://pmc.ncbi.nlm.nih.gov/articles/instance/42/bin/files.zip",
        "file": "files.zip",
    }

    def archive(*files):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as bundle:
            for name in files:
                bundle.writestr(name, b"%PDF-test")
        return data.getvalue()

    def read(data):
        return read_supplement(store, DOI, item, {}, "offline", browser_pdf=data)

    assert not read(b"bad") and not read(archive("one.pdf", "two.pdf"))
    monkeypatch.setattr(
        "subprocess.run", lambda *a, **kw: SimpleNamespace(stdout=b"Cover\fEvidence")
    )
    assert read(archive("nested/supplement.pdf", "notes.txt"))[-1] == [
        "Supplement page 2",
        "Evidence",
    ]
    assert not (tmp_path / "nested").exists()


def test_discovery_leads_and_opt_in(monkeypatch):
    monkeypatch.setattr(
        routes,
        "openalex",
        lambda x: {
            "locations": [
                {
                    "is_oa": True,
                    "pdf_url": "https://arxiv.org/pdf/1000.0001",
                    "version": "submittedVersion",
                },
                {
                    "is_oa": True,
                    "landing_page_url": "https://unsafe.example/?key=secret",
                },
            ]
        },
    )
    monkeypatch.delenv("PAPER_ACCESS_UNPAYWALL_EMAIL", raising=False)

    def download(url, params):
        assert url.startswith("https://api.unpaywall.org/v2/") and params == {
            "email": "test@example.org"
        }
        return json.dumps(
            {
                "doi": DOI,
                "oa_locations": [
                    {
                        "host_type": "repository",
                        "url_for_pdf": "https://repo.example.org/file.pdf",
                    }
                ],
            }
        )

    monkeypatch.setattr(routes, "download", download)
    assert len(routes.alternatives(DOI)) == 1
    monkeypatch.setenv("PAPER_ACCESS_UNPAYWALL_EMAIL", "test@example.org")
    assert len(routes.alternatives(DOI)) == 2


def test_verification_queue(tmp_path, monkeypatch):
    state = companion.Recovery(Store(tmp_path))
    calls = []

    def exchange(job):
        calls.append(job)
        return {
            "state": "returned"
            if job.get("action") == "check"
            else "challenge"
            if job.get("replay")
            else "verification_pending",
            "id": job["id"],
        }

    monkeypatch.setattr(companion, "exchange", exchange)
    for doi in (DOI, DOI + "2", DOI):
        assert (
            state.handle(companion.job_for(state.store, doi, None))
            == "verification_pending"
        )
    assert len(calls) == 1
    state.advance()
    state.advance()
    state.advance()
    assert len(calls) == 3 and calls[-1]["replay"]
    assert state.silent_until == 0
    assert state.delay() is None


def test_sources_never_follow_opaque_links_or_open_chrome(monkeypatch, tmp_path):
    store = Store(tmp_path)
    calls = []

    def download(url, params):
        assert url.startswith("https://api.semanticscholar.org/")
        calls.append(url)
        return json.dumps(
            {
                "externalIds": {"DOI": DOI, "ArXiv": "2412.03456"},
                "openAccessPdf": {
                    "url": "https://lab.example.edu/preprint.pdf",
                    "status": "GREEN",
                },
            }
        )

    monkeypatch.setattr(routes, "download", download)
    monkeypatch.setattr(routes, "openalex", lambda d: {})
    monkeypatch.delenv("PAPER_ACCESS_UNPAYWALL_EMAIL", raising=False)
    monkeypatch.setattr(companion, "request", lambda *a: pytest.fail("Unexpected tab"))
    with pytest.raises(ValueError):
        get(store, DOI, "sources", route="offline")
    assert not calls
    result = get(store, DOI, "sources", budget=256)
    assert result["status"] == "leads_only" and "text" not in result
    assert [i["url"] for i in result["items"]] == [
        "https://arxiv.org/pdf/2412.03456",
        "https://lab.example.edu/preprint.pdf",
    ]
    assert len(calls) == 1 and not store.cached(DOI)
    assert not get(store, "10.1007/other", "sources")["items"]
