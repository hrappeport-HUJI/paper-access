"""Tests for the official Elsevier Article Retrieval API (10.1016/) route and XML parser."""

from paper_access import routes
from paper_access.documents import elsevier
from paper_access.library import Store, slot_of
from paper_access.service import get

DOI = "10.1016/j.cell.2020.01.021"
PROSE = "Deep learning discovered halicin as a broad-spectrum antibiotic. " * 40


def make_xml(doi=DOI, *, include_body=True):
    body = (
        f"""
        <body xmlns="http://www.elsevier.com/xml/ja/dtd"
              xmlns:ce="http://www.elsevier.com/xml/common/dtd">
          <ce:sections>
            <ce:section>
              <ce:section-title>Results</ce:section-title>
              <ce:para>{PROSE}</ce:para>
              <ce:section>
                <ce:section-title>Halicin activity</ce:section-title>
                <ce:para>MIC measurements across resistant E. coli panels.</ce:para>
              </ce:section>
            </ce:section>
            <ce:section>
              <ce:section-title>Methods</ce:section-title>
              <ce:para>Strains were grown overnight at 37 C in LB medium.</ce:para>
            </ce:section>
          </ce:sections>
          <ce:floats>
            <ce:figure>
              <ce:label>Figure 1</ce:label>
              <ce:caption><ce:simple-para>Growth inhibition curves.</ce:simple-para></ce:caption>
            </ce:figure>
            <ce:table>
              <ce:label>Table 1</ce:label>
              <ce:caption><ce:simple-para>MIC panel summary.</ce:simple-para></ce:caption>
            </ce:table>
          </ce:floats>
        </body>
        """
        if include_body
        else ""
    )
    return f"""<full-text-retrieval-response xmlns="http://www.elsevier.com/xml/svapi/article/dtd"
        xmlns:dc="http://purl.org/dc/elements/1.1/"
        xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"
        xmlns:ce="http://www.elsevier.com/xml/common/dtd">
      <coredata>
        <prism:doi>{doi}</prism:doi>
        <dc:title>A Deep Learning Approach to Antibiotic Discovery</dc:title>
        <dc:description>Summary of halicin discovery.</dc:description>
      </coredata>
      <originalText>
        <xocs:doc xmlns:xocs="http://www.elsevier.com/xml/xocs/dtd">
          <xocs:serial-item>
            <article>
              <head>
                <ce:abstract><ce:abstract-sec><ce:simple-para>Abstract prose here.</ce:simple-para></ce:abstract-sec></ce:abstract>
              </head>
              {body}
            </article>
          </xocs:serial-item>
        </xocs:doc>
      </originalText>
    </full-text-retrieval-response>""".encode()


def test_elsevier_parses_sections_figures_tables():
    doc = elsevier(DOI, make_xml())
    assert doc is not None
    assert doc.source == "elsevier" and slot_of(doc.source) == "campus"
    assert doc.access == "Elsevier API" and doc.version == "published"
    headings = [k for k, _ in doc.sections]
    assert "Abstract" in headings
    assert "Results" in headings
    assert "Results / Halicin activity" in headings
    assert "Methods" in headings
    assert "Figure 1" in headings
    assert "Table 1" in headings


def test_elsevier_rejects_unentitled_abstract_only_and_doi_mismatch():
    assert elsevier(DOI, make_xml(include_body=False)) is None
    assert elsevier(DOI, make_xml(doi="10.1016/j.cell.2020.01.999")) is None


def test_campus_route_uses_elsevier_api_when_key_set(tmp_path, monkeypatch):
    seen = {}

    def fake_download(url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers") or {}
        return make_xml()

    monkeypatch.setenv("ELSEVIER_API_KEY", "test-key-123")
    monkeypatch.setenv("ELSEVIER_INSTTOKEN", "inst-456")
    monkeypatch.setattr(routes, "download", fake_download)
    store = Store(tmp_path)
    res = get(store, DOI, "Methods", budget=400, route="auto")
    assert res["status"] == "body" and res["source"] == "elsevier"
    assert "Strains were grown" in res["text"]
    assert seen["url"] == f"https://api.elsevier.com/content/article/doi/{DOI}"
    assert seen["headers"]["X-ELS-APIKey"] == "test-key-123"
    assert seen["headers"]["X-ELS-Insttoken"] == "inst-456"
    assert seen["headers"]["Accept"] == "text/xml"


def test_campus_route_skips_elsevier_without_api_key(monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    assert routes.campus(DOI) is None
