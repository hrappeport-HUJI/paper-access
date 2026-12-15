"""Exercise the unpacked reader in a disposable Chromium profile on a fake article."""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright

DOI = "10.1073/pnas.1234"
URL = "https://www.pnas.org/doi/" + DOI
DOWNLOAD = (
    "https://www.pnas.org/action/downloadSupplement?doi=10.1073%2Fpnas.1234&file=si.pdf"
)
HTML = f"""<meta name="citation_doi" content="{DOI}"><h1>Example article</h1>
<div id="bodymatter"><div class="core-container">
<p>{"A synthetic paper for an offline browser test. " * 60}</p>
<figure id="fig02">Example caption only</figure></div></div>
<a download href="/doi/suppl/{DOI}/suppl_file/si.pdf">Supplement</a>"""


async def run(build):
    config = build / "org.paper_access.chrome.json"
    origin = json.loads(config.read_text())["allowed_origins"][0]
    with TemporaryDirectory(dir="/tmp") as tmp:
        base = Path(tmp)
        ext = base / "extension"
        shutil.copytree(build / "chrome", ext)
        # Playwright interception can miss a new tab's very first navigation.
        # Disable DNS in the test profile and attach before navigating.
        file = ext / "capture.mjs"
        original = file.read_text()
        copied = original.replace(
            "api.tabs.create({url, active: false});",
            """api.tabs.create({url: "about:blank", active: false});
  await pause(500);
  await api.tabs.update(id, {url});""",
        )
        assert copied != original
        file.write_text(copied)
        session = ext / "institution.mjs"
        session.write_text(
            session.read_text().replace(
                "api.tabs.create({url: redirector(doi), active: false});",
                """api.tabs.create({url: "about:blank", active: false});
    await pause(500);
    await api.tabs.update(id, {url: redirector(doi)});""",
            )
        )
        manifest = ext / "manifest.json"
        data = json.loads(manifest.read_text())
        # Pre-grant PNAS only to the test copy, never a real profile.
        # Retain the original list of selectable sites for the popup. Chrome
        # drops PNAS from optional_host_permissions once the fixture pre-grants it.
        popup = ext / "publishers.js"
        popup.write_text(
            popup.read_text().replace(
                "chrome.runtime.getManifest().optional_host_permissions",
                json.dumps(data["optional_host_permissions"]),
            )
        )
        data["host_permissions"] = [data["optional_host_permissions"].pop(1)]
        manifest.write_text(json.dumps(data))
        profile = base / "profile"
        hosts = profile / "NativeMessagingHosts"
        hosts.mkdir(parents=True)
        shutil.copyfile(config, hosts / config.name)
        env = {**os.environ, "PAPER_ACCESS_HOME": tmp}
        async with async_playwright() as playwright:
            ctx = await playwright.chromium.launch_persistent_context(
                profile,
                channel="chromium",
                headless=True,
                env=env,
                args=[
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--no-proxy-server",
                    f"--load-extension={ext}",
                    f"--disable-extensions-except={ext}",
                ],
            )
            try:
                fixture = await ctx.new_page()
                await fixture.set_content(
                    '<div style="break-after: page">Cover</div><p>Second page evidence</p>'
                )
                pdf = await fixture.pdf()
                await fixture.close()
                downloads = []

                gated = [
                    "10.1073/pnas." + x for x in ("silent", "first", "second", "outage")
                ]
                prefix = "https://www.pnas.org/doi/"
                login = "https://login.example.test/"
                authorized = set()
                redirects = []

                async def route(r):
                    dest = r.request.url
                    if dest.startswith(
                        "https://go.openathens.net/redirector/huji.ac.il?"
                    ):
                        [target] = parse_qs(urlsplit(dest).query)["url"]
                        assert target in [prefix + d for d in gated]
                        redirects.append(target)
                        if target == prefix + gated[0]:
                            authorized.add(target)
                        # A new navigation passes through interception again, even
                        # on Chromium versions that skip routing a 302 destination.
                        following = target if target in authorized else login
                        await r.fulfill(
                            content_type="text/html",
                            body=f"<script>location.replace({json.dumps(following)})</script>",
                        )
                    elif dest == login:
                        await r.fulfill(
                            content_type="text/html", body="<h1>Synthetic login</h1>"
                        )
                    elif dest in [prefix + d for d in gated]:
                        identifier = dest.removeprefix(prefix)
                        if identifier == gated[-1]:
                            await r.fulfill(
                                status=520,
                                content_type="text/html",
                                body="<h1>Maintenance</h1>",
                            )
                        elif dest in authorized:
                            await r.fulfill(
                                content_type="text/html",
                                body=HTML.replace(DOI, identifier),
                            )
                        else:
                            await r.fulfill(
                                content_type="text/html",
                                body=f'<meta name="citation_doi" content="{identifier}"><h1>Demo</h1>Get full access',
                            )
                    elif r.request.url == URL:
                        await r.fulfill(content_type="text/html", body=HTML)
                    elif r.request.url == DOWNLOAD:
                        downloads.append(r.request.url)
                        await r.fulfill(content_type="application/pdf", body=pdf)
                    else:
                        await r.abort()

                await ctx.route("https://**/*", route)

                # Verify first-run onboarding appears without a toolbar click.
                async def onboarding():
                    while True:
                        for tab in ctx.pages:
                            if tab.url == origin + "publishers.html":
                                return tab
                        await asyncio.sleep(0.05)

                page = await asyncio.wait_for(onboarding(), timeout=8)
                await page.get_by_role(
                    "button", name="Enable all supported publishers"
                ).wait_for(timeout=5000)
                await page.get_by_text("Local reader connected", exact=True).wait_for(
                    timeout=8000
                )
                print("Local reader connected", flush=True)
                assert (base / "chrome.sock").exists()
                # Force a 403 only in this disposable extension worker. The
                # first-party request must still use the real injected function.
                worker = next(
                    w for w in ctx.service_workers if w.url == origin + "worker.js"
                )
                await worker.evaluate(
                    """expected => {
                    globalThis.fetch = async url => new Response(null, {
                        status: url === expected ? 403 : 400
                    });
                }""",
                    DOWNLOAD,
                )
                for identifier, part, expected in [
                    (DOI, "Figure 2", "chrome"),
                    (DOI, "Figure 2", "browser_cache"),
                    (DOI, "supplement 1 page 2", "browser_cache"),
                    (DOI, "supplement 1 page 2", "browser_cache"),
                    ("10.1038/no-permission", "Figure 2", "browser"),
                ]:
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-I",
                        "-m",
                        "paper_access.cli",
                        "get",
                        identifier,
                        "--route",
                        "browser",
                        "--part",
                        part,
                        env=env,
                        stdout=asyncio.subprocess.PIPE,
                    )
                    raw, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
                    assert proc.returncode == 0
                    result = json.loads(raw)
                    print(result["via"], result["status"], result.get("issues"))
                    assert result["via"] == expected
                    if part.startswith("supplement"):
                        assert result["status"] == "supplement_text"
                        assert "Second page evidence" in result["text"]
                        assert "Cover" not in result["text"]
                        assert downloads == [DOWNLOAD]
                    elif identifier == DOI:
                        assert "Example caption only" in result["text"]
                    else:
                        assert result["issues"]["browser"] == "disabled"
                from paper_access.library import Store
                from paper_access.service import get

                store = Store(base)

                async def read(identifier):
                    return await asyncio.wait_for(
                        asyncio.to_thread(
                            get, store, identifier, "Figure 2", 320, 0, "browser"
                        ),
                        timeout=30,
                    )

                assert (await read(gated[0]))["issues"]["browser"] == "access_required"
                assert not redirects
                await page.locator("#institution").select_option("huji")
                assert (await read(gated[0]))["via"] == "chrome"
                assert redirects == [prefix + gated[0]]
                print("Silent institutional return verified", flush=True)
                for identifier in gated[1:3]:
                    result = await read(identifier)
                    assert result["issues"]["browser"] == "login_pending", result.get(
                        "issues"
                    )
                    assert "huji" not in result
                assert redirects == [prefix + d for d in gated[:2]]
                assert login in [t.url for t in ctx.pages], [t.url for t in ctx.pages]
                [tab] = [t for t in ctx.pages if t.url == login]
                await tab.get_by_text("Synthetic login").wait_for(timeout=3000)
                authorized.update(prefix + d for d in gated[1:3])
                await tab.goto(prefix + gated[1])

                async def resumed():
                    while not all(store.cached(d, browser=True) for d in gated[1:3]):
                        await asyncio.sleep(0.2)

                await asyncio.wait_for(resumed(), timeout=15)
                assert not tab.is_closed()
                assert (await read(gated[-1]))["issues"]["browser"] == "publisher_error"
                assert len(redirects) == 2
                print(
                    "One user handoff, two automatic retries, 520 without login",
                    flush=True,
                )
            finally:
                await ctx.close()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]).resolve()))
