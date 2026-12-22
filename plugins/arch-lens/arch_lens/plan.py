"""Reading a plan written before the code exists.

The plan is plain markdown with optional parts (see docs/plan-format.md):
  - a "Changes by layer" table whose backticked paths are the files the plan will touch;
  - fenced ```mermaid sequenceDiagram blocks anywhere: the planned flows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from arch_lens.config import PlanConfig

SOURCE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx")
CAPTION_LENGTH = 80
FILE_COLUMNS = {"file", "files", "path", "paths"}
UNCHANGED_INTENT = re.compile(r"^(?:(?:none|unchanged|no changes?)\b|[—-]$)", re.I)
DELETION_INTENT = re.compile(
    r"^(?:deleted?|removed?|drop(?:ped)?)(?:\s+(?:the\s+)?(?:file|module|folder|directory)\b|\s*[:.;,—-]|\s*$)", re.I
)


@dataclass
class Plan:
    path: Path
    files: set[str]
    deletions: set[str]
    flows: list[dict]
    text: str = ""


def same_file(path: str, planned: str) -> bool:
    """A planned piece with a directory matches on a path-segment suffix; a bare filename
    matches on basename. `views/orders.py` and `serializers/orders.py` are two files. A
    trailing slash names everything under a folder."""
    if planned.endswith("/"):
        return path.startswith(planned) or f"/{planned}" in path
    if "/" in planned:
        return path == planned or path.endswith("/" + planned)
    return path.rsplit("/", 1)[-1] == planned


def _heading_is(line: str, heading: str) -> bool:
    return line.lstrip("#").strip().lower() == heading.lower()


def _qualify(piece: str, layer_cell: str, prefixes: dict[str, str]) -> str:
    """Plans often write paths relative to their deployable; the table's first column says
    which one. A configured prefix whose key appears in that cell places the piece."""
    for key, prefix in prefixes.items():
        if key.lower() in layer_cell and not piece.startswith(prefix):
            return prefix + piece
    return piece


def _table_rows(text: str, heading: str):
    """(cells by column name, the raw line) for each row of the table under `heading`."""
    in_section, columns = False, []
    for line in text.splitlines():
        if line.startswith("#"):
            in_section, columns = _heading_is(line, heading), []
            continue
        if not in_section or not line.lstrip().startswith("|") or re.match(r"^\s*\|[\s:|-]+$", line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not columns:
            header = [cell.lower() for cell in cells]
            if FILE_COLUMNS & set(header):
                columns = header
                continue
        yield dict(zip(columns, cells)), cells[0].lower(), line


def parse_changes(text: str, config: PlanConfig) -> tuple[set[str], set[str]]:
    """-> (files the plan adds or edits, files or `folders/` it deletes). Only the file column is
    read when the table names one: a path quoted in the prose of another column is a reference."""
    planned: set[str] = set()
    deleted: set[str] = set()
    for row, layer_cell, line in _table_rows(text, config.changes_heading):
        source = next((row[name] for name in row if name in FILE_COLUMNS), line)
        intent = next((row[name] for name in ("change", "changes", "intent", "action") if name in row), "")
        if UNCHANGED_INTENT.match(intent):
            continue
        is_deletion = bool(DELETION_INTENT.match(intent)) or layer_cell in ("delete", "deleted", "remove", "removed")
        for token in re.findall(r"`([^`]+)`", source):
            for piece in re.split(r"[\s,]+", token):
                piece = piece.strip("()+")
                if piece.endswith(SOURCE_SUFFIXES) or (is_deletion and piece.endswith("/")):
                    (deleted if is_deletion else planned).add(_qualify(piece, layer_cell, config.prefixes))
    return planned, deleted


def parse_flows(text: str) -> list[dict]:
    """Each diagram is labelled by the one-line caption right above it, so several can share a
    heading, else by the nearest heading."""
    flows, fence, heading = [], None, "flow"
    after_blank = True
    paragraph: list[str] = []
    for line in text.splitlines():
        if fence is not None:
            if not line.startswith("```"):
                fence.append(line)
                continue
            body = "\n".join(fence).strip()
            if body.startswith("sequenceDiagram"):
                caption = paragraph[0].strip().rstrip(":").strip("*_ ") if len(paragraph) == 1 else ""
                label = caption if 0 < len(caption) <= CAPTION_LENGTH else heading[:CAPTION_LENGTH]
                flows.append({"label": label, "mermaid": body, "source": "plan"})
            fence, paragraph = None, []
        elif line.startswith("#"):
            heading, paragraph = line.lstrip("# ").strip(), []
        elif line.startswith("```"):
            # any other fenced block is collected and dropped too: its lines are not prose
            fence = []
        elif line.strip():
            if after_blank:
                paragraph = []
            paragraph.append(line)
        after_blank = not line.strip()
    return flows


def load_plan(path: Path, config: PlanConfig) -> Plan:
    text = path.read_text(encoding="utf-8", errors="replace")
    files, deletions = parse_changes(text, config)
    return Plan(
        path=path,
        files=files,
        deletions=deletions,
        flows=parse_flows(text),
        text=text,
    )
