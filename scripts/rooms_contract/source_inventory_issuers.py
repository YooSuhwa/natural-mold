"""Review access to the Room execution issuer and native tool selection identities."""

import ast
from importlib.util import resolve_name
from pathlib import Path

CONTEXT = "app.authz.room_execution_context"
RESOLVER = "app.authz.room_execution_scope"
CLOCK = "app.agent_runtime.room_clock_approval"
NEWS = "app.agent_runtime.room_news_connection"
TOKEN = f"{CONTEXT}._ISSUER"
MINT = f"{RESOLVER}._resolve"
# An explicit import also makes the token accessible on the importing module.
TOKEN_PATHS = {TOKEN, f"{RESOLVER}._ISSUER"}
TOOL_SYMBOLS = {
    f"{CLOCK}._SELECTION": "clock selection",
    f"{CLOCK}.RoomClockTool": "clock tool",
    f"{NEWS}._NewsCapability": "news selection",
    f"{NEWS}.RoomNewsTool": "news tool",
}
ISSUER_NAMES = {"_ISSUER", *(name.rsplit(".", 1)[-1] for name in TOOL_SYMBOLS)}


def issuer_sites(module: str, source: str) -> list[tuple[str, str, str]]:
    if not any(name in source for name in ISSUER_NAMES) and not (
        "_resolve" in source and (module == RESOLVER or "room_execution_scope" in source)
    ):
        return []
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    bindings: dict[str, str] = {}
    sites: list[tuple[str, str, str]] = []

    def record(node: ast.AST, use: str) -> None:
        scope: list[str] = []
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope.append(node.name)
        sites.append((module, ".".join(reversed(scope)) or "<module>", use))

    def symbol(node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return bindings.get(node.id, f"{module}.{node.id}")
        if isinstance(node, ast.Attribute):
            return f"{symbol(node.value)}.{node.attr}"
        return ""

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), module.rpartition(".")[0])
            for name in node.names:
                imported = f"{base}.{name.name}"
                bindings[name.asname or name.name] = imported
                if imported in TOKEN_PATHS:
                    record(node, "import")
                elif imported == MINT:
                    record(node, "import resolver")
                elif imported in TOOL_SYMBOLS:
                    record(node, f"import {TOOL_SYMBOLS[imported]}")
        elif isinstance(node, ast.Import):
            for name in node.names:
                root = name.name.partition(".")[0]
                bindings[name.asname or root] = name.name if name.asname else root

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
            continue
        parent = parents[node]
        resolved = symbol(node)
        if resolved in TOOL_SYMBOLS:
            record(node, f"read {TOOL_SYMBOLS[resolved]}")
            continue
        if resolved == MINT:
            if isinstance(parent, ast.Call) and parent.func is node:
                # A kwargs expansion can also supply local_only.
                modes = [
                    ast.unparse(kw) for kw in parent.keywords if kw.arg in (None, "local_only")
                ]
                record(node, f"resolve({', '.join(modes)})")
            else:
                record(node, "read resolver")
            continue
        if resolved not in TOKEN_PATHS:
            continue
        use = "read"
        if isinstance(parent, ast.Compare) and ast.unparse(parent) == "issuer is not _ISSUER":
            use = "validate"
        if isinstance(parent, ast.keyword) and parent.arg == "issuer":
            call = parents[parent]
            if (
                isinstance(call, ast.Call)
                and symbol(call.func) == f"{CONTEXT}.RoomExecutionContext"
            ):
                use = "construct"
        record(node, use)
    return sites


def discover_issuer_sites(app: Path) -> list[tuple[str, str, str]]:
    sites: list[tuple[str, str, str]] = []
    for path in app.rglob("*.py"):
        module = ".".join(path.relative_to(app.parent).with_suffix("").parts)
        sites.extend(issuer_sites(module, path.read_text(encoding="utf-8")))
    return sorted(sites)
