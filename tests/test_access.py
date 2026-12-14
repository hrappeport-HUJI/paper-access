import asyncio
import json
import sys
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from paper_access import routes
from paper_access.documents import Document, jats, nature, normalize, read_pdf
from paper_access.library import Store, index_library, safe_write
from paper_access.service import count, encode, get, review

DOI = "10.1038/demo123"
TITLE = "A test of selective evidence retrieval over very long documents"
BODY = "Long αβγ results, with quoted text and multiple paragraphs.\n" * 85


@pytest.mark.parametrize(
    "invalid",
    [
        "https://127.0.0.1/a",
        "10.1038/../x",
        "10.1000/abc?key=xyz",
        "10.1038/%2e%2e",
        "10.1038/%0a",
        "10.1038//bad",
    ],
)
def test_doi_input(invalid):
    with pytest.raises(ValueError):
        normalize(invalid)


def test_nature():
    meta = f'<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="test">'
    abstract = f'<section data-title="Abstract"><p>{BODY}</p></section>'
    methods = f'<section data-title="Methods"><p>{BODY}</p></section>'
    supp = '<section data-title="Supplementary information"><a href="https://static-content.springer.com/esm/art%3A10.1038%2Fdemo123/foo.pdf">File</a><a href="https://example.org/a">external</a></section>'
    assert nature(DOI, meta + abstract) is None
    assert nature("10.1038/wrong", meta + methods) is None
    assert nature(DOI, meta + methods + "preview of subscription content") is None
    doc = nature(
        DOI,
        meta
        + abstract
        + methods
        + supp
        + "Full access to this article via Hebrew University",
    )
    assert doc.access == "HUJI" and len(doc.supplements) == 1 and len(doc.sections) == 1


def test_xml_nested_sections():
    xml = f"""<article><front><article-meta><article-id pub-id-type="doi">{DOI}</article-id>
    <title-group><article-title>{TITLE}</article-title></title-group></article-meta></front>
    <body><sec><title>Results</title><sec><title>First</title><p>{BODY}</p></sec></sec>
    <supplementary-material xmlns:xlink="http://www.w3.org/1999/xlink"><media xlink:href="data.pdf"/></supplementary-material></body></article>"""
    doc = jats(DOI, xml)
    assert doc.sections[0][0] == "Results / First"
    assert len(doc.sections) == 1 and doc.supplements[0]["file"] == "data.pdf"
    assert jats("10.1038/no", xml) is None


