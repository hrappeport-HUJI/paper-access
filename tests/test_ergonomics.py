"""Tests for supplement page addressing, public Nature preview, and fast cookie check."""

import sqlite3
import time

from paper_access import chrome, routes
from paper_access.documents import Document, nature, nature_preview
from paper_access.library import Store
from paper_access.service import get

DOI = "10.1038/s41586-026-99999-x"
PAYWALL_HTML = b"""<!doctype html><html><head>
<meta name="citation_doi" content="10.1038/s41586-026-99999-x">
<meta name="citation_title" content="Warming accelerates resistance in soils">
<meta name="citation_article_type" content="Journal Club">
<meta name="dc.type" content="BriefCommunication">
</head><body>
<ul class="c-article-identifiers">
  <li class="c-article-identifiers__item">Journal Club</li>
  <li class="c-article-identifiers__item">Published: 18 June 2025</li>
</ul>
<div data-test="access-options">This is a preview of subscription content</div>
<section data-title="Abstract"><p>Long-term warming increases antibiotic resistance genes.</p></section>
<div data-test="supp-item"><h3>Extended Data Fig. 2</h3><p>Effects of warming on ARG diversity across plots. Source data</p></div>
<section data-title="Supplementary information">
  <a href="https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-026-99999-x/MediaObjects/41586_2026_99999_MOESM1_ESM.pdf">Supplementary Information</a>
</section>
</body></html>"""


def test_nature_preview_surfaces_public_info_without_faking_body(tmp_path, monkeypatch):
    assert nature(DOI, PAYWALL_HTML) is None
    prev = nature_preview(DOI, PAYWALL_HTML)
    assert prev is not None
    assert prev["paywalled"] is True
    assert prev["article_type"] == "Journal Club"
    assert len(prev["extended_data"]) == 1
    assert not prev["extended_data"][0][1].endswith("Source data")
    assert len(prev["supplements"]) == 1
    assert prev["supplements"][0]["file"] == "41586_2026_99999_MOESM1_ESM.pdf"

    store = Store(tmp_path)
    monkeypatch.setattr(routes, "download", lambda url, **kw: PAYWALL_HTML)
    monkeypatch.setattr("paper_access.service.open_text", lambda *a, **kw: None)
    monkeypatch.setattr("paper_access.service.alternatives", lambda *a, **kw: [])
    monkeypatch.setattr(chrome, "available", lambda: False)

    ov = get(store, DOI, "overview", budget=800, route="auto")
    assert ov["status"] == "unresolved"
    assert ov["issues"]["campus"] == "paywall_preview"
    assert "paper-access login" in ov["access_notice"]
    assert ov["article_type"] == "Journal Club"
    assert "warming increases" in ov["public_abstract"].lower()
    assert ov["public_extended_data"] == ["Extended Data Figure 2"]
    assert ov["supplements_found"] == 1

    ed = get(store, DOI, "Extended Data Figure 2", budget=800, route="auto")
    assert ed["status"] == "unresolved"
    assert "ARG diversity" in ed["public_excerpt"]
    assert not ed["public_excerpt"].endswith("Source data")

    supps = get(store, DOI, "supplements", budget=800, route="auto")
    assert supps["items"][0]["file"] == "41586_2026_99999_MOESM1_ESM.pdf"
    assert "41586_2026_99999_MOESM1_ESM.pdf" in supps["items"][0]["url"]

    # Tight budget still succeeds by dropping optional fields including access_notice
    tight = get(store, DOI, "overview", budget=256, route="auto")
    assert tight["status"] == "unresolved"


def test_supplement_page_syntax_and_out_of_range_hint(tmp_path, monkeypatch):
    store = Store(tmp_path)
    pdf_path = tmp_path / "demo_sm.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 dummy supplement bytes")
    doi = "10.1126/science.demo123"
    store.save(
        Document(doi, "Demo", "local", "published", [["Page 1", "Body text." * 40]])
    )
    monkeypatch.setattr(
        store,
        "library",
        lambda: {
            doi: {
                "supplements": [{"file": "demo_sm.pdf"}],
                "supp_paths": {"demo_sm.pdf": str(pdf_path)},
            }
        },
    )
    monkeypatch.setattr(
        "paper_access.service.pdftotext",
        lambda raw, timeout=12: [
            "First page materials and methods.",
            "Second page strain concentrations 50 ug/ml.",
        ],
    )

    p2 = get(store, doi, "supplement 1 page 2", budget=600, route="offline")
    assert p2["status"] == "supplement_text"
    assert p2["supplement_pages"] == 2
    assert "50 ug/ml" in p2["text"]
    assert "First page" not in p2["text"]

    p1 = get(store, doi, "supplement:demo_sm.pdf page 1", budget=600, route="offline")
    assert p1["status"] == "supplement_text"
    assert "First page" in p1["text"]
    assert "50 ug/ml" not in p1["text"]

    oob = get(store, doi, "supplement 1 page 9", budget=600, route="offline")
    assert oob["status"] == "part_not_found"
    assert oob["reason"] == "page_not_found"
    assert "2 text page(s)" in oob["hint"]


