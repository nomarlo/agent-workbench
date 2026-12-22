"""A Python codebase: the import graph between modules, and what a call resolves to.

Resolution is class-aware. A call on an injected collaborator (`self._ledger.record()`), a
typed parameter or a fresh instance lands on the method it names, inherited ones included,
and an abstract method leads on to the classes that implement it.
"""

from __future__ import annotations

from arch_lens.config import Config, PythonConfig
from arch_lens.python_ast import ModuleInfo, parse_module, pep758_compat  # noqa: F401 (re-exported)

MAX_HOPS = 4  # re-exports and base classes followed before giving up

Symbol = tuple[str, str]  # (defining file, class name or function key)


class PythonCodebase:
    def __init__(self, config: Config):
        assert config.python is not None
        self.config = config
        self.python: PythonConfig = config.python
        self.repo_root = config.repo_root
        root = self.python.root.strip("/")
        self.prefix = "" if root in ("", ".") else root + "/"
        self._modules: dict[str, ModuleInfo] = {}
        self._subclasses: dict[Symbol, list[Symbol]] | None = None

    # ------------------------------------------------------------------ files and modules

    def owns(self, path: str) -> bool:
        return path.endswith(".py") and path.startswith(self.prefix)

    def module_of(self, path: str) -> str | None:
        if not self.owns(path):
            return None
        return path.removeprefix(self.prefix).removesuffix(".py").removesuffix("/__init__").replace("/", ".")

    def path_of(self, module: str) -> str | None:
        base = self.prefix + module.replace(".", "/")
        for candidate in (base + ".py", base + "/__init__.py"):
            if (self.repo_root / candidate).is_file():
                return candidate
        return None

    def is_internal(self, module: str) -> bool:
        return module.split(".")[0] in self.python.packages

    def module(self, path: str) -> ModuleInfo:
        if path not in self._modules:
            full = self.repo_root / path
            source = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else ""
            self._modules[path] = parse_module(source, self.module_of(path) or "", path.endswith("__init__.py"))
        return self._modules[path]

    def source_files(self) -> list[str]:
        """Every module of the internal packages, plus the modules at the source root."""
        root = self.repo_root / self.prefix
        found = set(root.glob("*.py"))
        for package in self.python.packages:
            found |= set((root / package).rglob("*.py"))
        paths = (str(full.relative_to(self.repo_root)) for full in found)
        return sorted(path for path in paths if not self.config.is_excluded(path))

    # ------------------------------------------------------------------ import edges

    def internal_imports(self, path: str) -> list[tuple[str, str]]:
        """(target module, label) per internal import, `from pkg import submodule` resolved
        to the submodule when it is a module of its own. A module named in a string, as in
        `include("shop.orders.urls")`, is a dependency too."""
        info = self.module(path)
        ignored = tuple(self.python.ignore_imports)
        out = []
        for module, names in info.import_list:
            if not self.is_internal(module) or module.startswith(ignored):
                continue
            submodules = [name for name in names if self.path_of(f"{module}.{name}")]
            out += [(f"{module}.{name}", "") for name in submodules if not f"{module}.{name}".startswith(ignored)]
            rest = [name for name in names if name not in submodules]
            if rest or not names:
                out.append((module, " · ".join(rest[:3])))
        for function, argument in info.string_calls:
            if function in self.python.string_imports and self.is_internal(argument) and self.path_of(argument):
                out.append((argument, f"{function}()"))
        return [(self._collapsed(module), label) for module, label in out]

    def _collapsed(self, module: str) -> str:
        return next((p for p in self.python.collapse_imports if module.startswith(p + ".")), module)

    # ------------------------------------------------------------------ names → definitions

    def find_class(self, path: str, name: str, hops: int = 0) -> Symbol | None:
        """The definition of a class named `name` in `path`, through imports and re-exports."""
        info = self.module(path)
        if name in info.classes:
            return path, name
        head, _, rest = name.partition(".")
        if hops > MAX_HOPS or head not in info.imports:
            return None
        module, original = info.imports[head]
        if original and not rest:
            target = self.path_of(module)
            return self.find_class(target, original, hops + 1) if target else None
        # `import pkg.mod as m; m.Class` or `from pkg import mod; mod.Class`
        module = f"{module}.{original}" if original else module
        *parents, class_name = rest.split(".")
        target = self.path_of(".".join([module, *parents]))
        return self.find_class(target, class_name, hops + 1) if target and class_name else None

    def find_function(self, path: str, name: str, hops: int = 0) -> Symbol | None:
        info = self.module(path)
        if name in info.functions:
            return path, name
        module, original = info.imports.get(name, ("", None))
        target = self.path_of(module) if original and hops <= MAX_HOPS else None
        return self.find_function(target, original, hops + 1) if target else None

    def find_method(self, owner: Symbol, method: str, hops: int = 0) -> Symbol | None:
        path, class_name = owner
        info = self.module(path)
        if f"{class_name}.{method}" in info.functions:
            return path, f"{class_name}.{method}"
        for base in self._bases(owner) if hops <= MAX_HOPS else []:
            found = self.find_method(base, method, hops + 1)
            if found:
                return found
        return None

    def _bases(self, owner: Symbol) -> list[Symbol]:
        path, class_name = owner
        info = self.module(path).classes.get(class_name)
        return [found for base in (info.bases if info else []) if (found := self.find_class(path, base))]

    def _attribute_class(self, owner: Symbol, attribute: str, hops: int = 0) -> Symbol | None:
        path, class_name = owner
        info = self.module(path).classes.get(class_name)
        if info and attribute in info.attributes:
            return self.find_class(path, info.attributes[attribute])
        for base in self._bases(owner) if hops <= MAX_HOPS else []:
            found = self._attribute_class(base, attribute, hops + 1)
            if found:
                return found
        return None

    def constant(self, path: str, name: str) -> str | None:
        info = self.module(path)
        if name in info.constants:
            return info.constants[name]
        module, original = info.imports.get(name, ("", None))
        target = self.path_of(module) if original else None
        return self.module(target).constants.get(original) if target else None

    def resolve_function(
        self, path: str, name: str, enclosing_class: str | None, local_types: dict[str, str]
    ) -> Symbol | None:
        """The internal function or method a call named `name` inside `path` runs, if any."""
        *receiver, method = name.split(".")
        if not receiver:
            return self.find_function(path, method)
        if receiver[0] in ("self", "cls"):
            if enclosing_class is None or len(receiver) > 2:
                return None
            owner: Symbol | None = (path, enclosing_class)
            if len(receiver) == 2:
                owner = self._attribute_class((path, enclosing_class), receiver[1])
            return self.find_method(owner, method) if owner else None
        if receiver[0] in local_types:
            if len(receiver) > 2:
                return None
            owner = self.find_class(path, local_types[receiver[0]])
            if owner and len(receiver) == 2:
                owner = self._attribute_class(owner, receiver[1])
            return self.find_method(owner, method) if owner else None
        owner = self.find_class(path, ".".join(receiver))
        if owner:
            return self.find_method(owner, method)
        module = self._imported_module(path, receiver)
        return self.find_function(module, method) if module else None

    def _imported_module(self, path: str, receiver: list[str]) -> str | None:
        imports = self.module(path).imports
        dotted = ".".join(receiver)
        if dotted in imports and imports[dotted][1] is None:  # `import pkg.mod; pkg.mod.f()`
            return self.path_of(dotted)
        if receiver[0] not in imports:
            return None
        module, original = imports[receiver[0]]
        return self.path_of(".".join([module, *([original] if original else []), *receiver[1:]]))

    # ------------------------------------------------------------------ ports

    def implementations(self, contract: Symbol, changed: set[str]) -> list[Symbol]:
        """Concrete classes behind an abstract one. A decorator that wraps the same contract is
        not where the behaviour lives, and an implementation the branch changes wins over the
        ones it does not touch."""
        concrete = [found for found in self._concrete_subclasses(contract) if not self._wraps(found, contract)]
        touched = [found for found in concrete if found[0] in changed]
        return touched or concrete

    def _concrete_subclasses(self, contract: Symbol, hops: int = 0) -> list[Symbol]:
        if self._subclasses is None:
            self._subclasses = {}
            for path in self.source_files():
                for name in self.module(path).classes:
                    for base in self._bases((path, name)):
                        self._subclasses.setdefault(base, []).append((path, name))
        found: list[Symbol] = []
        for path, name in self._subclasses.get(contract, []):
            if not self.module(path).classes[name].abstract:
                found.append((path, name))
            elif hops <= MAX_HOPS:
                found += self._concrete_subclasses((path, name), hops + 1)
        return list(dict.fromkeys(found))

    def _wraps(self, candidate: Symbol, contract: Symbol) -> bool:
        path, name = candidate
        attributes = self.module(path).classes[name].attributes.values()
        return any(self.find_class(path, attribute) == contract for attribute in attributes)
