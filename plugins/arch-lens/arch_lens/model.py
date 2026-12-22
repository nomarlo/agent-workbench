"""One run's model: nodes, edges and flows in one schema (schema/model.schema.json).

Extractors contribute nodes and edges; this module merges them, lays the plan over the
as-built delta and marks the edges that break the layer order. The page draws the flows and
the data model; the plan overlay and the violations are reported on stdout.
"""

from __future__ import annotations

from arch_lens.config import Config
from arch_lens.git import Git
from arch_lens.plan import Plan, same_file
from arch_lens.data_model import build_data_model
from arch_lens.python_extractor import PythonCodebase
from arch_lens.python_flows import FlowExtractor

TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")


class ModelBuilder:
    def __init__(self, config: Config):
        self.config = config
        self.nodes: list[dict] = []
        self.by_path: dict[str, dict] = {}
        self.edges: list[dict] = []

    def lane_of(self, path: str, lang: str) -> str:
        layer = self.config.layer_of(path)
        if layer:
            return layer
        return self.config.group_of(path) if lang == "ts" else "other"

    def add_node(self, path: str, build: str, lang: str, **extra) -> dict:
        if path in self.by_path:
            node = self.by_path[path]
            if build == "changed":
                node["build"] = "changed"
            node.update({k: v for k, v in extra.items() if v is not None})
            return node
        node = {
            "id": f"n{len(self.nodes)}",
            "path": path,
            "label": extra.pop("label", None) or path.rsplit("/", 1)[-1],
            "layer": extra.pop("layer", None) or self.lane_of(path, lang),
            "group": extra.pop("group", None) or ("external" if build == "external" else self.config.group_of(path)),
            "lang": lang,
            "build": build,
            "plan": None,
        }
        node.update({k: v for k, v in extra.items() if v is not None})
        self.nodes.append(node)
        self.by_path[path] = node
        return node

    def add_edge(self, source: dict, target: dict, kind: str, label: str = "", **extra):
        if source["id"] == target["id"]:
            return
        for edge in self.edges:
            if edge["f"] == source["id"] and edge["t"] == target["id"] and edge["kind"] == kind:
                return
        self.edges.append({"f": source["id"], "t": target["id"], "kind": kind, "label": label, **extra})


def _python_part(builder: ModelBuilder, codebase: PythonCodebase, changed: list[str]):
    changed_py = [path for path in changed if codebase.owns(path)]
    changed_modules = {codebase.module_of(path): path for path in changed_py}
    for path in changed_py:
        source = builder.by_path[path]
        for module, label in codebase.internal_imports(path):
            # longest match: a changed package's __init__ is a prefix of every module in it, and
            # would otherwise swallow the imports of its siblings
            owner = max(
                (m for m in changed_modules if m and (module == m or module.startswith(m + "."))),
                key=len, default=None,
            )
            exact = codebase.path_of(module)
            target_path = changed_modules[owner] if owner and (owner == module or not exact) else None
            if target_path is None:
                target_path = exact
                if not target_path:
                    continue
                if target_path.endswith("__init__.py") and module not in codebase.python.collapse_imports:
                    continue  # a package re-export hub says nothing about the design
                builder.add_node(target_path, "reused", "py", label=module)
            builder.add_edge(source, builder.by_path[target_path], "import", label)


def _typescript_part(builder: ModelBuilder, graph: dict):
    id_of_ts = {}
    for ts_node in graph["nodes"]:
        path = ts_node["id"]
        if ts_node.get("external"):
            node = builder.add_node(f"external:{ts_node['label']}", "external", "ext",
                                    label=ts_node["label"], layer="external", group="external")
        else:
            node = builder.add_node(
                path,
                "changed" if ts_node.get("changed") else "reused",
                "ts",
                label=ts_node.get("label"),
                group=ts_node.get("pkg"),
                ts={k: ts_node.get(k) for k in ("distance", "hub", "seed", "viaPort", "inDelta") if ts_node.get(k) is not None},
            )
        id_of_ts[path] = node
    for edge in graph["edges"]:
        source, target = id_of_ts.get(edge["from"]), id_of_ts.get(edge["to"])
        if not source or not target:
            continue
        symbols = edge.get("symbols", [])
        label = ", ".join(s["symbol"] for s in symbols[:2]) + (f" +{len(symbols) - 2}" if len(symbols) > 2 else "")
        builder.add_edge(source, target, edge["kind"], label, symbols=symbols, sites=edge.get("sites", [])[:12])


def _plan_overlay(builder: ModelBuilder, plan: Plan):
    for node in builder.nodes:
        if node["build"] == "changed":
            node["plan"] = "planned" if any(same_file(node["path"], p) for p in plan.files) else "unplanned"
    for piece in sorted(plan.files):
        # a test or a migration is never a node, so its absence here says nothing
        if builder.config.is_excluded(piece) or any(same_file(n["path"], piece) for n in builder.nodes):
            continue
        builder.add_node(piece, "missing", "ts" if piece.endswith(TS_SUFFIXES) else "py", plan="missing")


