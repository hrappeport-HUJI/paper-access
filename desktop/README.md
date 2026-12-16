# Mac desktop preview

One local installation serves any connected clients. The browser extension is optional. There is one browser mode. After you grant access to a publisher, the extension can open requested papers on that site automatically. Install it in **one Chrome profile**. A separate research profile is useful if you want to keep other browsing apart.

## Build on your own Mac

Install uv and Poppler, then run these commands from a trusted checkout. They install a separate copy of the service so a change to the checkout cannot silently change the installed host.

```sh
DEST="$HOME/Library/Application Support/Paper Access"
UV_PROJECT_ENVIRONMENT="$DEST/runtime" uv sync --python 3.12 --locked --no-dev --no-editable
"$DEST/runtime/bin/python" desktop/build.py "$DEST" --register-chrome
```

Omit `--register-chrome` for packaging alone. Registration places one host description in Chrome’s per-user NativeMessagingHosts folder. It does not start Chrome, enable a site or modify your profile. The packages contain local paths. Build on each machine and do not share the generated ZIP or MCPB.

1. In your chosen Chrome profile, visit `chrome://extensions`, turn on Developer mode and choose **Load unpacked**. Select the generated `chrome` directory. On the setup page choose **Enable all supported publishers** and approve Chrome’s single site-access request, or pick sites separately. Select **Hebrew University (HUJI)** under University to enable automatic OpenAthens routing. You can sign in through MyAthens immediately or wait for a paper to require it. Check for **Local reader connected**. You can close setup and change any site later from the extension popup. There is no permission prompt per paper. If the host was restarted, reopen the popup. Keep the profile running.
2. In Claude Desktop, open Settings → Desktop app → Extensions → Manage → Advanced settings → Install Extension. Select `paper-access.mcpb`. See [Claude’s desktop extension guide](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).
3. In a supported ChatGPT Desktop workspace use the personal plugin import or Plugin Creator with the generated `chatgpt` folder. The ZIP contains a portable Agent Plugins manifest, MCP configuration and skill. If the workspace blocks local MCP plugins, the ZIP cannot override that restriction. See [ChatGPT plugin availability](https://help.openai.com/en/articles/20001256-plugins-in-chatgpt).
4. In a new conversation request a specific DOI and figure using paper-access. An MCP client that supports local commands can launch `$DEST/runtime/bin/paper-access-mcp` with Poppler on PATH. Check the source and version. A result via `chrome` was just captured. A result via `browser_cache` reuses a previous capture.

Use `route=browser` when an open version is insufficient. Auto can ask Chrome after other routes miss the paper. A partial or different edition can still need an explicit browser request. Login and challenge pages are never used as article evidence. The nine optional sites are Nature, Science, PNAS, Springer Link, Wiley Online Library, Oxford Academic, ASM Journals, IEEE Xplore and Elsevier ScienceDirect. Support covers selected DOI patterns and article layouts. IEEE and Elsevier start at doi.org, which receives the DOI. A redirect must land on an approved article path and supply the requested DOI. Springer also supports PDFs linked by DOI from the publisher. Some journals or PDF-only articles will still need a manual read.

Starting in 0.4.2, Chrome reads use one separate, minimized window with a single tab. It may appear in the Dock. Between papers the tab returns to a local idle page. The reader closes after five minutes of inactivity. Silent OpenAthens redirects use the same window. Cached reads need no window.

If you bring the reader to the foreground or move its tab, Paper Access leaves it with you. Close it when you are done. The next browser read creates a new minimized window. While a login or verification is pending, other Chrome reads wait in the queue. Cached and direct requests remain available.

For PNAS, Science, ASM and Wiley, the reader accepts same-site PDF links from verified manifests up to 16 MB when they use the supported supplement path. For those sites the extension builds the direct download address from the article DOI and listed filename. A 403 allows one attempt from the exact article tab after rechecking the DOI and original link. Redirects remain blocked. Login pages, other file types and unsupported download links can require manual retrieval. Nature supplement links use the direct reader.

When updating an unpacked extension, reload Paper Access on `chrome://extensions` after replacing the files. Version 0.4.0 adds six optional sites. Reopen the extension popup, choose **Enable all supported publishers** to grant them together and check that your university is selected. Restart existing MCP clients to load the updated runtime.

## Off campus

The default is **Publisher access only**. When HUJI is selected and a supported publisher returns an access prompt or an incomplete article, the extension opens the [OpenAthens redirector](https://docs.openathens.net/libraries/how-the-redirector-works) in this Chrome profile. That sends the article URL and HUJI identifier to OpenAthens. With a compatible publisher and an active session, this can finish without interaction. The reader then opens the canonical article again and verifies the DOI and body. University and publisher policies determine when authentication expires and which resources are covered.

If you see **HUJI** on the extension, use **Open pending verification or login** in its popup and check the address before entering credentials. Complete sign-in in Chrome. The extension has no host grant for OpenAthens or the university. It checks for the expected publisher return address without reading login forms, codes or cookies. An unrecognized redirect can also require inspection. You can close the tab to cancel.

Up to 200 different blocked requests share one pending sign-in for up to ten minutes. They are held in memory and forgotten on cancellation, expiry or disconnect. A return to the article starts one retry per waiting request. The companion caches successful extractions. The original tool call returns promptly with `issues.browser=login_pending` while the user signs in. Ask for the same part offline after sign-in. For an uncached result, retry once with the browser route after checking the publisher. The automatic replay cannot update a chat answer that was already sent.

If an article tab presents a verification challenge, look for a **!** badge. Choose **Open pending verification or login**, check the site, complete the challenge yourself and select **Verification done · resume** in the extension popup in your regular Chrome window before closing the verification window. No script solves the challenge. The reader waits up to ten minutes, keeps one pending handoff and retries in a new minimized reader after confirmation. A second publisher may require its own later check. Closing the pending tab cancels its queue. Other agents sharing this profile can use the same pending session.

Explicit publisher errors and rate limits pause new Chrome requests to the affected publisher for one and five minutes respectively. Subscription denials and human verification challenges do not trigger automatic login. Ambiguous results may still require manual review. If a publisher breaks its sign-in page, use open sources or previously cached copies. A working session cannot guarantee a subscription. See [HUJI remote access](https://en.libraries.huji.ac.il/computers-access).

### Local registration without screen access

Choose **one registration per app**. As an alternative to importing the Claude MCPB, add the following server entry under `mcpServers` in Claude Desktop's developer configuration, preserving existing settings. Replace the path with your actual absolute path. Quit and reopen Claude to pick up the change.

```json
{
  "paper-access": {
    "command": "/bin/sh",
    "args": ["/Users/your-name/Library/Application Support/Paper Access/claude/run"]
  }
}
```

Where ChatGPT Desktop includes the plugin CLI, register the generated folder locally and check the installed flag. This installs into the desktop Codex runtime. Check availability in your actual ChatGPT conversation before relying on it. It does not enable web or mobile access.

```sh
CLI="/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
"$CLI" plugin marketplace add "$DEST"
"$CLI" plugin add paper-access@paper-access-local
"$CLI" plugin list --marketplace paper-access-local
```

To undo this setup, remove only the paper-access server entry from Claude Desktop. Use the same CLI with `plugin remove paper-access@paper-access-local`, then `plugin marketplace remove paper-access-local`. Remove the desktop packages before deleting their local runtime.

## What you trust

- Chrome grants **site-wide** permission to the enabled publisher. The code checks the allowed article path and DOI and reads the requested tab only. The browser may include your session when it requests an article. There is no cookies, history, downloads, debugger or all-sites permission. The extension never takes login details from the agent.
- Chrome launches a local program through [Native Messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging). Its manifest allows the packaged extension ID only. The program receives DOI requests over a private Unix socket. It has no TCP listener, remote account or developer backend. Any program already running as you could use the socket or read your cache. A separate browser profile does not isolate your Mac account or cache.
- The companion accepts a supported DOI and optional supplement number. It checks the article identity, content size and expected links again before saving text. No arbitrary command, file path or executable script is accepted through this interface. Treat the text as untrusted evidence.
- Your AI provider receives excerpts returned to it. The local cache is shared across trusted clients on this account. Requests may disclose a DOI to the publisher or open repositories. A disabled site blocks new Chrome captures. It does not erase cached material or prevent direct open or campus requests. For local reads only, use offline.
- This preview is unsigned and has not undergone independent security review. Review the extension and host, including updates, before granting access. Granting a publisher access is optional even after installation.

To disconnect, revoke sites in the popup, remove the extension in Chrome and remove the client plugins. Delete the host registration at `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/org.paper_access.chrome.json` and the generated Paper Access folder if no longer needed. Cache, index and reading history are separate. Review them before removal. Original library files remain in their original locations.

## Developer smoke test

```sh
.venv/bin/python desktop/build.py dist/dev
uv run --locked --with playwright python -m playwright install chromium --no-shell
uv run --locked --with playwright python desktop/smoke.py dist/dev
```

The isolated test pre-grants one site in a temporary copy and delays its first navigation for interception. It verifies the popup, native host, automatic article capture, cache reuse and denial on a second publisher. It also simulates an HTTP 403 in the worker and checks that a same-site PDF yields its second page and is downloaded only once. It also checks opt-in, a silent institutional return, two pending papers sharing a simulated sign-in, automatic cache recovery, and a 520 response without login. It uses synthetic HTML and disables DNS. Real login, on-screen permission prompts and native app import require separate checks.
