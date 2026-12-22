"""The database schema a branch changes, read from SQLAlchemy models and alembic revisions.

Tables are read with `ast` at the merge-base and in the working tree and matched by
`__tablename__`, so a model that only moved to another file shows no change. A plan's ORM
classes (python blocks with a `__tablename__`) are compared with the merge-base the same way.
Nothing is imported or executed.
"""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass, field

from arch_lens.config import Config, matches_any
from arch_lens.git import Git
from arch_lens.plan import Plan
from arch_lens.python_ast import dotted_name, last_segment, parse_quietly

MARKER = "__tablename__"
COLUMN_CALLS = {"mapped_column", "Column"}
FACETS = ("type", "null", "key", "default")
PLAN_FACETS = ("python_type", "null")
NOT_OPERATIONS = {"f", "get_bind", "get_context", "inline_literal", "batch_alter_table"}
HELPER_DEPTH = 3
PLANNED_CONSTRAINT = re.compile(r"#\s*((?:uq|ix|ck|fk|pk)_\w+)\b\s*(.*)")
NOTES_HEADING = re.compile(r"^(#{2,4})\s+((?:migrations?|data model|database|schema)\b.*)", re.I)


@dataclass
class Column:
    name: str
    python_type: str = ""
    type: str = ""
    null: str = "null"
    key: str = ""
    default: str = ""

    def same_as(self, other: Column, facets: tuple[str, ...]) -> bool:
        return all(getattr(self, facet) == getattr(other, facet) for facet in facets)


@dataclass
class Table:
    name: str
    model: str
    path: str
    columns: dict[str, Column] = field(default_factory=dict)
    constraints: dict[str, str] = field(default_factory=dict)


def _parse(source: str) -> ast.Module | None:
    try:
        return parse_quietly(source)
    except (SyntaxError, ValueError):
        return None


def _tail(node: ast.AST) -> str:
    return last_segment(dotted_name(node) or "")


