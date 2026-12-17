"""Tests for daemon-free Chrome fallback lifecycle and session persistence."""

from paper_access import chrome
from paper_access.documents import Document
from paper_access.library import Store
from paper_access.service import get

DOI = "10.1038/demo123"
BODY = "Long bacterial genetics results with multiple paragraphs.\n" * 40


def test_chrome_headless_then_headed_fallback(tmp_path, monkeypatch):
    store = Store(tmp_path)
    calls = []

    def fake_run_once(st, action, *, headless, timeout_s):
        calls.append(headless)
        if headless:
            return None, "login_required"
        doc = Document(
            DOI, "Demo", "browser: www.nature.com", "published", [["Main", BODY]]
        )
        st.save(doc)
        return doc, None

    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "_run_once", fake_run_once)
    doc, err = chrome.capture(store, DOI, interactive=True)
    assert err is None and doc is not None and calls == [True, False]


def test_chrome_headless_only_never_opens_ui(tmp_path, monkeypatch):
    store = Store(tmp_path)
    calls = []

    def fake_run_once(st, action, *, headless, timeout_s):
        calls.append(headless)
        return None, "login_required"

    monkeypatch.setenv("PAPER_ACCESS_HEADLESS_ONLY", "1")
    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "_run_once", fake_run_once)
    doc, err = chrome.capture(store, DOI)
    assert doc is None and err == "login_required" and calls == [True]


def test_persist_session_cookies_upgrades_only_session_cookies():
    added = []

    class FakeContext:
        def cookies(self):
            return [
                {
                    "name": "sess",
                    "value": "v",
                    "domain": "idp.example",
                    "path": "/",
                    "expires": -1,
                },
                {
                    "name": "keep",
                    "value": "v",
                    "domain": "idp.example",
                    "path": "/",
                    "expires": 9999999999,
                },
            ]

        def add_cookies(self, items):
            added.extend(items)

    chrome._persist_session_cookies(FakeContext(), ttl=3600)
    assert len(added) == 1
    assert added[0]["name"] == "sess" and added[0]["expires"] > 0


def test_get_browser_uses_chrome_capture_when_available(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seen = []

    def fake_capture(st, doi, **kw):
        seen.append(kw.get("interactive"))
        doc = Document(
            doi, "Demo", "browser: www.nature.com", "published", [["Main", BODY]]
        )
        st.save(doc)
        return doc, None

    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "capture", fake_capture)
    res = get(store, DOI, "Main", budget=400, route="browser")
    assert res["status"] == "body" and res["source"] == "browser: www.nature.com"
    assert seen == [True]


def test_get_auto_keeps_chrome_strictly_headless(tmp_path, monkeypatch):
    store = Store(tmp_path)
    seen = []

    def fake_capture(st, doi, **kw):
        seen.append(kw.get("interactive"))
        return None, "login_required"

    monkeypatch.setattr(chrome, "available", lambda: True)
    monkeypatch.setattr(chrome, "capture", fake_capture)
    monkeypatch.setattr("paper_access.service.campus", lambda doi: None)
    monkeypatch.setattr("paper_access.service.open_text", lambda *a, **kw: None)
    monkeypatch.setattr("paper_access.service.alternatives", lambda *a, **kw: [])
    res = get(store, DOI, "Main", budget=400, route="auto")
    assert res["status"] == "unresolved" and seen == [False]