def _deletions(deleted: list[str], plan: Plan | None) -> list[dict]:
    """Files the branch deletes, against the deletions the plan declares. `missing` is a file the
    plan deletes and the branch still has."""
    if plan is None:
        return [{"path": path, "plan": None} for path in deleted]
    out = [
        {"path": path, "plan": "planned" if any(same_file(path, piece) for piece in plan.deletions) else "unplanned"}
        for path in deleted
    ]
    kept = [piece for piece in sorted(plan.deletions) if not any(same_file(path, piece) for path in deleted)]
    return out + [{"path": piece, "plan": "missing"} for piece in kept]


def _mark_violations(builder: ModelBuilder) -> int:
    by_id = {n["id"]: n for n in builder.nodes}
    count = 0
    for edge in builder.edges:
        if edge["kind"] not in ("import", "call", "port"):
            continue
        source_rank = builder.config.rank_of(by_id[edge["f"]]["layer"])
        target_rank = builder.config.rank_of(by_id[edge["t"]]["layer"])
        if source_rank is not None and target_rank is not None and source_rank > target_rank:
            edge["violation"] = True
            count += 1
    return count


def _in_scope(config: Config, path: str) -> bool:
    if config.is_excluded(path):
        return False
    def under(root: str) -> bool:
        root = root.strip("/")
        return root in ("", ".") or path.startswith(root + "/")

    if config.python and path.endswith(".py"):
        return under(config.python.root)
    if config.typescript and path.endswith(TS_SUFFIXES):
        return under(config.typescript.root) and not path.endswith(".d.ts")
    return False


def build_model(
    config: Config,
    *,
    base: str | None,
    plan: Plan | None,
    plan_only: bool,
    include_untracked: bool,
    ts_graph_loader=None,
    extra_flows: list[dict] | None = None,
    slug: str | None = None,
    sketches: list[dict] | None = None,
) -> dict:
    git = Git(config.repo_root)
    builder = ModelBuilder(config)
    flows: list[dict] = []
    base_ref = base_sha = None
    changed: list[str] = []
    deleted: list[str] = []
    dropped_flows: list[str] = []

    try:
        base_ref, base_sha = git.resolve_base(base or config.base)
    except RuntimeError:
        if not plan_only:
            raise
    data_model = build_data_model(git, config, base_sha, plan, plan_only, include_untracked)
    if not plan_only:
        present, gone = git.changed_files(base_sha, include_untracked)
        changed = [p for p in present if _in_scope(config, p)]
        deleted = [p for p in gone if _in_scope(config, p)]
        for path in changed:
            lang = "ts" if path.endswith(TS_SUFFIXES) else "py"
            builder.add_node(path, "changed", lang)

        if config.python:
            codebase = PythonCodebase(config)
            _python_part(builder, codebase, changed)
            python_flows, dropped_flows = FlowExtractor(codebase, lambda p: builder.lane_of(p, "py")).build(changed)
            flows += python_flows
        if config.typescript and ts_graph_loader and any(p.endswith(TS_SUFFIXES) for p in changed):
            graph = ts_graph_loader(base_sha, changed)
            if graph:
                _typescript_part(builder, graph)
                flows += [dict(flow, source="typescript") for flow in graph.get("flows", [])]

    if plan:
        _plan_overlay(builder, plan)
    violations = _mark_violations(builder)

    info = git.describe()
    lanes = [layer.name for layer in config.layers]
    for node in builder.nodes:
        if node["layer"] not in lanes and node["layer"] not in ("other", "external"):
            lanes.append(node["layer"])
    lanes += ["other", "external"]
    return {
        "project": config.name,
        "slug": slug or (plan.path.stem if plan else info["branch"]) or "branch",
        "branch": info["branch"],
        "head": info["head"],
        "base": None if plan_only else base_ref,
        "base_sha": base_sha[:10] if base_sha and not plan_only else None,
        "plan": str(plan.path) if plan else None,
        "plan_only": plan_only,
        "has_plan": bool(plan and (plan.files or plan.deletions)),
        "lanes": [lane for lane in lanes if any(n["layer"] == lane for n in builder.nodes)],
        "nodes": builder.nodes,
        "edges": builder.edges,
        "violations": violations,
        "flows": (extra_flows or []) + flows,
        "dropped_flows": dropped_flows,
        "plan_flows": plan.flows if plan else [],
        "deletions": [] if plan_only else _deletions(deleted, plan),
        "data_model": data_model,
        "sketches": sketches or [],
        "overview": {k: v for k, v in config.overview.items() if k in ("l1", "l2") and v},
    }
