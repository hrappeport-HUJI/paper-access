"""Exercise the unpacked reader in a disposable Chromium profile on a fake article."""

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.async_api import async_playwright

DOI = "10.1073/pnas.1234"
URL = "https://www.pnas.org/doi/" + DOI
HTML = f"""<meta name="citation_doi" content="{DOI}"><h1>Example article</h1>
<div id="bodymatter"><div class="core-container">
<p>{"A synthetic paper for an offline browser test. " * 60}</p>
<figure id="fig02">Example caption only</figure></div></div>"""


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

                async def route(r):
                    if r.request.url == URL:
                        await r.fulfill(content_type="text/html", body=HTML)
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
                await page.get_by_role("button", name="Enable all three").wait_for(
                    timeout=5000
                )
                await page.get_by_text("Local reader connected", exact=True).wait_for(
                    timeout=8000
                )
                print("Local reader connected", flush=True)
                assert (base / "chrome.sock").exists()
                for identifier, expected in [
                    (DOI, "chrome"),
                    (DOI, "browser_cache"),
                    ("10.1038/no-permission", "browser"),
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
                        "Figure 2",
                        env=env,
                        stdout=asyncio.subprocess.PIPE,
                    )
                    raw, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
                    assert proc.returncode == 0
                    result = json.loads(raw)
                    print(result["via"], result["status"], result.get("issues"))
                    assert result["via"] == expected
                    if identifier == DOI:
                        assert "Example caption only" in result["text"]
                    else:
                        assert result["issues"]["browser"] == "disabled"
            finally:
                await ctx.close()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]).resolve()))