def test_chrome_fast_cookie_check_skips_headless_when_expired(tmp_path, monkeypatch):
    store = Store(tmp_path)
    calls = []
    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(
        chrome,
        "_run_once",
        lambda *a, **kw: (calls.append(1), (None, "login_required"))[1],
    )

    # Uninitialized profile -> fast login_required without launching Chrome
    doc, err = chrome.capture(store, DOI, interactive=False)
    assert doc is None and err == "login_required" and calls == []

    # Expired HUJI cookie -> still skips launching Chrome
    db = store.root / "chrome-profile" / "Default" / "Cookies"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, expires_utc INTEGER)")
    con.execute("INSERT INTO cookies VALUES ('.idp.cc.huji.ac.il', 'SimpleSAML', 100)")
    con.commit()
    con.close()
    doc, err = chrome.capture(store, DOI, interactive=False)
    assert doc is None and err == "login_required" and calls == []

    # Unexpired HUJI cookie -> launches headless Chrome
    future_us = int((time.time() + 11_644_473_600 + 3600) * 1_000_000)
    con = sqlite3.connect(db)
    con.execute("UPDATE cookies SET expires_utc = ?", (future_us,))
    con.commit()
    con.close()
    doc, err = chrome.capture(store, DOI, interactive=False)
    assert doc is None and err == "login_required" and calls == [1]


def test_doctor_index_is_optional_for_fresh_scholar(tmp_path):
    from paper_access.cli import doctor

    report = doctor(Store(tmp_path))
    idx = report["checks"]["index"]
    assert idx["ok"] is True
    assert idx["configured"] is False
    assert idx["entries"] == 0
    assert "Optional" in idx["hint"]
    assert report["checks"]["chrome"]["cdp_opt_in"] is False
    assert report["checks"]["chrome"]["cdp_active"] is False


def test_session_cookie_ttl_is_14_days():
    assert chrome.SESSION_TTL_SECONDS == 14 * 24 * 3600


def test_cdp_opt_in_discovery_loopback_validation_and_fallback(tmp_path, monkeypatch):
    # Off by default
    monkeypatch.delenv("PAPER_ACCESS_CHROME_CDP", raising=False)
    assert chrome.cdp_enabled() is False
    assert chrome.cdp_endpoint() is None

    # Rejects non-loopback endpoints
    monkeypatch.setenv("PAPER_ACCESS_CHROME_CDP", "http://192.168.1.5:9222")
    monkeypatch.setattr(chrome, "_port_open", lambda host, port, timeout=0.3: True)
    assert chrome.cdp_endpoint() is None

    # Accepts explicit loopback URL when listening
    monkeypatch.setenv("PAPER_ACCESS_CHROME_CDP", "http://127.0.0.1:9222")
    assert chrome.cdp_endpoint() == "http://127.0.0.1:9222"

    # Auto-discovers DevToolsActivePort when set to 1
    fake_profile = tmp_path / "Google" / "Chrome"
    fake_profile.mkdir(parents=True)
    (fake_profile / "DevToolsActivePort").write_text(
        "9222\n/devtools/browser/test-token\n", encoding="utf-8"
    )
    monkeypatch.setenv("PAPER_ACCESS_CHROME_CDP", "1")
    monkeypatch.setattr(chrome, "_chrome_user_data_dirs", lambda: [fake_profile])
    assert chrome.cdp_endpoint() == "ws://127.0.0.1:9222/devtools/browser/test-token"

    # Returns None when port is not listening (Chrome closed / debugging off)
    monkeypatch.setattr(chrome, "_port_open", lambda host, port, timeout=0.3: False)
    assert chrome.cdp_endpoint() is None

    # When CDP is active and succeeds, isolated _run_once is not called (even with empty profile)
    store = Store(tmp_path / "pa")
    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "_port_open", lambda host, port, timeout=0.3: True)
    cdp_calls = []
    iso_calls = []
    fake_doc = Document(
        DOI, "Warming", "browser: www.nature.com", "published", [["Abstract", "ok"]]
    )
    monkeypatch.setattr(
        chrome,
        "_run_cdp",
        lambda s, ep, action, **kw: (cdp_calls.append(ep), (fake_doc, None))[1],
    )
    monkeypatch.setattr(
        chrome,
        "_run_once",
        lambda *a, **kw: (iso_calls.append(1), (None, "login_required"))[1],
    )
    doc, err = chrome.capture(store, DOI, interactive=False)
    assert doc is fake_doc and err is None
    assert cdp_calls == ["ws://127.0.0.1:9222/devtools/browser/test-token"]
    assert iso_calls == []

    # When CDP returns None (e.g. not signed in in everyday Chrome), falls back cleanly
    monkeypatch.setattr(
        chrome,
        "_run_cdp",
        lambda s, ep, action, **kw: (
            cdp_calls.append("miss"),
            (None, "login_required"),
        )[1],
    )
    doc, err = chrome.capture(store, DOI, interactive=False)
    assert doc is None and err == "login_required"
    assert (
        iso_calls == []
    )  # Empty isolated profile still fast-skips without launching Chrome


