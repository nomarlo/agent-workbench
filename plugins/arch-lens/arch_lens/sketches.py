"""Hand-made SVGs shown next to the generated views, each labelled as drawn by hand.

The page puts every sketch in its own shadow root, so the sketch's CSS and the page's never
meet. `:root` matches nothing in there; its rules are retargeted to `:host`, which mirrors
the page's data-theme.
"""

from __future__ import annotations

import re
from pathlib import Path

PROLOG = re.compile(r"^\s*(?:<\?xml[^>]*\?>\s*)?(?:<!DOCTYPE[^>]*>\s*)?", re.I)
STYLE = re.compile(r"(<style[^>]*>)(.*?)(</style>)", re.S | re.I)
ROOT = re.compile(r":root((?:\[[^\]]*\]|:not\((?:[^()]|\([^()]*\))*\))*)")


def scope_to_host(svg: str) -> str:
    def host(match: re.Match) -> str:
        return f":host({match.group(1)})" if match.group(1) else ":host"

    return STYLE.sub(lambda m: m.group(1) + ROOT.sub(host, m.group(2)) + m.group(3), svg)


def load_sketch(argument: str) -> dict:
    """`Title=file.svg`, or a bare path titled by its file name."""
    title, separator, name = argument.partition("=")
    if not separator or Path(argument).is_file():
        title, name = Path(argument).stem, argument
    path = Path(name)
    if not path.is_file():
        raise FileNotFoundError(name)
    svg = PROLOG.sub("", path.read_text(encoding="utf-8"), count=1)
    return {"title": title.strip(), "svg": scope_to_host(svg)}
