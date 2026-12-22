"""arch-lens.toml: everything the extractors used to hard-code about one codebase.

The engine knows nothing about a particular repository. Layers, source roots, what counts
as an entrypoint, which calls cross a process boundary: all of it is read from here, with
defaults that describe a conventional layered Python web backend.
"""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_EXCLUDE = [
    "**/migrations/**",
    "**/node_modules/**",
    "**/build/**",
    "**/dist/**",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/test_*.py",
    "**/*_test.py",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*.stories.*",
]

DEFAULT_FLOW_STOPLIST = [
    "logger", "logging", "len", "str", "int", "float", "bool", "list", "dict", "set",
    "tuple", "print", "isinstance", "getattr", "setattr", "hasattr", "super", "uuid",
    "uuid4", "timezone", "datetime", "re", "json", "typing", "sorted", "min", "max",
    "range", "enumerate", "zip", "any", "all",
]


def glob_to_regex(pattern: str) -> re.Pattern:
    """`**/` spans zero or more directories, `*` stays inside one segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def matches_any(path: str, patterns: list[str]) -> bool:
    return any(glob_to_regex(pattern).match(path) for pattern in patterns)


@dataclass
class Layer:
    name: str
    paths: list[str]
    rank: int | None = None


@dataclass
class MethodEntry:
    paths: list[str]
    methods: list[str]


@dataclass
class FlowTrigger:
    """Who starts the flows rooted in these files, when "client" is too vague to be useful."""

    paths: list[str]
    label: str
    stereo: str = "trigger"


@dataclass
class HttpTarget:
    """Names the system on the other side of an HTTP call by a regex over the calling file's
    path, then over its text."""

    label: str
    pattern: str


@dataclass
class PythonFlows:
    entry_paths: list[str] = field(
        default_factory=lambda: ["**/views/*.py", "**/views.py", "**/tasks/*.py", "**/tasks.py"]
    )
    # only the decorated functions of these files are entrypoints: they also hold helpers
    decorated_paths: list[str] = field(
        default_factory=lambda: [
            "main.py", "**/main.py", "**/api.py", "**/routes.py", "**/routers/**", "**/webhooks/**", "**/webhooks.py",
            "**/worker.py", "**/workers/**", "**/*_worker.py", "**/consumers.py", "**/entrypoints/**",
        ]
    )
    entry_scope: str = "group"
    entry_decorators: list[str] = field(default_factory=lambda: ["api_view", "route", "actor", "task", "subscriber"])
    entry_methods: list[str] = field(default_factory=lambda: ["get", "post", "put", "patch", "delete"])
    method_entries: list[MethodEntry] = field(default_factory=list)
    command_paths: list[str] = field(default_factory=lambda: ["**/commands/*.py"])
    command_functions: list[str] = field(default_factory=lambda: ["Command.handle", "main"])
    command_label: str = "operator"
    triggers: list[FlowTrigger] = field(default_factory=list)
    queue_decorators: list[str] = field(default_factory=lambda: ["actor", "task", "subscriber"])
    queue_call_suffixes: list[str] = field(default_factory=lambda: [".send", ".delay"])
    publish_patterns: list[str] = field(default_factory=lambda: [r"(?i)(publisher|broker)\.publish$"])
    queue_label: str = "queue"
    orm_markers: list[str] = field(default_factory=lambda: [".objects."])
    orm_patterns: list[str] = field(
        default_factory=lambda: [
            r"\.\w+_objects\.",
            r"(^|\.)_?(db_)?session\.(execute|scalars?|get|add|add_all|delete|commit|flush|merge|refresh|rollback)$",
        ]
    )
    db_label: str = "database"
    http_clients: list[str] = field(
        default_factory=lambda: ["requests.", "httpx.", "self._client.", "self.client.", "self._http.", "self.http."]
    )
    http_label: str = "external API"
    http_targets: list[HttpTarget] = field(default_factory=list)
    skip_paths: list[str] = field(default_factory=list)
    stoplist: list[str] = field(default_factory=lambda: list(DEFAULT_FLOW_STOPLIST))
    max_depth: int = 10
    max_steps: int = 70
    max_total_steps: int = 160
    max_flows: int = 10

    def __post_init__(self):
        if self.entry_scope not in ("group", "all"):
            raise ValueError(f'entry_scope is "group" or "all", not {self.entry_scope!r}')


@dataclass
class PythonConfig:
    root: str
    packages: list[str]
    ignore_imports: list[str] = field(default_factory=list)
    collapse_imports: list[str] = field(default_factory=list)
    string_imports: list[str] = field(default_factory=lambda: ["include"])
    flows: PythonFlows = field(default_factory=PythonFlows)


@dataclass
class TsExternal:
    id: str
    label: str
    file: str
    name: str
    kind: str = "external"


@dataclass
class TypeScriptConfig:
    root: str
    src_dir: str = "src"
    tsconfig: str = "tsconfig.json"
    scope_packages: list[str] = field(default_factory=list)
    ignore: list[str] = field(default_factory=list)
    externals: list[TsExternal] = field(default_factory=list)
    hops: int = 2
    in_hops: int = 1
    anchor_hops: int = 1
    max_callers: int = 8
    max_flows: int = 8
    depth: int = 8


@dataclass
class PlanConfig:
    changes_heading: str = "Changes by layer"
    prefixes: dict[str, str] = field(default_factory=dict)


@dataclass
class DataModelConfig:
    """Where SQLAlchemy models (classes with `__tablename__`) and alembic revisions live."""

    models: list[str] = field(default_factory=lambda: ["**/*.py"])
    migrations: list[str] = field(
        default_factory=lambda: ["**/alembic/versions/*.py", "**/migrations/versions/*.py"]
    )


@dataclass
class Config:
    repo_root: Path
    name: str
    base: str | None
    layers: list[Layer]
    group_patterns: list[str]
    exclude: list[str]
    python: PythonConfig | None
    typescript: TypeScriptConfig | None
    plan: PlanConfig
    overview: dict[str, str]
    data_model: DataModelConfig = field(default_factory=DataModelConfig)

    def layer_of(self, path: str) -> str | None:
        for layer in self.layers:
            if matches_any(path, layer.paths):
                return layer.name
        return None

    def rank_of(self, layer_name: str) -> int | None:
        for layer in self.layers:
            if layer.name == layer_name:
                return layer.rank
        return None

    def group_of(self, path: str) -> str:
        for pattern in self.group_patterns:
            match = re.search(pattern, path)
            if match:
                return match.group(1)
        return path.split("/", 1)[0] if "/" in path else "root"

    def is_excluded(self, path: str) -> bool:
        """Never a node. Migrations have their own view (the Data model tab)."""
        return matches_any(path, self.exclude + self.data_model.migrations)


def _build(cls, raw: dict | None, **overrides):
    raw = dict(raw or {})
    raw.update(overrides)
    known = cls.__dataclass_fields__
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise ValueError(f"unknown keys for {cls.__name__}: {', '.join(unknown)}")
    return cls(**raw)


def _drop_retired_keys(raw: dict):
    """Keys that only fed the views removed in 0.2.0. A config that still has them keeps working."""
    retired = ["[[externals]]"] if raw.pop("externals", None) else []
    if any([layer.pop("color", None) for layer in raw.get("layers", [])]):
        retired.append("layers.color")
    if raw.get("plan", {}).pop("interface_heading", None):
        retired.append("plan.interface_heading")
    if retired:
        print(f"[arch-lens] config keys no longer used, ignored: {', '.join(retired)}", file=sys.stderr)


def load_config(path: Path, repo_root: Path) -> Config:
    raw = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    _drop_retired_keys(raw)
    project = raw.get("project", {})

    python = None
    if "python" in raw:
        python_raw = dict(raw["python"])
        flows_raw = dict(python_raw.pop("flows", {}))
        method_entries = [_build(MethodEntry, entry) for entry in flows_raw.pop("method_entries", [])]
        triggers = [_build(FlowTrigger, entry) for entry in flows_raw.pop("triggers", [])]
        http_targets = [_build(HttpTarget, entry) for entry in flows_raw.pop("http_targets", [])]
        flows = _build(
            PythonFlows, flows_raw, method_entries=method_entries, triggers=triggers, http_targets=http_targets
        )
        if "stoplist_extra" in python_raw:
            flows.stoplist += python_raw.pop("stoplist_extra")
        python = _build(PythonConfig, python_raw, flows=flows)

    typescript = None
    if "typescript" in raw:
        ts_raw = dict(raw["typescript"])
        externals = [_build(TsExternal, entry) for entry in ts_raw.pop("externals", [])]
        typescript = _build(TypeScriptConfig, ts_raw, externals=externals)

    return Config(
        repo_root=repo_root,
        name=project.get("name", repo_root.name),
        base=project.get("base"),
        layers=[_build(Layer, entry) for entry in raw.get("layers", [])],
        group_patterns=raw.get("groups", {}).get("patterns", []),
        exclude=project.get("exclude", DEFAULT_EXCLUDE),
        python=python,
        typescript=typescript,
        plan=_build(PlanConfig, raw.get("plan")),
        overview=raw.get("overview", {}),
        data_model=_build(DataModelConfig, raw.get("data_model")),
    )
