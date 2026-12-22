"""Flows: sequence diagrams walked from a codebase's entrypoints through its call graph.

An entrypoint is an HTTP handler, a queue consumer or a command. The walk follows every call
the codebase can resolve and stops at the process boundaries the config names: the database,
a queue (it goes on in the consumer) and HTTP. A call on an abstract class hops to the class
that implements it when there is exactly one candidate.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from arch_lens.config import FlowTrigger, PythonFlows, matches_any
from arch_lens.python_ast import (
    GENERIC_REQUEST_METHODS,
    HTTP_VERBS,
    Call,
    Decorator,
    FunctionInfo,
    is_class_name,
    last_segment,
)
from arch_lens.python_extractor import PythonCodebase, Symbol

PLACEHOLDER = re.compile(r"^\{[\w.]+\}$")
AMBIGUOUS_SESSION_CALLS = {"get", "delete"}  # an ORM session has them, and so does an HTTP one


def unique_labels(paths: list[str]) -> dict[str, str]:
    """Basenames, qualified by as many parent folders as it takes to tell two files apart."""
    labels = {path: path.rsplit("/", 1)[-1] for path in paths}
    for depth in range(2, 6):
        seen: dict[str, int] = {}
        for label in labels.values():
            seen[label] = seen.get(label, 0) + 1
        clashing = [path for path, label in labels.items() if seen[label] > 1]
        if not clashing:
            break
        for path in clashing:
            labels[path] = "/".join(path.split("/")[-depth:])
    return labels


class FlowExtractor:
    def __init__(self, codebase: PythonCodebase, layer_of):
        self.codebase = codebase
        self.config: PythonFlows = codebase.python.flows
        self.layer_of = layer_of
        self._consumers: dict[str, Symbol] | None = None

    # ------------------------------------------------------------------ entrypoints

    def is_consumer(self, info: FunctionInfo) -> bool:
        return any(marker in d.name for d in info.decorators for marker in self.config.queue_decorators)

    def _route(self, path: str, decorator: Decorator) -> str | None:
        """`POST /orders/{id}` for a routing decorator that carries its path."""
        receiver, _, verb = decorator.name.rpartition(".")
        if not receiver or verb not in HTTP_VERBS | {"route", "api_route"}:
            return None
        routers = self.codebase.module(path).routers
        if receiver not in routers and not decorator.arg.startswith("/"):
            return None
        route = decorator.arg
        if decorator.arg_is_name:
            route = self.codebase.constant(path, route) or "{" + route + "}"
        prefix = routers.get(receiver, "")
        if PLACEHOLDER.match(prefix):
            prefix = self.codebase.constant(path, prefix.strip("{}")) or prefix
        verbs = [verb] if verb in HTTP_VERBS else decorator.methods or ["get"]
        return f"{'|'.join(v.upper() for v in verbs)} {prefix}{route}"

    def _http_or_queue_entry(self, path: str, name: str, info: FunctionInfo) -> dict | None:
        flows = self.config
        bare = last_segment(name)
        if bare.startswith("_") or any(arg[0] in ("view_func", "func") for arg in info.args):
            return None
        if self.is_consumer(info):
            queue = next((d.arg for d in info.decorators if d.arg and self._marked(d, flows.queue_decorators)), "")
            return {"kind": "queue", "call": f"consume {queue}" if queue else bare, "label": self._label(name)}
        for decorator in info.decorators:
            route = self._route(path, decorator)
            if route:
                return {"kind": "http", "call": route, "label": route}
        in_entry_file = matches_any(path, flows.entry_paths)
        is_method_entry = "." in name and any(
            matches_any(path, entry.paths) and bare in entry.methods for entry in flows.method_entries
        )
        is_handler = in_entry_file and ("." not in name or bare in flows.entry_methods)
        if is_method_entry or is_handler or any(self._marked(d, flows.entry_decorators) for d in info.decorators):
            is_verb = "." in name and bare in HTTP_VERBS
            return {"kind": "http", "call": bare.upper() if is_verb else "request", "label": self._label(name)}
        return None

    @staticmethod
    def _marked(decorator: Decorator, markers: list[str]) -> bool:
        return any(marker in decorator.name for marker in markers)

    def _label(self, name: str) -> str:
        if "." not in name:
            return name
        owner, method = name.split(".", 1)
        return f"{method.upper()} {owner}" if method in self.config.entry_methods else f"{owner}.{method}()"

    def _command_entry(self, path: str) -> tuple[Symbol, str] | None:
        """The function a command module runs and how an operator types it. A module that only
        re-exports `main` is labelled with its own name, since that is the one people run."""
        for name in self.config.command_functions:
            if "." in name:
                if name in self.codebase.module(path).functions:
                    return (path, name), f"manage.py {Path(path).stem}"
                continue
            found = self.codebase.find_function(path, name)
            if found:
                return found, f"python -m {self.codebase.module_of(path)}"
        return None

    def _entries(self, changed: set[str]) -> list[tuple[Symbol, dict]]:
        flows, config = self.config, self.codebase.config
        groups = {config.group_of(path) for path in changed}
        entries: dict[Symbol, dict] = {}
        for path in self.codebase.source_files():
            if flows.entry_scope == "group" and config.group_of(path) not in groups:
                continue
            if matches_any(path, flows.command_paths):
                command = self._command_entry(path)
                if command:
                    entries[command[0]] = {"kind": "cli", "call": command[1], "label": command[1]}
                continue
            is_method_file = path in changed and any(matches_any(path, e.paths) for e in flows.method_entries)
            if path.endswith("__init__.py") or not (
                is_method_file or matches_any(path, flows.entry_paths) or matches_any(path, flows.decorated_paths)
            ):
                continue
            for name, info in self.codebase.module(path).functions.items():
                entry = self._http_or_queue_entry(path, name, info)
                if entry:
                    entries.setdefault((path, name), entry)
        return list(entries.items())

    def consumer_of(self, message: str | None) -> Symbol | None:
        """The function consuming a message class: the one whose parameter is annotated with it."""
        if self._consumers is None:
            consumers = [
                (path, name) for path in self.codebase.source_files()
                for name, info in self.codebase.module(path).functions.items() if self.is_consumer(info)
            ]
            # a dead-letter handler takes the same message; the real consumer comes first
            consumers.sort(key=lambda c: "dead_letter" in c[1] or "dlq" in c[1])
            self._consumers = {}
            for path, name in consumers:
                for _, annotation in self.codebase.module(path).functions[name].args:
                    self._consumers.setdefault(last_segment(annotation), (path, name))
        return self._consumers.get(message or "")

    def _trigger(self, path: str, kind: str) -> FlowTrigger:
        for trigger in self.config.triggers:
            if matches_any(path, trigger.paths):
                return trigger
        label, stereo = {
            "queue": (self.config.queue_label, "delivery"),
            "cli": (self.config.command_label, "command line"),
        }.get(kind, ("client", "trigger"))
        return FlowTrigger(paths=[], label=label, stereo=stereo)

    def _walk(self, changed: set[str], path: str, name: str, entry: dict) -> dict | None:
        """The step budget goes to the shallow calls first: a plain depth-first walk spends it
        inside the entrypoint's first call and never draws its last ones. So the walk is repeated
        one file-hop deeper while it fits, and what is left over goes to the next level."""
        trigger = self._trigger(path, entry["kind"])
        fitting = None
        for limit in range(self.config.max_depth + 1):
            walk = FlowWalk(self, changed, limit)
            flow = walk.run(path, name, entry, trigger)
            if walk.is_full():
                if fitting:
                    walk = FlowWalk(self, changed, limit - 1, spare=fitting.budget_left())
                    flow = walk.run(path, name, entry, trigger)
                if flow:
                    flow["truncated"] = True
                return flow
            if not walk.reached_limit:
                return flow
            fitting = walk
        return flow

    # ------------------------------------------------------------------ all the flows

    def build(self, changed_files: list[str]) -> tuple[list[dict], list[str]]:
        """-> (flows, most relevant first; labels of the flows past `max_flows`)."""
        changed = {path for path in changed_files if self.codebase.owns(path)}
        if not changed:
            return [], []
        by_shape: dict[str, dict] = {}
        for (path, name), entry in self._entries(changed):
            flow = self._walk(changed, path, name, entry)
            if flow is None:
                continue
            shape = json.dumps(flow["steps"][1:], sort_keys=True)
            if shape in by_shape:
                by_shape[shape]["label"] += " / " + flow["label"]
            else:
                by_shape[shape] = flow
        ranked = sorted(by_shape.values(), key=lambda f: (-f["touched"], -len(f["steps"]), f["label"]))
        for flow in ranked:
            flow.pop("touched")
        cap = self.config.max_flows
        return ranked[:cap], [flow["label"] for flow in ranked[cap:]]


class FlowWalk:
    """One entrypoint's walk: participants are files and boundaries, steps are calls."""

    def __init__(self, extractor: FlowExtractor, changed: set[str], limit: int, spare: tuple[int, int] = (0, 0)):
        """`limit`: the file hops walked in full. `spare`: the (public, total) steps the next
        level may use."""
        self.limit = limit
        self.spare_public, self.spare_total = spare
        self.reached_limit = False
        self.in_spare_level = False
        self.seen_in_spare_level: set[Symbol] = set()
        self.extractor = extractor
        self.codebase = extractor.codebase
        self.config = extractor.config
        self.changed = changed
        self.parts: dict[str, dict] = {}
        self.steps: list[dict] = []
        self.seen: set[Symbol] = set()

    def run(self, path: str, name: str, entry: dict, trigger: FlowTrigger) -> dict | None:
        info = self.codebase.module(path).functions[name]
        source = self._participant("__trigger__", trigger.label, "external", trigger.stereo, side="L")
        self._step(source, self._code(path), entry["call"], entry["kind"], info.args)
        self._descend(path, name, 0, {})
        touched = sum(1 for key in self.parts if key in self.changed)
        if len(self.steps) < 2 or not touched:
            return None
        labels = unique_labels([key for key, part in self.parts.items() if not part["ext"]])
        for key, label in labels.items():
            self.parts[key]["label"] = label
        return {
            "id": f"{path}#{name}",
            "label": entry["label"],
            "source": "python",
            "touched": touched,
            "parts": {part["id"]: {k: v for k, v in part.items() if k != "id"} for part in self.parts.values()},
            "order": [part["id"] for part in self.parts.values()],
            "steps": self.steps,
        }

    # ------------------------------------------------------------------ participants and steps

    def _participant(self, key: str, label: str, layer: str, stereo: str, side: str | None = None) -> str:
        if key not in self.parts:
            self.parts[key] = {
                "id": f"p{len(self.parts)}", "label": label, "layer": layer, "stereo": stereo, "ext": side is not None,
                **({"side": side} if side else {}),
            }
        return self.parts[key]["id"]

    def _code(self, path: str) -> str:
        layer = self.extractor.layer_of(path)
        module = self.codebase.module(path)
        if any(self.extractor.is_consumer(info) for info in module.functions.values()):
            stereo = "queue consumer"
        elif module.classes and all(info.abstract for info in module.classes.values()):
            stereo = f"port · {layer}"
        else:
            stereo = layer
        return self._participant(path, path, layer, stereo)

    def _step(
        self, source: str, target: str, call: str, kind: str, args: list | None = None, ret: str = "", is_private: bool = False
    ) -> dict:
        step = {"f": source, "t": target, "call": call, "args": args or [], "ret": ret, "kind": kind}
        if is_private:
            step["priv"] = True
        self.steps.append(step)
        if self.in_spare_level:
            self.spare_total -= 1
            self.spare_public -= not is_private
        return step

    def budget_left(self) -> tuple[int, int]:
        """Private helpers are hidden by default in the page, so they get their own, larger budget."""
        public = sum(1 for step in self.steps if not step.get("priv"))
        return self.config.max_steps - public, self.config.max_total_steps - len(self.steps)

    def is_full(self) -> bool:
        return min(self.budget_left()) <= 0

    def _stops_here(self) -> bool:
        return self.is_full() or (self.in_spare_level and min(self.spare_public, self.spare_total) <= 0)

    # ------------------------------------------------------------------ the walk

    def _descend(self, path: str, name: str, depth: int, values: dict[str, str]):
        """`values`: the string arguments of the call that led here, for a generic
        `_request(method, url)` helper whose verb and URL only its caller knows."""
        if depth > self.limit:
            self.reached_limit = True
        if depth > self.limit + 1:
            return
        outer, self.in_spare_level = self.in_spare_level, depth > self.limit
        if not self._stops_here():
            self._walk_calls(path, name, depth, values)
        self.in_spare_level = outer

    def _walk_calls(self, path: str, name: str, depth: int, values: dict[str, str]):
        # the spare level may stop halfway through a function, so it does not count as drawn
        seen = self.seen_in_spare_level if self.in_spare_level else self.seen
        first_visit = (path, name) not in self.seen | seen
        seen.add((path, name))
        info = self.codebase.module(path).functions[name]
        source = self._code(path)
        requests: set[str] = set()
        for call in info.calls:
            if self._stops_here():
                return
            if call.name.split(".")[0] in self.config.stoplist:
                continue
            target = self.codebase.resolve_function(
                path, call.name, name.split(".")[0] if "." in name else None, info.local_types
            )
            if target is None:
                request = self._http_request(call, values)
                if request is not None:
                    if request not in requests:
                        requests.add(request)
                        self._http(path, name, source, request)
                    continue
            if first_visit:  # a helper called again shows its requests, not its whole walk
                self._follow(path, name, source, call, target, info, depth)

    def _follow(
        self, path: str, name: str, source: str, call: Call, target: Symbol | None, info: FunctionInfo, depth: int
    ):
        if self._is_orm(call):
            database = self._participant("__db__", self.config.db_label, "infra", "DB", side="R")
            self._step(source, database, re.sub(r"^self\._?|^_", "", call.name), "orm")
            return
        if target is None:
            self._enqueue(path, name, source, call, info, depth)
            return
        target_path, target_name = target
        if matches_any(target_path, self.config.skip_paths):
            return
        target_info = self.codebase.module(target_path).functions[target_name]
        method = last_segment(target_name)
        is_private = method.startswith("_") and target_path == path
        self._step(source, self._code(target_path), method, "fn", target_info.args, target_info.returns, is_private)
        next_depth = depth if target_path == path else depth + 1
        if target_info.abstract and "." in target_name:
            self._implementation(target_path, target_name, next_depth)
        else:
            self._descend(target_path, target_name, next_depth, self._values(call, target_info))

    def _implementation(self, contract_path: str, contract_name: str, depth: int):
        class_name, method = contract_name.split(".", 1)
        port = self._code(contract_path)
        found = self.codebase.implementations((contract_path, class_name), self.changed)
        if len(found) != 1:
            if not found:
                return
            names = " · ".join(name for _, name in found[:4]) + (" · …" if len(found) > 4 else "")
            is_changed = found[0][0] in self.changed  # `implementations` then returns only changed ones
            followed = f" (drawn: {found[0][1]})" if is_changed else ""
            self.steps.append({"ctl": "note", "f": port, "t": port, "text": f"implementations: {names}{followed}"})
            if not is_changed:
                return
        target = self.codebase.find_method(found[0], method)
        if target and not self.codebase.module(target[0]).functions[target[1]].abstract:
            self._step(port, self._code(target[0]), f"{found[0][1]}.{method}", "impl")
            self._descend(*target, depth, {})

    @staticmethod
    def _values(call: Call, info: FunctionInfo) -> dict[str, str]:
        values = dict(zip([name for name, _ in info.args], call.args))
        values.update(call.kwargs)
        return {name: value for name, value in values.items() if value and not PLACEHOLDER.match(value)}

    # ------------------------------------------------------------------ boundaries

    def _is_orm(self, call: Call) -> bool:
        if any(marker in call.name + "." for marker in self.config.orm_markers):
            return True
        if not any(re.search(pattern, call.name) for pattern in self.config.orm_patterns):
            return False
        is_url = bool(call.args and call.args[0] and not PLACEHOLDER.match(call.args[0])) or "url" in call.kwargs
        return not (last_segment(call.name) in AMBIGUOUS_SESSION_CALLS and is_url)

    def _enqueue(self, path: str, name: str, source: str, call: Call, info: FunctionInfo, depth: int):
        consumer, label, args = None, "", []
        if any(re.search(pattern, call.name) for pattern in self.config.publish_patterns):
            consumer = self.extractor.consumer_of(call.message)
            label, args = "publish", [[call.message, ""]] if call.message else []
        else:
            suffix = next((s for s in self.config.queue_call_suffixes if call.name.endswith(s)), None)
            if suffix:
                enclosing = name.split(".")[0] if "." in name else None
                consumer = self.codebase.resolve_function(
                    path, call.name.removesuffix(suffix), enclosing, info.local_types
                )
            if consumer is None:
                return
            label = f"{last_segment(consumer[1])} (enqueue)"
            args = self.codebase.module(consumer[0]).functions[consumer[1]].args
        broker = self._participant("__queue__", self.config.queue_label, "infra", "broker", side="R")
        self._step(source, broker, label, "queue", args)
        if consumer:
            delivered = "deliver" if label != "publish" else f"deliver → {last_segment(consumer[1])}"
            self._step(broker, self._code(consumer[0]), delivered, "queue")
            if consumer not in self.seen:
                self._descend(*consumer, depth + 1, {})

    def _http_request(self, call: Call, values: dict[str, str]) -> str | None:
        """`POST host/path` for a call on a configured HTTP client, None for any other call. On an
        attribute (`self._client.`) only the request methods count: the name proves little."""
        prefix = next((client for client in self.config.http_clients if call.name.startswith(client)), None)
        if prefix is None or is_class_name(call.name):
            return None
        method = last_segment(call.name)
        if method in HTTP_VERBS:
            verb, url = method.upper(), (call.args or [""])[0]
        elif method in GENERIC_REQUEST_METHODS:
            verb, url = (call.args or [""])[0] or call.kwargs.get("method", ""), (call.args + ["", ""])[1]
        else:
            return None if prefix.startswith("self.") else "HTTP"
        text = f"{verb} {url or call.kwargs.get('url', '')}".strip()
        for name, value in values.items():
            text = text.replace("{" + name + "}", value)
        return re.sub(r"https?://", "", text) or "HTTP"

    def _http(self, path: str, name: str, source: str, request: str):
        label = self._http_label(path)
        api = self._participant(f"__http__{label}", label, "external", "external API", side="R")
        step = self._step(source, api, request, "http")
        keys = self._wire_keys(path, name)
        if keys:
            step["wire"] = "{" + ", ".join(keys) + "}"

    def _http_label(self, path: str) -> str:
        text = (self.codebase.repo_root / path).read_text(encoding="utf-8", errors="replace")
        for subject in (path, text):
            for target in self.config.http_targets:
                if re.search(target.pattern, subject):
                    return target.label
        return self.config.http_label

    def _wire_keys(self, path: str, name: str) -> list[str] | None:
        """The payload of a request: the caller's own dict or `asdict(...)`, or the one built by
        a helper of the same module (`json=self._payload(order)`)."""
        module = self.codebase.module(path)
        owner = name.split(".")[0] + "." if "." in name else ""
        info = module.functions[name]
        helpers = (module.functions.get(owner + c.name.removeprefix("self.")) or module.functions.get(c.name)
                   for c in info.calls)
        found = next((fn.wire_keys for fn in [info, *helpers] if fn and fn.wire_keys), None)
        if isinstance(found, str):
            dataclass = self.codebase.find_class(path, found)
            return list(self.codebase.module(dataclass[0]).classes[dataclass[1]].attributes) if dataclass else None
        return found