def _text(node: ast.expr | None, names: dict[str, str] | None = None) -> str:
    """Strings unquoted and `text("...")` unwrapped; anything else as written."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and names and node.id in names:
        return names[node.id]
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(p.value) if isinstance(p, ast.Constant) else "{" + ast.unparse(p.value) + "}" for p in node.values
        )
    if isinstance(node, ast.Call) and _tail(node.func) == "text" and node.args:
        return _text(node.args[0], names)
    return ast.unparse(node)


def _keywords(call: ast.Call) -> dict[str, ast.expr]:
    return {k.arg: k.value for k in call.keywords if k.arg}


def _is_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


# ---------------------------------------------------------------------- models


def _without_none(annotation: str) -> str:
    """Nullability has its own column, so `str | None` and `str` are one type."""
    if annotation.startswith("Optional[") and annotation.endswith("]"):
        return annotation[len("Optional[") : -1]
    return " | ".join(part for part in annotation.split(" | ") if part != "None")


def _column(attribute: str, python_type: str, call: ast.Call | None) -> Column:
    compact = python_type.replace(" ", "")
    optional = compact.startswith("Optional[") or "None" in compact.split("|")
    if call is None:
        return Column(attribute, python_type, _without_none(python_type), null="null" if optional else "not null")
    args, name = list(call.args), attribute
    if args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
        name = args.pop(0).value
    keywords = _keywords(call)
    foreign_keys = [a for a in args if isinstance(a, ast.Call) and _tail(a.func) == "ForeignKey"]
    is_primary = _is_true(keywords.get("primary_key"))
    if "nullable" in keywords:
        nullable = _is_true(keywords["nullable"])
    else:
        nullable = not is_primary and (optional if python_type else True)
    key = ["PK"] if is_primary else []
    for reference in foreign_keys:
        on_delete = _keywords(reference).get("ondelete")
        target = _text(reference.args[0]) if reference.args else "?"
        key.append(f"FK → {target}" + (f" ({_text(on_delete)})" if on_delete else ""))
    key += [flag for flag in ("unique", "index") if _is_true(keywords.get(flag))]
    defaults = (("default", ""), ("server_default", "server "), ("onupdate", "on update "))
    return Column(
        name=name,
        python_type=python_type,
        type=", ".join(ast.unparse(a) for a in args if a not in foreign_keys) or _without_none(python_type),
        null="null" if nullable else "not null",
        key=" · ".join(key),
        default=" · ".join(prefix + _text(keywords[k]) for k, prefix in defaults if k in keywords),
    )


def _field(statement: ast.stmt) -> Column | None:
    value = getattr(statement, "value", None)
    call = value if isinstance(value, ast.Call) and _tail(value.func) in COLUMN_CALLS else None
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        annotation = statement.annotation
        if not (isinstance(annotation, ast.Subscript) and _tail(annotation.value) == "Mapped"):
            return None
        if value is not None and call is None:
            return None  # a relationship, not a column
        return _column(statement.target.id, ast.unparse(annotation.slice), call)
    if isinstance(statement, ast.Assign) and call and isinstance(statement.targets[0], ast.Name):
        return _column(statement.targets[0].id, "", call)
    return None


def _constraint(call: ast.Call) -> tuple[str, str]:
    kind, keywords, args = _tail(call.func), _keywords(call), list(call.args)
    name = _text(keywords.get("name"))
    if kind == "Index":
        name = _text(args.pop(0)) if args else name
        definition = ("UNIQUE INDEX" if _is_true(keywords.get("unique")) else "INDEX") + " ({})"
        if "postgresql_where" in keywords:
            definition += f" WHERE {_text(keywords['postgresql_where'])}".replace("{", "{{").replace("}", "}}")
    else:
        definition = {
            "UniqueConstraint": "UNIQUE ({})", "CheckConstraint": "CHECK ({})", "PrimaryKeyConstraint": "PRIMARY KEY ({})",
        }.get(kind, "")
    definition = definition.format(", ".join(_text(a) for a in args)) if definition else ast.unparse(call)
    return name or definition, definition


def _class_lines(lines: list[str], node: ast.ClassDef) -> list[str]:
    """The class body with the comments after its last statement, which `ast` leaves out."""
    end = node.end_lineno or node.lineno
    while end < len(lines) and (not lines[end].strip() or lines[end][0].isspace()):
        end += 1
    return lines[node.lineno - 1 : end]


def _table(node: ast.ClassDef, path: str, lines: list[str] | None) -> Table | None:
    table = Table("", node.name, path)
    for statement in node.body:
        target = statement.targets[0] if isinstance(statement, ast.Assign) else getattr(statement, "target", None)
        name, value = getattr(target, "id", None), getattr(statement, "value", None)
        if name == MARKER:
            table.name = _text(value)
        elif name == "__table_args__" and isinstance(value, (ast.Tuple, ast.List)):
            table.constraints.update(_constraint(e) for e in value.elts if isinstance(e, ast.Call))
        else:
            column = _field(statement)
            if column:
                table.columns[column.name] = column
    # a plan may write the constraints it means as comments; in real code comments are not schema
    for line in _class_lines(lines, node) if lines else []:
        comment = PLANNED_CONSTRAINT.search(line)
        if comment:
            table.constraints.setdefault(comment.group(1), comment.group(2).strip())
    return table if table.name else None


def extract_tables(source: str, path: str, from_plan: bool = False) -> dict[str, Table]:
    tree = _parse(source)
    lines = source.splitlines() if from_plan else None
    found = [_table(n, path, lines) for n in ast.walk(tree) if isinstance(n, ast.ClassDef)] if tree else []
    return {table.name: table for table in found if table}


# ---------------------------------------------------------------------- diff


def _renames(dropped: list[Column], added: list[Column], facets: tuple[str, ...]) -> dict[str, Column]:
    """A dropped and an added column are one rename only when each is the other's single match."""
    pairs = {}
    for old in dropped:
        matches = [new for new in added if new.same_as(old, facets)]
        if len(matches) == 1 and sum(matches[0].same_as(other, facets) for other in dropped) == 1:
            pairs[matches[0].name] = old
    return pairs


def _change(status: str, before: Column | None, after: Column | None) -> dict:
    return {
        "status": status, "name": (after or before).name,
        "before": asdict(before) if before else None, "after": asdict(after) if after else None,
    }


