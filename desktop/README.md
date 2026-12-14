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

1. In your chosen Chrome profile, visit `chrome://extensions`, turn on Developer mode and choose **Load unpacked**. Select the generated `chrome` directory. On the setup page choose **Enable all three** and approve Chrome’s single site-access request, or pick sites separately. Check for **Local reader connected**. You can close setup and change any site later from the extension popup. There is no permission prompt per paper. If the host was restarted, reopen the popup. Keep the profile running.
2. In Claude Desktop, open Settings → Desktop app → Extensions → Manage → Advanced settings → Install Extension. Select `paper-access.mcpb`. See [Claude’s desktop extension guide](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).
3. In a supported ChatGPT Desktop workspace use the personal plugin import or Plugin Creator with the generated `chatgpt` folder. The ZIP contains a portable Agent Plugins manifest, MCP configuration and skill. If the workspace blocks local MCP plugins, the ZIP cannot override that restriction. See [ChatGPT plugin availability](https://help.openai.com/en/articles/20001256-plugins-in-chatgpt).
4. In a new conversation request a specific DOI and figure using paper-access. An MCP client that supports local commands can launch `$DEST/runtime/bin/paper-access-mcp` with Poppler on PATH. Check the source and version. A result via `chrome` was just captured. A result via `browser_cache` reuses a previous capture.

Use `route=browser` when an open version is insufficient. Auto can ask Chrome after other routes miss the paper. A partial or different edition can still need an explicit browser request. Sign in directly through the university if necessary, return to the article and retry. Login and challenge pages are never scripted. Off-campus sign-in has not been verified. The extension supports exact article URLs and same-site PNAS and Science supplement PDFs from verified manifests, up to 16 MB. For those two sites the extension builds the direct download address from the article DOI and listed filename. A 403 allows one attempt from the exact article tab after rechecking the DOI and original link. Redirects remain blocked. Login pages, other file types and unsupported download links can require manual retrieval. Nature supplement links use the direct reader.

When updating an unpacked extension, reload Paper Access on `chrome://extensions` after replacing the files. Version 0.2.2 retains the same publisher permissions and allows 20 seconds for a slow article before handing it back to you.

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

- Chrome grants **site-wide** permission to the enabled publisher. The code checks the exact article address and reads the requested tab only. The browser may include your session when it requests an article. There is no cookies, history, downloads, debugger or all-sites permission. The extension never takes login details from the agent.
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

The isolated test pre-grants one site in a temporary copy and delays its first navigation for interception. It verifies the popup, native host, automatic article capture, cache reuse and denial on a second publisher. It also simulates an HTTP 403 in the worker and checks that a same-site PDF yields its second page and is downloaded only once. It uses synthetic HTML and disables DNS. Real login, on-screen permission prompts and native app import require separate checks.
