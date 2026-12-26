"""Resolve module, local and literal attribute aliases in the gateway architecture checks."""

from __future__ import annotations

import ast
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Call:
    target: str
    scope: str
    node: ast.Call
    literals: frozenset[str] = frozenset()

    @property
    def name(self) -> str:
        return self.target.rsplit(".", 1)[-1]


class _Calls(ast.NodeVisitor):
    def __init__(self, *, include_subclasses: bool) -> None:
        self.include_subclasses = include_subclasses
        self.bindings: dict[str, str] = {}
        self.strings: dict[str, frozenset[str]] = {}
        self.scope = ""
        self.calls: list[Call] = []

    def _resolve(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self.bindings.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return f"{self._resolve(node.value)}.{node.attr}"
        if (
            isinstance(node, ast.Call)
            and self._resolve(node.func) == "getattr"
            and len(node.args) >= 2
        ):
            target, key = node.args[:2]
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                return f"{self._resolve(target)}.{key.value}"
        return ""

    def _parts(self, node: ast.AST) -> frozenset[str]:
        if isinstance(node, ast.Name):
            return self.strings.get(node.id, frozenset())
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return frozenset((node.value,))
        if isinstance(node, ast.BinOp | ast.JoinedStr | ast.FormattedValue):
            return frozenset(
                part for child in ast.iter_child_nodes(node) for part in self._parts(child)
            )
        return frozenset()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for base in node.bases if self.include_subclasses else ():
            name = self._resolve(base)
            if name:
                self.calls.append(
                    Call(
                        name,
                        self.scope,
                        ast.copy_location(ast.Call(func=base, args=[], keywords=[]), node),
                    )
                )
        bindings, strings = self.bindings, self.strings
        self.bindings, self.strings = bindings.copy(), strings.copy()
        self.generic_visit(node)
        self.bindings, self.strings = bindings, strings

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                self.bindings[alias.asname] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.bindings[alias.asname or alias.name] = f"{node.module or ''}.{alias.name}"

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        self.generic_visit(node)
        if node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            name, parts = self._resolve(node.value), self._parts(node.value)
            for target in targets:
                if isinstance(target, ast.Name):
                    self.bindings[target.id] = name or target.id
                    self.strings[target.id] = parts

    visit_AnnAssign = visit_Assign

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        outer, bindings, strings = self.scope, self.bindings, self.strings
        self.scope, self.bindings, self.strings = node.name, bindings.copy(), strings.copy()
        for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
            self.bindings.pop(arg.arg, None)
            self.strings.pop(arg.arg, None)
        self.generic_visit(node)
        self.scope, self.bindings, self.strings = outer, bindings, strings

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        if target := self._resolve(node.func):
            args = [*node.args, *(kw.value for kw in node.keywords if kw.arg in {"url", "name"})]
            literals = frozenset(part for arg in args for part in self._parts(arg))
            self.calls.append(Call(target, self.scope, node, literals))
        self.generic_visit(node)


def calls(source: str, *, include_subclasses: bool = False) -> list[Call]:
    visitor = _Calls(include_subclasses=include_subclasses)
    visitor.visit(ast.parse(source))
    return visitor.calls