def diff_tables(before: dict[str, Table], after: dict[str, Table], *, partial: bool = False) -> list[dict]:
    """`partial`: `after` comes from a plan, which writes out only what it touches, so what it
    leaves out is not dropped and only types and nullability are compared."""
    facets = PLAN_FACETS if partial else FACETS
    changes = []
    for name in sorted(set(after) | (set() if partial else set(before))):
        old, new = before.get(name), after.get(name)
        old_columns, new_columns = old.columns if old else {}, new.columns if new else {}
        dropped = [] if partial else [c for key, c in old_columns.items() if key not in new_columns]
        added = [c for key, c in new_columns.items() if key not in old_columns]
        renamed = _renames(dropped, added, facets) if old and new else {}
        columns = []
        for key, column in new_columns.items():
            if key in renamed:
                columns.append(_change("renamed", renamed[key], column))
            elif key not in old_columns:
                columns.append(_change("added", None, column))
            else:
                same = column.same_as(old_columns[key], facets)
                columns.append(_change("same" if same else "changed", old_columns[key], column))
        columns += [_change("dropped", c, None) for c in dropped if c not in renamed.values()]
        old_rules, new_rules = old.constraints if old else {}, new.constraints if new else {}
        constraints = [
            {"status": "added" if key not in old_rules else "changed", "name": key,
             "before": old_rules.get(key, ""), "after": rule}
            for key, rule in new_rules.items() if key not in old_rules or (not partial and old_rules[key] != rule)
        ]
        if not partial:
            constraints += [
                {"status": "dropped", "name": key, "before": rule, "after": ""}
                for key, rule in old_rules.items() if key not in new_rules
            ]
        if old and new and not constraints and all(c["status"] == "same" for c in columns):
            continue
        shown = new or old
        changes.append({
            "name": name, "model": shown.model, "path": shown.path,
            "moved_from": old.path if old and new and not partial and old.path != new.path else None,
            "status": "new" if not old else "dropped" if not new else "changed",
            "plan": None, "columns": columns, "constraints": constraints,
        })
    return changes


# ---------------------------------------------------------------------- migrations


def _operation(call: ast.Call, names: dict[str, str]) -> str:
    kind, args, keywords = _tail(call.func), call.args, _keywords(call)
    rendered = [_text(a, names) for a in args]
    if kind == "execute":
        return "execute " + " ".join((rendered or [""])[0].split())
    if kind == "create_table" and args:
        columns = [_text(a.args[0], names) for a in args[1:] if isinstance(a, ast.Call) and _tail(a.func) == "Column" and a.args]
        return f"create_table {rendered[0]} ({', '.join(columns)})"
    if kind == "add_column" and len(args) > 1 and isinstance(args[1], ast.Call):
        column = _column("", "", args[1])
        return f"add_column {rendered[0]}.{column.name} {column.type} {column.null}"
    options = ", ".join(f"{k}={_text(v, names)}" for k, v in keywords.items())
    if kind in ("drop_column", "alter_column") and len(args) > 1:
        return f"{kind} {rendered[0]}.{rendered[1]} {options}".strip()
    return f"{kind} {', '.join(filter(None, [*rendered, options]))}"


def _operations(body: list[ast.stmt], helpers: dict[str, ast.FunctionDef], names: dict[str, str], depth: int = 0) -> list[str]:
    """`op.*` calls in source order, outermost only, with the module's own helpers expanded."""
    found: list[tuple[int, int, list[str]]] = []

    def visit(node: ast.AST):
        if isinstance(node, ast.Call):
            name = dotted_name(node.func) or ""
            if name.startswith("op.") and _tail(node.func) not in NOT_OPERATIONS:
                found.append((node.lineno, node.col_offset, [_operation(node, names)]))
                return
            if name in helpers and depth < HELPER_DEPTH:
                nested = _operations(helpers[name].body, helpers, names, depth + 1)
                found.append((node.lineno, node.col_offset, nested))
                return
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in body:
        visit(statement)
    return [operation for *_, operations in sorted(found, key=lambda f: f[:2]) for operation in operations]


def parse_migration(source: str, path: str, status: str) -> dict:
    tree = _parse(source) or ast.Module([], [])
    names = {}
    for statement in tree.body:
        target = statement.targets[0] if isinstance(statement, ast.Assign) else getattr(statement, "target", None)
        value = getattr(statement, "value", None)
        if isinstance(target, ast.Name) and isinstance(value, (ast.Constant, ast.JoinedStr, ast.Tuple)):
            is_none = isinstance(value, ast.Constant) and value.value is None
            names[target.id] = "" if is_none else _text(value)
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    helpers = {name: node for name, node in functions.items() if name not in ("upgrade", "downgrade")}
    steps = {
        name: _operations(functions[name].body, helpers, names) if name in functions else []
        for name in ("upgrade", "downgrade")
    }
    return {
        "path": path, "status": status, "revision": names.get("revision", ""), "revises": names.get("down_revision", ""),
        "message": ((ast.get_docstring(tree) or "").strip().splitlines() or [""])[0], **steps,
    }


