"""Minimal daemon-free Chrome acquisition via Playwright.

By default each call launches Chrome against an isolated persistent profile under
Store.root/chrome-profile (0o700), fetches the article or PDF, and closes Chrome cleanly.
No background daemon, no PID files, no Dock icon left behind, and no contact with the
user's everyday Chrome.

Flow:
1. Optional opt-in (`PAPER_ACCESS_CHROME_CDP=1`): if the user enabled Chrome's built-in
   `chrome://inspect/#remote-debugging`, attach to their running everyday Chrome over
   loopback CDP (zero-tab fetch for Nature; closes only the temporary tab it opens;
   never closes Chrome or alters its cookies). Falls back to the isolated profile if
   Chrome is closed or debugging is off.
2. Isolated profile (default): launch headless Chrome (100% invisible when the
   institutional session is warm). For Nature articles, try context.request.get() first
   (zero tabs).
3. If `route="browser"` is requested and a login form or challenge appears, reopen
   visibly once at the institutional link so the user can sign in, capture the article,
   persist session cookies inside Chrome's own encrypted profile (up to 14 days so PA
   never expires cookies earlier than the institution's server), and close Chrome cleanly.
"""

import base64
import hashlib
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from . import browser
from .documents import nature
from .publishers import LIMITS, SAFE_FILE, publisher
from .routes import huji_link

SCRIPT = Path(__file__).with_name("extract.js")
CHROME_MAC = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SESSION_TTL_SECONDS = 14 * 24 * 3600
LOGIN_HOST = re.compile(
    r"(?:^|\.)(?:openathens\.net|huji\.ac\.il|shibboleth|okta\.com|"
    r"microsoftonline\.com|duosecurity\.com|idp\.|login\.|sso\.|wayf\.)",
    re.IGNORECASE,
)
LOGIN_PATH = re.compile(
    r"/(?:login|signin|sso|saml|idp|auth|wayf|shibboleth)\b", re.IGNORECASE
)
CHALLENGE = re.compile(
    r"^(?:just a moment|attention required|verify you are human|access denied|checking your browser)",
    re.IGNORECASE,
)


def disabled():
    return os.getenv("PAPER_ACCESS_NO_BROWSER", "").lower() in ("1", "true", "yes")


def cdp_enabled():
    raw = (os.getenv("PAPER_ACCESS_CHROME_CDP") or "").strip().lower()
    return bool(raw) and raw not in ("0", "false", "no", "off")


def _chrome_user_data_dirs():
    home = Path.home()
    if sys.platform == "darwin":
        return [
            home / "Library/Application Support/Google/Chrome",
            home / "Library/Application Support/Chromium",
        ]
    if sys.platform == "win32":
        local = Path(os.getenv("LOCALAPPDATA") or (home / "AppData/Local"))
        return [local / "Google/Chrome/User Data"]
    return [
        home / ".config/google-chrome",
        home / ".config/chromium",
    ]


