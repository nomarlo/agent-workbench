"""One Python file → the facts the layer check and the flows need.

Stdlib only, and it runs on whatever interpreter is on the host, which may be older than
the one the project targets; `except A, B:` (PEP 758, Python 3.14) is re-parenthesized
before parsing so an older host can still read a 3.14 codebase.
"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field

HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
GENERIC_REQUEST_METHODS = {"request", "send", "stream"}
ROUTER_FACTORIES = {"APIRouter", "FastAPI", "Blueprint", "Flask", "Router"}
ABSTRACT_BASES = {"ABC", "Protocol"}
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def pep758_compat(source: str) -> str:
    return re.sub(
        r"^(\s*except )([A-Za-z_][\w.]*(?:\s*,\s*[A-Za-z_][\w.]*)+)(\s*:)",
        r"\1(\2)\3",
        source,
        flags=re.MULTILINE,
    )


def parse_quietly(source: str) -> ast.Module:
    """The analysed code's own SyntaxWarnings (a stray `\\d`) are not this tool's to report."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(pep758_compat(source))


def dotted_name(node: ast.AST) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def last_segment(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def is_class_name(name: str) -> bool:
    return last_segment(name).lstrip("_")[:1].isupper()


@dataclass
class Call:
    name: str
    args: list[str] = field(default_factory=list)  # rendered; "" when not a string-like value
    kwargs: dict[str, str] = field(default_factory=dict)
    message: str | None = None  # the class of the first argument, for publish(Message(...))


@dataclass
class Decorator:
    name: str
    arg: str = ""
    arg_is_name: bool = False
    methods: list[str] = field(default_factory=list)


@dataclass
class FunctionInfo:
    args: list[list[str]]
    returns: str
    decorators: list[Decorator]
    calls: list[Call]
    local_types: dict[str, str]
    # the payload's keys, or the name of the dataclass that `asdict(x)` serializes
    wire_keys: list[str] | str | None
    abstract: bool = False


@dataclass
class ClassInfo:
    bases: list[str]
    attributes: dict[str, str]  # attribute -> type name as written in this module
    abstract: bool


@dataclass
class ModuleInfo:
    functions: dict[str, FunctionInfo] = field(default_factory=dict)  # `name` or `Class.method`
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    # local alias -> (absolute module, imported name or None for `import x`)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    # (absolute module, names imported) in source order, for import edges
    import_list: list[tuple[str, list[str]]] = field(default_factory=list)
    constants: dict[str, str] = field(default_factory=dict)
    routers: dict[str, str] = field(default_factory=dict)  # router variable -> its prefix
    # (called function, string argument) at any depth: `include("shop.orders.urls")`
    string_calls: list[tuple[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------- types


def type_name(annotation: ast.expr | None) -> str | None:
    """The class a value annotated this way is an instance of. `X | None`, `Optional[X]` and
    `Annotated[X, ...]` give X; a collection is not a receiver of X's methods, so it gives None."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            return type_name(ast.parse(annotation.value, mode="eval").body)
        except SyntaxError:
            return None
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return type_name(annotation.left) or type_name(annotation.right)
    if isinstance(annotation, ast.Subscript):
        if last_segment(dotted_name(annotation.value) or "") not in ("Optional", "Annotated"):
            return None
        inner = annotation.slice
        return type_name(inner.elts[0] if isinstance(inner, ast.Tuple) and inner.elts else inner)
    return dotted_name(annotation) if annotation is not None else None


def value_type(value: ast.expr | None, known: dict[str, str]) -> str | None:
    if isinstance(value, ast.Await):
        return value_type(value.value, known)
    if isinstance(value, ast.Name):
        return known.get(value.id)
    if isinstance(value, ast.BoolOp):
        return next((found for item in value.values if (found := value_type(item, known))), None)
    if isinstance(value, ast.Call):
        name = dotted_name(value.func)
        return name if name and is_class_name(name) else None
    return None


def _arguments(node: FunctionNode) -> list[ast.arg]:
    return node.args.posonlyargs + node.args.args + node.args.kwonlyargs


def _parameter_types(node: FunctionNode) -> dict[str, str]:
    return {arg.arg: found for arg in _arguments(node) if (found := type_name(arg.annotation))}


def _single_target(node: ast.AST) -> ast.expr | None:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        return node.targets[0]
    return node.target if isinstance(node, ast.AnnAssign) else None


def _local_types(node: FunctionNode) -> dict[str, str]:
    """Receiver types inside one function: annotated parameters and locals, constructor
    assignments, and `with X(...) as x`."""
    types = _parameter_types(node)
    for sub in ast.walk(node):
        target = _single_target(sub)
        if isinstance(target, ast.Name):
            annotated = type_name(sub.annotation) if isinstance(sub, ast.AnnAssign) else None
            found = annotated or value_type(sub.value, types)
            if found:
                types.setdefault(target.id, found)
        elif isinstance(sub, (ast.With, ast.AsyncWith)):
            for item in sub.items:
                found = value_type(item.context_expr, types)
                if found and isinstance(item.optional_vars, ast.Name):
                    types.setdefault(item.optional_vars.id, found)
    return types


def _attribute_types(node: ast.ClassDef) -> dict[str, str]:
    """Collaborators of a class: annotated class attributes (dataclass fields) and what
    `__init__` stores on self, typed by the constructor's annotations."""
    attributes: dict[str, str] = {}
    for member in node.body:
        if isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
            found = type_name(member.annotation)
            if found:
                attributes[member.target.id] = found
        elif isinstance(member, FunctionNode) and member.name == "__init__":
            parameters = _parameter_types(member)
            for sub in ast.walk(member):
                target = _single_target(sub)
                if not (isinstance(target, ast.Attribute) and dotted_name(target.value) == "self"):
                    continue
                annotated = type_name(sub.annotation) if isinstance(sub, ast.AnnAssign) else None
                found = annotated or value_type(sub.value, parameters)
                if found:
                    attributes[target.attr] = found
    return attributes


def _is_abstract(node: FunctionNode) -> bool:
    return any(last_segment(dotted_name(d) or "") == "abstractmethod" for d in node.decorator_list)


def _has_no_body(node: FunctionNode) -> bool:
    def is_placeholder(statement: ast.stmt) -> bool:
        if isinstance(statement, ast.Raise):
            return "NotImplementedError" in ast.unparse(statement)
        return isinstance(statement, ast.Pass) or (
            isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)
        )

    return all(is_placeholder(statement) for statement in node.body)


def _class_info(node: ast.ClassDef) -> ClassInfo:
    bases = [
        name for base in node.bases
        if (name := dotted_name(base.value if isinstance(base, ast.Subscript) else base))
    ]
    methods = [member for member in node.body if isinstance(member, FunctionNode)]
    return ClassInfo(
        bases=bases,
        attributes=_attribute_types(node),
        abstract=any(_is_abstract(method) for method in methods)
        or any(last_segment(base) in ABSTRACT_BASES for base in bases),
    )


# ---------------------------------------------------------------------- strings


def render_string(expr: ast.expr | None, strings: dict[str, str]) -> str:
    """A string argument as a reader would write it: literals, f-strings with `{placeholders}`,
    and names bound to a known string. Anything else renders empty."""
    if isinstance(expr, ast.Constant):
        return expr.value if isinstance(expr.value, str) else ""
    if isinstance(expr, ast.Name):
        return strings.get(expr.id, "{" + expr.id + "}")
    if isinstance(expr, ast.JoinedStr):
        rendered = []
        for part in expr.values:
            if isinstance(part, ast.Constant):
                rendered.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                known = strings.get(part.value.id) if isinstance(part.value, ast.Name) else None
                rendered.append(known or "{" + ast.unparse(part.value) + "}")
        return "".join(rendered)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left, right = render_string(expr.left, strings), render_string(expr.right, strings)
        return left + right if left and right else ""
    return ""


def _local_strings(node: FunctionNode, constants: dict[str, str]) -> dict[str, str]:
    strings = dict(constants)
    for arg in _arguments(node):
        strings.pop(arg.arg, None)
    for sub in ast.walk(node):
        target = _single_target(sub)
        if isinstance(target, ast.Name) and isinstance(sub.value, (ast.Constant, ast.JoinedStr)):
            rendered = render_string(sub.value, strings)
            if rendered:
                strings.setdefault(target.id, rendered)
    return strings


# ---------------------------------------------------------------------- functions


def _called_name(func: ast.expr) -> str | None:
    """`a.b.c(...)` → a.b.c; a method called on a fresh instance, `Job(...).run()` → Job.run."""
    name = dotted_name(func)
    if name is None and isinstance(func, ast.Attribute) and isinstance(func.value, ast.Call):
        constructor = dotted_name(func.value.func)
        if constructor and is_class_name(constructor):
            return f"{constructor}.{func.attr}"
    return name


def _message_class(call: ast.Call, local_types: dict[str, str]) -> str | None:
    argument = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "message"), None)
    found = value_type(argument, local_types)
    return last_segment(found) if found else None


