#!/usr/bin/env python3
"""Convert README.md and ARCHITECTURE.md to standalone HTML with Mermaid diagrams."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import markdown
from markdown.extensions.fenced_code import FencedCodeExtension
from markdown.extensions.tables import TableExtension

ROOT = Path(__file__).resolve().parent.parent

CSS = """
:root {
  --bg: #ffffff;
  --fg: #1a1a2e;
  --muted: #5c6370;
  --border: #e1e4e8;
  --code-bg: #f6f8fa;
  --pre-bg: #f6f8fa;
  --link: #0969da;
  --accent: #eef2ff;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0d1117;
    --fg: #e6edf3;
    --muted: #8b949e;
    --border: #30363d;
    --code-bg: #161b22;
    --pre-bg: #161b22;
    --link: #58a6ff;
    --accent: #1c2128;
  }
}
* { box-sizing: border-box; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
  line-height: 1.6;
  color: var(--fg);
  background: var(--bg);
  max-width: 960px;
  margin: 0 auto;
  padding: 2rem 1.5rem 4rem;
}
h1, h2, h3, h4 { line-height: 1.25; margin-top: 1.5em; margin-bottom: 0.5em; }
h1 { font-size: 2rem; border-bottom: 2px solid var(--border); padding-bottom: 0.3em; }
h2 { font-size: 1.5rem; border-bottom: 1px solid var(--border); padding-bottom: 0.25em; }
h3 { font-size: 1.2rem; }
p, ul, ol { margin: 0.75em 0; }
a { color: var(--link); text-decoration: none; }
a:hover { text-decoration: underline; }
code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.9em;
  background: var(--code-bg);
  padding: 0.15em 0.35em;
  border-radius: 4px;
}
pre:not(.mermaid) {
  background: var(--pre-bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 1rem;
  overflow-x: auto;
  line-height: 1.45;
}
pre code { background: none; padding: 0; font-size: 0.85em; }
table {
  border-collapse: collapse;
  width: 100%;
  margin: 1em 0;
  font-size: 0.92em;
  display: block;
  overflow-x: auto;
}
th, td {
  border: 1px solid var(--border);
  padding: 0.5rem 0.75rem;
  text-align: left;
}
th { background: var(--accent); font-weight: 600; }
tr:nth-child(even) td { background: var(--accent); }
hr { border: none; border-top: 1px solid var(--border); margin: 2rem 0; }
.header-meta { color: var(--muted); font-size: 0.9em; margin-bottom: 2rem; }
pre.mermaid,
.mermaid {
  background: var(--accent);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 1.25rem;
  margin: 1.5em 0;
  overflow-x: auto;
  text-align: center;
}
pre.mermaid {
  white-space: pre-wrap;
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
}
"""

MERMAID_SCRIPT = """
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<script>
  (function () {
    var dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    mermaid.initialize({
      startOnLoad: true,
      theme: dark ? "dark" : "default",
      securityLevel: "loose",
      flowchart: { useMaxWidth: true, htmlLabels: true },
    });
  })();
</script>
"""


def _inject_mermaid_blocks(text: str) -> tuple[str, int]:
    count = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal count
        content = match.group(1).strip()
        count += 1
        return f'\n<pre class="mermaid">\n{content}\n</pre>\n'

    updated = re.sub(r"```mermaid\n(.*?)```", repl, text, flags=re.DOTALL)
    return updated, count


def convert(md_path: Path, html_path: Path, title: str) -> None:
    text = md_path.read_text(encoding="utf-8")
    text, mermaid_count = _inject_mermaid_blocks(text)

    body = markdown.markdown(
        text,
        extensions=[TableExtension(), FencedCodeExtension()],
    )

    mermaid_js = MERMAID_SCRIPT if mermaid_count else ""
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>{CSS}</style>
</head>
<body>
  <p class="header-meta">Generated from {md_path.name} · Python Base Repo</p>
  {body}
  {mermaid_js}
</body>
</html>"""
    html_path.write_text(html, encoding="utf-8")
    diagrams = f", {mermaid_count} diagram(s)" if mermaid_count else ""
    print(f"Wrote {html_path} ({len(html):,} bytes{diagrams})")


def main() -> int:
    convert(ROOT / "README.md", ROOT / "README.html", "Python Base Repo — README")
    convert(ROOT / "ARCHITECTURE.md", ROOT / "ARCHITECTURE.html", "Python Base Repo — Architecture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
