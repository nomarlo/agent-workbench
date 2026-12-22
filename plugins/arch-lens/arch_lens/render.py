"""Model → one self-contained HTML page."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path

# reported on stdout and in --json; the page does not draw them
NOT_ON_THE_PAGE = {"nodes", "edges", "violations", "deletions"}


def _json_for_script(value) -> str:
    return json.dumps(value).replace("<", "\\u003c")


def check_inline_scripts(html: str):
    """One bad escape in the page's single script kills every button; fail loudly when
    node is available rather than publish a dead page."""
    node = shutil.which("node")
    if not node:
        return
    for script in re.findall(r"<script>(.*?)</script>", html, re.S):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as handle:
            handle.write(script)
        result = subprocess.run([node, "--check", handle.name], capture_output=True, text=True)
        Path(handle.name).unlink(missing_ok=True)
        if result.returncode != 0:
            print(f"[arch-lens] the emitted script has a syntax error:\n{result.stderr}", file=sys.stderr)
            raise SystemExit(2)


def render_html(model: dict) -> str:
    template = resources.files("arch_lens").joinpath("templates/viewer.html").read_text(encoding="utf-8")
    values = {
        "__TITLE__": f"Arch Lens · {model['slug']}".replace("&", "&amp;").replace("<", "&lt;"),
        "__DATA__": _json_for_script({key: value for key, value in model.items() if key not in NOT_ON_THE_PAGE}),
    }
    # one pass: a plan or a sketch may contain a placeholder's text
    html = re.sub("|".join(values), lambda match: values[match.group(0)], template)
    check_inline_scripts(html)
    return html