def _calls_in_source_order(node: FunctionNode, local_types: dict[str, str], constants: dict[str, str]) -> list[Call]:
    """Source order, not ast.walk's breadth-first order: a call nested three levels deep must
    not fall past the step budget behind its shallower siblings."""
    strings = _local_strings(node, constants)
    found = []
    for sub in ast.walk(node):
        name = _called_name(sub.func) if isinstance(sub, ast.Call) else None
        if not name:
            continue
        found.append((sub.lineno, sub.col_offset, Call(
            name=name,
            args=[render_string(arg, strings) for arg in sub.args],
            kwargs={k.arg: render_string(k.value, strings) for k in sub.keywords if k.arg},
            message=_message_class(sub, local_types),
        )))
    return [call for _, _, call in sorted(found, key=lambda item: item[:2])]


def _wire_keys(node: FunctionNode, local_types: dict[str, str]) -> list[str] | str | None:
    serialized = None
    for sub in ast.walk(node):
        if isinstance(sub, ast.Dict):
            keys = [k.value for k in sub.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            if len(keys) >= 3:
                return keys
        elif isinstance(sub, ast.Call) and sub.args and last_segment(dotted_name(sub.func) or "") == "asdict":
            serialized = serialized or value_type(sub.args[0], local_types)
    return serialized


def _decorator(node: ast.expr) -> Decorator:
    call = node if isinstance(node, ast.Call) else None
    first = call.args[0] if call and call.args else None
    methods: list[str] = []
    for keyword in call.keywords if call else []:
        if keyword.arg == "methods" and isinstance(keyword.value, (ast.List, ast.Tuple)):
            methods = [e.value for e in keyword.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    is_text = isinstance(first, ast.Constant) and isinstance(first.value, str)
    return Decorator(
        name=dotted_name(call.func if call else node) or "",
        arg=first.value if is_text else (dotted_name(first) or "") if first is not None else "",
        arg_is_name=isinstance(first, ast.Name),
        methods=methods,
    )


def _function(node: FunctionNode, owner: ClassInfo | None, constants: dict[str, str]) -> FunctionInfo:
    local_types = _local_types(node)
    return FunctionInfo(
        args=[
            [arg.arg, ast.unparse(arg.annotation) if arg.annotation else ""]
            for arg in _arguments(node) if arg.arg not in ("self", "cls")
        ],
        returns=ast.unparse(node.returns) if node.returns else "",
        decorators=[_decorator(decorator) for decorator in node.decorator_list],
        calls=_calls_in_source_order(node, local_types, constants),
        local_types=local_types,
        wire_keys=_wire_keys(node, local_types),
        abstract=_is_abstract(node) or bool(owner and owner.abstract and _has_no_body(node)),
    )


# ---------------------------------------------------------------------- modules


def _absolute(own_module: str, is_package: bool, module: str | None, level: int) -> str | None:
    if level == 0:
        return module
    package = own_module.split(".") if is_package else own_module.split(".")[:-1]
    if level - 1 > len(package):
        return None
    base = package[: len(package) - (level - 1)]
    return ".".join(base + ([module] if module else [])) or None


def _read_imports(info: ModuleInfo, tree: ast.Module, own_module: str, is_package: bool):
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            absolute = _absolute(own_module, is_package, node.module, node.level)
            if not absolute:
                continue
            for alias in node.names:
                info.imports[alias.asname or alias.name] = (absolute, alias.name)
            info.import_list.append((absolute, [alias.name for alias in node.names]))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                info.imports[alias.asname or alias.name] = (alias.name, None)
                info.import_list.append((alias.name, []))
        elif isinstance(node, ast.Call) and node.args:
            first, name = node.args[0], dotted_name(node.func)
            if name and isinstance(first, ast.Constant) and isinstance(first.value, str):
                info.string_calls.append((last_segment(name), first.value))


def _read_assignment(info: ModuleInfo, node: ast.Assign | ast.AnnAssign):
    target, value = _single_target(node), node.value
    if not isinstance(target, ast.Name):
        return
    if isinstance(value, (ast.Constant, ast.JoinedStr)):
        rendered = render_string(value, info.constants)
        if rendered:
            info.constants[target.id] = rendered
    elif isinstance(value, ast.Call) and last_segment(dotted_name(value.func) or "") in ROUTER_FACTORIES:
        prefix = next((k.value for k in value.keywords if k.arg in ("prefix", "url_prefix")), None)
        info.routers[target.id] = render_string(prefix, info.constants)


def parse_module(source: str, own_module: str, is_package: bool) -> ModuleInfo:
    info = ModuleInfo()
    try:
        tree = parse_quietly(source)
    except (SyntaxError, ValueError):
        return info
    _read_imports(info, tree, own_module, is_package)
    for node in tree.body:  # constants first: function bodies render URLs against them
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _read_assignment(info, node)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            owner = info.classes[node.name] = _class_info(node)
            for member in node.body:
                if isinstance(member, FunctionNode):
                    info.functions[f"{node.name}.{member.name}"] = _function(member, owner, info.constants)
        elif isinstance(node, FunctionNode):
            info.functions[node.name] = _function(node, None, info.constants)
    return info