def _port_open(host, port, timeout=0.3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def cdp_endpoint():
    """Opt-in loopback CDP endpoint for a running everyday Chrome, or None.

    Enabled only when PAPER_ACCESS_CHROME_CDP is set to '1'/'true'/'yes'/'auto'
    (auto-discovers Chrome's DevToolsActivePort from chrome://inspect/#remote-debugging)
    or an explicit loopback URL (http:// or ws:// on 127.0.0.1 or localhost).
    """
    raw = (os.getenv("PAPER_ACCESS_CHROME_CDP") or "").strip()
    if not raw or raw.lower() in ("0", "false", "no", "off"):
        return None
    if raw.lower() in ("1", "true", "yes", "auto"):
        for root in _chrome_user_data_dirs():
            active = root / "DevToolsActivePort"
            try:
                lines = [
                    line.strip()
                    for line in active.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            except OSError:
                continue
            if (
                len(lines) >= 2
                and lines[0].isdigit()
                and lines[1].startswith("/devtools/")
            ):
                port = int(lines[0])
                if 1 <= port <= 65535 and _port_open("127.0.0.1", port):
                    return f"ws://127.0.0.1:{port}{lines[1]}"
        return None
    parsed = urlsplit(raw)
    if (
        parsed.scheme in ("http", "ws")
        and parsed.hostname in ("127.0.0.1", "localhost")
        and parsed.port
        and not parsed.username
        and not parsed.password
        and _port_open(parsed.hostname, parsed.port)
    ):
        return raw
    return None


def chrome_binary():
    if CHROME_MAC.is_file():
        return str(CHROME_MAC)
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
    ):
        if found := shutil.which(name):
            return found
    return None


def available():
    if disabled() or not (chrome_binary() or cdp_endpoint()):
        return False
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def interactive_allowed():
    if os.getenv("PAPER_ACCESS_HEADLESS_ONLY", "").lower() in ("1", "true", "yes"):
        return False
    if sys.platform in ("darwin", "win32"):
        return True
    return bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def _bare(url):
    return url.split("#", 1)[0].split("?", 1)[0]


def _needs_human(url, title):
    u = urlsplit(url or "")
    host = (u.hostname or "").lower()
    if CHALLENGE.match((title or "").strip()):
        return True
    return bool(LOGIN_HOST.search(host) or LOGIN_PATH.search(u.path or ""))


def _same_site(pdf_url, page_url):
    a = (urlsplit(pdf_url).hostname or "").lower().removeprefix("www.")
    b = (urlsplit(page_url).hostname or "").lower().removeprefix("www.")
    if not a or not b:
        return False
    if a == b or a.endswith("." + b) or b.endswith("." + a):
        return True
    return b in ("cell.com", "sciencedirect.com", "thelancet.com") and a.endswith(
        "sciencedirectassets.com"
    )


def _has_login_form(page):
    try:
        return bool(
            page.evaluate(
                """() => {
                    const el = document.querySelector(
                        'input[type="password"], input[name="password"], input[name="j_password"]'
                    );
                    return Boolean(el && el.getClientRects().length > 0);
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


def _eval_extract(page, params):
    source = SCRIPT.read_text(encoding="utf-8")
    try:
        return page.evaluate(f"({source})", params)
    except Exception:  # noqa: BLE001 - mid-navigation context destruction
        return {"state": "waiting"}


def _persist_session_cookies(context, ttl=SESSION_TTL_SECONDS):
    """Keep Chrome's own session cookies alive across launches without exporting them."""
    expiry = int(time.time()) + ttl
    upgraded = []
    with suppress(Exception):
        for cookie in context.cookies():
            if cookie.get("expires", 0) == -1:
                updated = {**cookie, "expires": expiry}
                upgraded.append(updated)
        if upgraded:
            context.add_cookies(upgraded)


def _try_zero_tab_nature(store, context, doi, start_url, article_url=None):
    """Fetch Nature HTML using Chrome's cookies without opening a publisher tab."""
    found = publisher(doi)
    if not (found and found[0] == "nature"):
        return None
    # Try direct article_url first when supplied (fast when Nature's own session cookies
    # are warm), then fall back to the institutional redirector.
    urls = [u for u in (article_url, start_url) if u]
    for url in dict.fromkeys(urls):
        with suppress(Exception):
            resp = context.request.get(url, timeout=20_000, max_redirects=10)
            if resp.status == 200 and browser.same_article(doi, _bare(resp.url)):
                doc = nature(doi, resp.body())
                if doc:
                    doc.source = "browser: www.nature.com"
                    store.save(doc)
                    return doc
    return None


def _read_html_capture(store, page, doi, article_url):
    first = _eval_extract(
        page, {"url": article_url, "doi": doi, "offset": 0, "mode": "html"}
    )
    if not isinstance(first, dict) or first.get("state") != "ready":
        return None, (first.get("state") if isinstance(first, dict) else "read_failed")
    expected_hash = first.get("hash", "")
    size = first.get("size", 0)
    chunks = [first.get("chunk", "")]
    received = len(chunks[0])
    while received < size:
        nxt = _eval_extract(
            page, {"url": article_url, "doi": doi, "offset": received, "mode": "html"}
        )
        if (
            not isinstance(nxt, dict)
            or nxt.get("state") != "ready"
            or nxt.get("hash") != expected_hash
            or nxt.get("size") != size
            or not nxt.get("chunk")
        ):
            return None, "inconsistent"
        chunks.append(nxt["chunk"])
        received += len(nxt["chunk"])
    raw = base64.b64decode("".join(chunks), validate=True)
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        return None, "inconsistent"
    return browser.ingest(store, doi, raw, expected_hash), None


def _download_pdf_bytes(
    context, page, pdf_url, selector=None, limit=LIMITS["open_pdf"]
):
    with suppress(Exception):
        resp = context.request.get(pdf_url, timeout=30_000, max_redirects=6)
        if resp.status == 200:
            body = resp.body()
            if len(body) <= limit and b"%PDF-" in body[:1024]:
                return body, resp.url, None
    if not selector or page is None:
        return None, "", "download_failed"
    try:
        with page.expect_download(timeout=30_000) as dl_info:
            page.locator(selector).first.click(timeout=5_000)
        dl = dl_info.value
        tmp = dl.path()
        if not tmp:
            return None, "", "download_failed"
        path = Path(tmp)
        if path.stat().st_size > limit:
            return None, dl.url or pdf_url, "too_large"
        body = path.read_bytes()
        if b"%PDF-" not in body[:1024]:
            return None, dl.url or pdf_url, "not_pdf"
        return body, dl.url or pdf_url, None
    except Exception:  # noqa: BLE001
        return None, "", "download_failed"


def _read_pdf_capture(store, context, page, doi):
    info = _eval_extract(
        page, {"url": page.url, "doi": doi, "offset": 0, "mode": "pdf"}
    )
    if not isinstance(info, dict):
        return None, "read_failed"
    if info.get("state") != "pdf":
        return None, info.get("state") or "no_pdf"
    pdf_url = str(info.get("pdf") or "")
    title = str(info.get("title") or "").strip()[:300]
    if not pdf_url.startswith("https://") or not _same_site(pdf_url, page.url):
        return None, "pdf_link_untrusted"
    selector = None
    with suppress(Exception):
        href = page.evaluate(
            """(want) => {
                const a = Array.from(document.querySelectorAll('a[href]'))
                  .find(el => el.href === want && el.getClientRects().length > 0);
                return a ? a.getAttribute('href') : null;
            }""",
            pdf_url,
        )
        if href:
            selector = f'a[href="{href}"]'
    body, final_url, err = _download_pdf_bytes(
        context, page, pdf_url, selector=selector, limit=LIMITS["open_pdf"]
    )
    if err or not body:
        return None, err or "download_failed"
    with tempfile.TemporaryDirectory(dir=store.root) as tmp:
        pdf_path = Path(tmp) / "article.pdf"
        pdf_path.write_bytes(body)
        try:
            return (
                browser.import_article_pdf(
                    store, doi, pdf_path, _bare(final_url or pdf_url), title=title
                ),
                None,
            )
        except ValueError:
            return None, "pdf_rejected"


def _run_cdp(store, endpoint, action, *, interactive, timeout_s):
    """Borrow the user's running everyday Chrome via opt-in loopback CDP.

    Never closes Chrome, never touches its cookies, and closes only the single
    temporary tab it opens (zero tabs for Nature zero-tab fetches).
    """
    if not endpoint:
        return None, None
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser_conn = p.chromium.connect_over_cdp(endpoint, timeout=5_000)
            opened = []

            try:
                if not browser_conn.contexts:
                    return None, "cdp_no_context"
                context = browser_conn.contexts[0]

                def get_page():
                    if not opened:
                        opened.append(context.new_page())
                    return opened[0]

                return action(
                    context,
                    get_page,
                    headless=not interactive,
                    timeout_s=timeout_s,
                )
            finally:
                for pg in opened:
                    with suppress(Exception):
                        pg.close()
                with suppress(Exception):
                    browser_conn.close()
    except Exception:  # noqa: BLE001 - Chrome closed, prompt denied, or CDP error
        return None, "cdp_unavailable"


def _run_once(store, action, *, headless, timeout_s):
    """Launch Chrome on the isolated profile, run action(context, get_page), persist
    session cookies on success, and close Chrome cleanly."""
    from playwright.sync_api import sync_playwright

    profile = store.root / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            channel="chrome",
            headless=headless,
            accept_downloads=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page_holder = []

            def get_page():
                if not page_holder:
                    page_holder.append(
                        context.pages[0] if context.pages else context.new_page()
                    )
                return page_holder[0]

            result, err = action(
                context, get_page, headless=headless, timeout_s=timeout_s
            )
            if result is not None:
                _persist_session_cookies(context)
            return result, err
        finally:
            with suppress(Exception):
                context.close()


def _with_fallback(store, doi, action, *, interactive, login_timeout):
    """Try opt-in everyday Chrome CDP first (when enabled & listening), then isolated
    profile headless, then isolated profile visible when interactive sign-in is allowed."""
    allow_ui = interactive_allowed() if interactive is None else bool(interactive)
    with store.chrome_lock():
        if endpoint := cdp_endpoint():
            res, _ = _run_cdp(
                store,
                endpoint,
                action,
                interactive=allow_ui,
                timeout_s=login_timeout if allow_ui else 22,
            )
            if res is not None:
                return res, None
        if interactive is False and not has_active_session(store):
            return None, "login_required"
        res, err = _run_once(store, action, headless=True, timeout_s=22)
        if res is not None:
            return res, None
        if err in ("login_required", "challenge", "timeout") and allow_ui:
            print(
                f"paper-access: Chrome opened for sign-in ({doi}). "
                "Sign in there; Chrome will close automatically once captured.",
                file=sys.stderr,
                flush=True,
            )
            res, err = _run_once(store, action, headless=False, timeout_s=login_timeout)
            if res is not None:
                return res, None
        return None, err or "browser_capture_failed"


def _wait_ready(page, *, headless, deadline):
    """Wait until page leaves redirects/login/challenge; returns (url, error_or_None)."""
    human_since = None
    while time.monotonic() < deadline:
        if page.is_closed():
            return "", "browser_closed"
        try:
            cur_url = page.url or ""
            cur_title = page.title() or ""
        except Exception:  # noqa: BLE001 - mid-navigation
            time.sleep(0.4)
            continue
        if not cur_url.startswith("https://"):
            time.sleep(0.4)
            continue
        if _needs_human(cur_url, cur_title):
            if headless:
                if _has_login_form(page):
                    return "", "login_required"
                now = time.monotonic()
                if human_since is None:
                    human_since = now
                elif now - human_since > 7.0:
                    kind = (
                        "challenge"
                        if CHALLENGE.match(cur_title.strip())
                        else "login_required"
                    )
                    return "", kind
            time.sleep(0.5)
            continue
        return cur_url, None
    return "", "timeout"


def login(store, *, timeout_s=180, target_doi="10.1038/nature22031"):
    """Open Chrome once at the institutional login redirector to warm the isolated profile.

    Closes Chrome automatically after landing on the publisher page and persists the
    session cookies inside Chrome's own encrypted profile for subsequent headless calls.
    """
    if not available():
        return {"status": "chrome_unavailable"}
    if not interactive_allowed():
        return {"status": "interactive_disabled"}
    doi, _, _ = browser.target(target_doi)
    start_url = huji_link(doi)

    def action(context, get_page, *, headless, timeout_s):
        page = get_page()
        with suppress(Exception):
            page.goto(start_url, wait_until="domcontentloaded", timeout=25_000)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            cur_url, err = _wait_ready(page, headless=False, deadline=deadline)
            if err:
                return None, err
            if browser.same_article(doi, _bare(cur_url)):
                return {"status": "logged_in", "url": _bare(cur_url)}, None
            time.sleep(0.5)
        return None, "timeout"

    with store.chrome_lock():
        print(
            "paper-access: sign in to your institution in Chrome. "
            "The window closes automatically once authenticated.",
            file=sys.stderr,
            flush=True,
        )
        res, err = _run_once(store, action, headless=False, timeout_s=timeout_s)
        return res if res is not None else {"status": err or "login_failed"}


AUTH_COOKIE_HOSTS = (
    "huji",
    "openathens",
    "nature.com",
    "springer",
    "science.org",
    "pnas.org",
    "sciencedirect",
    "elsevier",
    "cell.com",
)


def has_active_session(store):
    """Fast (~2 ms) read-only metadata check: does Chrome's profile hold any unexpired
    institutional/publisher cookie? Reads only host_key and expires_utc, never values."""
    db = store.root / "chrome-profile" / "Default" / "Cookies"
    if not db.is_file():
        return False
    now_us = int((time.time() + 11_644_473_600) * 1_000_000)
    clauses = " OR ".join("host_key LIKE ?" for _ in AUTH_COOKIE_HOSTS)
    params = [now_us, *[f"%{h}%" for h in AUTH_COOKIE_HOSTS]]
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
        try:
            row = con.execute(
                f"SELECT 1 FROM cookies WHERE expires_utc > ? AND ({clauses}) LIMIT 1",
                params,
            ).fetchone()
            return row is not None
        finally:
            con.close()
    except sqlite3.Error:
        return True


def capture(store, identifier, *, interactive=None, login_timeout=180, mode=None):
    """Acquire an article via opt-in Chrome CDP or isolated profile (headless first)."""
    if not available():
        return None, "chrome_unavailable"
    doi, article_url, default_mode = browser.target(identifier)
    capture_mode = mode if mode in ("html", "pdf") else default_mode
    start_url = huji_link(doi)

    def action(context, get_page, *, headless, timeout_s):
        if capture_mode == "html" and (
            doc := _try_zero_tab_nature(
                store, context, doi, start_url, article_url=article_url
            )
        ):
            return doc, None
        page = get_page()
        with suppress(Exception):
            page.goto(start_url, wait_until="domcontentloaded", timeout=25_000)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            cur_url, err = _wait_ready(page, headless=headless, deadline=deadline)
            if err:
                return None, err
            if capture_mode == "html" and browser.same_article(doi, _bare(cur_url)):
                receipt, err = _read_html_capture(store, page, doi, article_url)
                if receipt:
                    return store.cached(doi, "browser"), None
                if err == "waiting":
                    time.sleep(0.5)
                    continue
                if err == "no_body":
                    receipt, _ = _read_pdf_capture(store, context, page, doi)
                    if receipt:
                        return store.cached(doi, "browser"), None
                    if headless:
                        return None, "login_required"
                    time.sleep(0.5)
                    continue
                return None, err
            if capture_mode == "pdf":
                receipt, err = _read_pdf_capture(store, context, page, doi)
                if receipt:
                    return store.cached(doi, "browser"), None
                if err in ("waiting", "no_pdf"):
                    time.sleep(0.5)
                    continue
                if err == "download_failed" and headless:
                    return None, "login_required"
                return None, err
            time.sleep(0.5)
        return None, "timeout"

    return _with_fallback(
        store, doi, action, interactive=interactive, login_timeout=login_timeout
    )


def download_supplement(
    store, identifier, name, *, interactive=None, login_timeout=180
):
    """Download one approved browser supplement PDF via one clean Chrome run."""
    if not available():
        return None, "chrome_unavailable"
    doi, _, _ = browser.target(identifier)
    doc = store.cached(doi, "browser")
    item = (
        next((s for s in doc.supplements if s.get("file") == name), None)
        if doc
        else None
    )
    if not item or not SAFE_FILE.fullmatch(name):
        return None, "unknown_supplement"
    url = item.get("url", "")

    def action(context, get_page, *, headless, timeout_s):
        body, final_url, err = _download_pdf_bytes(
            context, None, url, selector=None, limit=LIMITS["supplement_pdf"]
        )
        if body:
            with tempfile.TemporaryDirectory(dir=store.root) as tmp:
                pdf_path = Path(tmp) / name
                pdf_path.write_bytes(body)
                return browser.import_download(
                    store, doi, name, pdf_path, final_url or url
                ), None
        page = get_page()
        with suppress(Exception):
            page.goto(huji_link(doi), wait_until="domcontentloaded", timeout=25_000)
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            cur_url, err = _wait_ready(page, headless=headless, deadline=deadline)
            if err:
                return None, err
            if browser.same_article(doi, _bare(cur_url)):
                selector = f'a[download][href$="/{name}"]'
                body, final_url, err = _download_pdf_bytes(
                    context,
                    page,
                    url,
                    selector=selector,
                    limit=LIMITS["supplement_pdf"],
                )
                if err == "too_large":
                    with tempfile.TemporaryDirectory(dir=store.root) as tmp:
                        big = Path(tmp) / name
                        big.write_bytes(b"%PDF-" + b"0" * LIMITS["supplement_pdf"])
                        return browser.import_download(
                            store, doi, name, big, final_url or url
                        ), None
                if body:
                    with tempfile.TemporaryDirectory(dir=store.root) as tmp:
                        pdf_path = Path(tmp) / name
                        pdf_path.write_bytes(body)
                        return browser.import_download(
                            store, doi, name, pdf_path, final_url or url
                        ), None
                return None, "login_required" if headless else (
                    err or "download_failed"
                )
            time.sleep(0.5)
        return None, "timeout"

    return _with_fallback(
        store, doi, action, interactive=interactive, login_timeout=login_timeout
    )
