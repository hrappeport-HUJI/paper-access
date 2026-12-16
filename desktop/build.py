"""Build local Mac adapters for one installed copy. No app preferences are changed."""

import argparse
import base64
import hashlib
import json
import shlex
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST = "org.paper_access.chrome"
NAME = "paper-access"
DESCRIPTION = "Read missing journal evidence and supplements using your local Paper Access installation."
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/"


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def archive(folder, path):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                bundle.write(f, f.relative_to(folder))


def build(dest, python, register=False):
    dest = dest.expanduser().resolve()
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    poppler = shutil.which("pdftotext")
    if not poppler:
        raise SystemExit("Install Poppler before building")
    chrome = dest / "chrome"
    chrome.mkdir(exist_ok=True)
    for f in (
        "manifest.json",
        "worker.js",
        "publishers.html",
        "publishers.js",
        "capture.mjs",
        "institution.mjs",
        "window.mjs",
        "idle.html",
    ):
        shutil.copyfile(HERE / "chrome" / f, chrome / f)
    reader = (HERE.parent / "paper_access/extract.js").read_text()
    (chrome / "reader.js").write_text("export default " + reader + ";\n")
    manifest = json.loads((chrome / "manifest.json").read_text())
    key = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
    extension = "".join(chr(97 + int(c, 16)) for c in key)
    origin = f"chrome-extension://{extension}/"
    bindir = Path(poppler).parent
    prefix = f"#!/bin/sh\nexport PATH={shlex.quote(str(bindir))}:/usr/bin:/bin\nexec {shlex.quote(str(python))} -I -m paper_access."
    launcher = dest / "chrome-host"
    launcher.write_text(prefix + f'companion {origin} "$@"\n')
    launcher.chmod(0o700)
    host = {
        "name": HOST,
        "description": "Paper Access local reader",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [origin],
    }
    write(dest / (HOST + ".json"), host)
    common = {
        "name": NAME,
        "version": manifest["version"],
        "description": DESCRIPTION,
        "author": {"name": "Paper Access contributors"},
    }
    claude = dest / "claude"
    claude.mkdir(exist_ok=True)
    (claude / "run").write_text(prefix + "server\n")
    (claude / "run").chmod(0o700)
    write(
        claude / "manifest.json",
        {
            "manifest_version": "0.3",
            **common,
            "server": {
                "type": "binary",
                "entry_point": "run",
                "mcp_config": {"command": "/bin/sh", "args": ["${__dirname}/run"]},
            },
        },
    )
    archive(claude, dest / "paper-access.mcpb")
    plugin = dest / "chatgpt"
    plugin.mkdir(exist_ok=True)
    write(plugin / "plugin.json", {"$schema": SCHEMA + "plugin.schema.json", **common})
    write(
        plugin / "mcp.json",
        {
            "$schema": SCHEMA + "mcp.schema.json",
            "mcpServers": {
                NAME: {
                    "type": "stdio",
                    "command": str(python),
                    "args": ["-I", "-m", "paper_access.server"],
                    "env": {"PATH": str(bindir) + ":/usr/bin:/bin"},
                }
            },
        },
    )
    skill = plugin / "skills" / NAME
    skill.mkdir(parents=True, exist_ok=True)
    guide = (
        (HERE.parent / "skills" / NAME / "SKILL.md")
        .read_text()
        .split("## Rendered publisher pages")[0]
        .replace(
            "For local CLI use the virtual environment next to this repository's pyproject.toml. Run its paper-access executable with get DOI --part overview or pipe one DOI per line to review.",
            "",
        )
    )
    (skill / "SKILL.md").write_text(guide)
    archive(plugin, dest / "paper-access-chatgpt.zip")
    # ChatGPT Desktop ships a CLI that can register a local plugin source.
    # Keep it on this machine. No upload or shared marketplace is needed.
    marketplace = dest / ".agents" / "plugins"
    marketplace.mkdir(parents=True, exist_ok=True)
    write(
        marketplace / "marketplace.json",
        {
            "name": "paper-access-local",
            "interface": {"displayName": "Paper Access on this Mac"},
            "plugins": [
                {
                    "name": NAME,
                    "source": {"source": "local", "path": "./chatgpt"},
                    "policy": {
                        "installation": "AVAILABLE",
                        "authentication": "ON_INSTALL",
                    },
                    "category": "Research",
                }
            ],
        },
    )
    if register:
        path = (
            Path.home()
            / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
            / (HOST + ".json")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and json.loads(path.read_text()) != host:
            raise SystemExit(
                "Different Chrome host already registered. Inspect it before replacing."
            )
        if not path.exists():
            with path.open("x") as out:
                json.dump(host, out)
    print(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--register-chrome", action="store_true")
    args = parser.parse_args()
    build(args.output, Path(sys.executable), args.register_chrome)