def test_jats_unwraps_pmc_articleset_and_rejects_restricted():
    from paper_access.documents import jats

    body = "Experimental methods and quantitative results for soil isolates. " * 40
    xml = (
        f'<?xml version="1.0"?><pmc-articleset><article article-type="research-article">'
        f"<front><article-meta>"
        f'<article-id pub-id-type="doi">{DOI}</article-id>'
        f'<article-id pub-id-type="pmcid">PMC7574746</article-id>'
        f"<title-group><article-title>Soil study</article-title></title-group>"
        f"</article-meta></front>"
        f"<body><sec><title>Results</title><p>{body}</p></sec></body>"
        f"</article></pmc-articleset>"
    ).encode()
    doc = jats(DOI, xml)
    assert doc is not None
    assert doc.title == "Soil study"
    assert any(h == "Results" for h, _ in doc.sections)

    # Publisher-restricted PMC article without <body> returns None
    restricted = (
        f"<pmc-articleset><article><front><article-meta>"
        f'<article-id pub-id-type="doi">{DOI}</article-id>'
        f"<title-group><article-title>Soil study</article-title></title-group>"
        f"</article-meta></front><!-- publisher disallows XML --></article></pmc-articleset>"
    ).encode()
    assert jats(DOI, restricted) is None

    # Error element or wrong DOI returns None
    err_xml = b'<pmc-articleset><error id="1">Not available</error></pmc-articleset>'
    assert jats(DOI, err_xml) is None
    assert jats("10.1038/other-doi", xml) is None


def test_open_text_uses_ncbi_pmc_when_s3_misses_or_europe_pmc_times_out(monkeypatch):
    import json

    body = "Detailed experimental protocol and statistical analysis for isolates. " * 40
    articleset = (
        f"<pmc-articleset><article><front><article-meta>"
        f'<article-id pub-id-type="doi">{DOI}</article-id>'
        f'<article-id pub-id-type="pmcid">PMC7574746</article-id>'
        f"<title-group><article-title>Soil study</article-title></title-group>"
        f"</article-meta></front>"
        f"<body><sec><title>Methods</title><p>{body}</p></sec></body>"
        f"</article></pmc-articleset>"
    ).encode()

    # 1. OpenAlex has PMCID, pmc_cloud misses -> pmc_eutils succeeds without hitting europe_pmc
    seen = []

    def fake_download(url, params=None, **kw):
        seen.append((url, params))
        if url == routes.PMC_EUTILS:
            return articleset
        if url == routes.PMC_IDCONV:
            return json.dumps(
                {"records": [{"doi": DOI, "pmcid": "PMC7574746"}]}
            ).encode()
        raise AssertionError(f"unexpected download: {url}")

    monkeypatch.setattr(routes, "download", fake_download)
    monkeypatch.setattr(routes, "pmc_cloud", lambda *a, **kw: None)
    monkeypatch.setattr(
        routes,
        "europe_pmc",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("europe_pmc not needed")),
    )
    monkeypatch.setattr(
        routes,
        "openalex",
        lambda doi: {
            "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/7574746"}
        },
    )
    doc = routes.open_text(DOI)
    assert doc is not None
    assert doc.source == "NCBI PMC PMC7574746"
    assert seen == [
        (routes.PMC_EUTILS, {"db": "pmc", "id": "PMC7574746", "retmode": "xml"})
    ]

    # 2. OpenAlex has no PMCID -> ncbi_pmc resolves via PMC_IDCONV and fetches via pmc_eutils
    seen.clear()
    monkeypatch.setattr(routes, "openalex", lambda doi: {"ids": {}})
    doc2 = routes.open_text(DOI)
    assert doc2 is not None
    assert doc2.source == "NCBI PMC PMC7574746"
    assert [u for u, _ in seen] == [routes.PMC_IDCONV, routes.PMC_EUTILS]