def _oldest_first(migrations: list[dict]) -> list[dict]:
    revisions = {m["revision"] for m in migrations}
    ordered = []
    frontier = [m for m in migrations if m["revises"] not in revisions]
    while frontier:
        current = frontier.pop(0)
        if current not in ordered:
            ordered.append(current)
            frontier += [m for m in migrations if m["revises"] and m["revises"] == current["revision"]]
    return ordered + [m for m in migrations if m not in ordered]


def _warnings(tables: list[dict], migrations: list[dict]) -> list[str]:
    alive = [m for m in migrations if m["status"] != "deleted"]
    warnings = ["The models change but the branch adds or edits no migration."] if tables and not alive else []
    children: dict[str, list[str]] = {}
    for migration in alive:
        if migration["revises"]:
            children.setdefault(migration["revises"], []).append(migration["revision"])
    return warnings + [
        f"{' and '.join(revisions)} both revise {parent}: alembic would see two heads."
        for parent, revisions in children.items() if len(revisions) > 1
    ]


# ---------------------------------------------------------------------- plan


def _plan_sections(text: str) -> tuple[dict[str, Table], list[dict]]:
    """-> (the ORM classes in the plan's code blocks, its Migration / Data model sections)."""
    tables: dict[str, Table] = {}
    notes: list[dict] = []
    fence: list[str] | None = None
    level = 0
    for line in text.splitlines():
        if line.startswith("```"):
            if fence is not None:
                tables.update(extract_tables("\n".join(fence), "plan", from_plan=True))
            fence = [] if fence is None else None
        elif fence is not None:
            fence.append(line)
        elif line.startswith("#"):
            depth = len(line) - len(line.lstrip("#"))
            level = 0 if level and depth <= level else level
            heading = NOTES_HEADING.match(line)
            if heading and not level:
                level = depth
                notes.append({"heading": heading.group(2).strip(), "text": ""})
                continue
        if level:
            notes[-1]["text"] += line + "\n"
    return tables, [{**note, "text": note["text"].strip()} for note in notes if note["text"].strip()]


# ---------------------------------------------------------------------- the whole view


def build_data_model(
    git: Git, config: Config, base_sha: str | None, plan: Plan | None, plan_only: bool, include_untracked: bool
) -> dict | None:
    """None when the branch and the plan leave the schema alone."""

    def is_model(path: str) -> bool:
        return path.endswith(".py") and matches_any(path, config.data_model.models) and not config.is_excluded(path)

    def is_migration(path: str) -> bool:
        return path.endswith(".py") and matches_any(path, config.data_model.migrations)

    def read(path: str) -> str:
        return (config.repo_root / path).read_text(encoding="utf-8", errors="replace")

    before: dict[str, Table] = {}
    for path in git.files_containing(MARKER, base_sha) if base_sha else []:
        if is_model(path):
            before.update(extract_tables(git.show(base_sha, path), path))

    tables: list[dict] = []
    migrations: list[dict] = []
    if not plan_only and base_sha:
        present, deleted = git.changed_files(base_sha, include_untracked)
        after: dict[str, Table] = {}
        for path in sorted(set(git.files_containing(MARKER)) | set(present)):
            if is_model(path) and (config.repo_root / path).is_file():
                after.update(extract_tables(read(path), path))
        tables = diff_tables(before, after)
        for path in filter(is_migration, present):
            status = "modified" if git.show(base_sha, path) else "added"
            migrations.append(parse_migration(read(path), path, status))
        migrations += [parse_migration(git.show(base_sha, p), p, "deleted") for p in filter(is_migration, deleted)]
        migrations = _oldest_first(migrations)

    planned: list[dict] = []
    notes: list[dict] = []
    if plan:
        plan_tables, notes = _plan_sections(plan.text)
        planned = diff_tables(before, plan_tables, partial=True)
        named = set(plan_tables) | {
            word for note in notes for token in re.findall(r"`([^`]+)`", note["text"]) for word in re.split(r"\W+", token)
        }
        for table in tables:
            table["plan"] = "planned" if table["name"] in named else "unplanned"
        built = {table["name"] for table in tables}
        for table in planned if not plan_only else []:
            table["plan"] = "built" if table["name"] in built else "missing"
    if not (tables or migrations or planned or notes):
        return None
    return {
        "tables": tables, "migrations": migrations, "planned": planned, "notes": notes,
        "warnings": _warnings(tables, migrations),
    }