def test_pdf_identity(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    path.touch()

    def pdf(first):
        monkeypatch.setattr(
            "subprocess.run",
            lambda *a, **kw: SimpleNamespace(stdout=(first + "\f" + BODY).encode()),
        )
        return read_pdf(DOI, TITLE, path, [])

    assert not pdf("Different paper " + DOI)
    assert not pdf("Supplementary Information " + TITLE + DOI)
    assert pdf(TITLE).identity == "indexed title only"
    assert pdf(TITLE + " " + DOI).identity == "first-page DOI and title"


def test_supplement_only_and_traversal(tmp_path):
    folder = tmp_path / "Papers" / "Test"
    folder.mkdir(parents=True)
    (folder / "data.pdf").touch()
    index = tmp_path / "INDEX.md"
    index.write_text(
        f"| Test | Title | a | j | 2000 | [x](https://doi.org/{DOI}) | "
        + chr(96)
        + "data.pdf"
        + chr(96)
        + "; "
        + chr(96)
        + "../../INDEX.md"
        + chr(96)
        + " (supplement only) |"
    )
    row = index_library(index)[DOI]
    assert row["papers"] == [] and len(row["supplements"]) == 1
    store = Store(tmp_path)
    safe_write(store.index_path, {DOI: row})
    result = get(store, DOI, "supplements")
    assert result["status"] == "unresolved" and result["items"][0]["number"] == 1


def test_cache_budget_and_resume(tmp_path):
    store = Store(tmp_path)
    store.save(Document(DOI, TITLE, "nature", "published", [["Methods", BODY]]))
    offset = 0
    combined = ""
    while True:
        result = get(store, DOI, "Methods", budget=300, offset=offset)
        assert count(encode(result)) <= 300 and result["via"] == "cache"
        combined += result["text"]
        if "next_offset" not in result:
            break
        assert result["next_offset"] > offset
        offset = result["next_offset"]
    assert combined == "## Methods\n" + BODY
    assert get(store, DOI, "missing")["status"] == "part_not_found"


def test_missing_and_duplicate_do_not_trigger_network(tmp_path, monkeypatch):
    monkeypatch.setattr(
        routes, "download", lambda *a, **kw: pytest.fail("offline network call")
    )
    store = Store(tmp_path)
    result = review(store, [DOI, "https://doi.org/" + DOI.upper()])
    assert result["unique"] == 1 and result["bodies"] == 0
    assert get(store, DOI, route="offline")["status"] == "unresolved"
    with pytest.raises(ValueError):
        review(store, ["10.1000/" + str(i) for i in range(11)], online=True)


def test_latest_pmc_and_retraction(monkeypatch):
    def download(url, *args):
        if url == routes.BUCKET:
            return b"<L><CommonPrefixes><Prefix>PMC8.2/</Prefix></CommonPrefixes><CommonPrefixes><Prefix>PMC8.10/</Prefix></CommonPrefixes></L>"
        assert url.endswith("PMC8.10.json")
        return b'{"is_retracted":true}'

    monkeypatch.setattr(routes, "download", download)
    with pytest.raises(routes.Unavailable, match="retracted"):
        routes.pmc_cloud(DOI, "PMC8")


def test_real_mcp_protocol(tmp_path):
    async def run():
        store = Store(tmp_path)
        store.save(
            Document(
                DOI,
                TITLE,
                "local",
                "local copy",
                [["Page 1", BODY], ["Page 10", "wrong page"]],
            )
        )
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "paper_access.server"],
            env={"PAPER_ACCESS_HOME": str(tmp_path)},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert {t.name for t in (await client.list_tools()).tools} == {
                "review_papers",
                "get_paper",
            }
            for tool, args in [
                ("review_papers", {"dois": [DOI, DOI]}),
                (
                    "get_paper",
                    {"doi": DOI, "part": "Page 1", "route": "offline", "budget": 350},
                ),
            ]:
                result = await client.call_tool(tool, args)
                assert (
                    not result.isError
                    and len(result.content) == 1
                    and result.structuredContent is None
                )
                data = json.loads(result.content[0].text)
                if tool == "get_paper":
                    assert (
                        data["text"].startswith("## Page 1\nLong")
                        and count(result.content[0].text) <= 350
                    )
                else:
                    assert data["bodies"] == 1 and data["unique"] == 1

    asyncio.run(run())


def test_pdf_supplement_cached_and_separate(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(
        Document(
            DOI,
            TITLE,
            "NLM PMC",
            "published",
            [["Main", BODY]],
            [
                {"file": "extra.pdf", "url": routes.BUCKET + "PMC999.1/extra.pdf"},
                {"file": "movie.mov"},
            ],
        )
    )
    monkeypatch.setattr("paper_access.service.download", lambda *a, **kw: b"%PDF-test")
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: SimpleNamespace(stdout=b"Test caption\fAnother page"),
    )
    result = get(store, DOI, "supplement 1")
    assert (
        result["status"] == "supplement_text" and "Supplement page 2" in result["text"]
    )
    monkeypatch.setattr(
        "paper_access.service.download",
        lambda *a, **kw: pytest.fail("cache should win"),
    )
    assert get(store, DOI, "supplement 1", route="offline")["text"] == result["text"]
    assert get(store, DOI, "supplement 2")["status"] == "part_not_found"
    assert get(store, DOI, "full_text")["text"].startswith("## Main")


def test_figure_number_and_subpanels(tmp_path):
    html = f'<meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="test"><section data-title="Results"><p>{BODY}</p></section><figure><figcaption>Fig. 3 Example.</figcaption><p>Panel A</p></figure>'
    store = Store(tmp_path)
    store.save(nature(DOI, html))
    assert "Panel A" in get(store, DOI, "Figure 3")["text"]


def test_malformed_client_input(tmp_path):
    with pytest.raises(ValueError):
        get(Store(tmp_path), DOI, budget=0)
    with pytest.raises(ValueError):
        review(Store(tmp_path), [])
