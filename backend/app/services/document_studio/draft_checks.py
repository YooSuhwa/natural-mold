"""Give the author the next drafting step before asking to execute untrusted Python."""

import ast
import io
import re
import tokenize

_CONTINUE = (
    "받은 draft를 base로 두고 code로 이어 쓰세요. 요청한 분량을 모두 작성한 뒤 "
    "마지막에 os.environ['OUTPUT']에 저장하고 complete=true로 마무리하세요."
)


def _empty_marker(code: bytes) -> int | None:
    if "○".encode() not in code and "◯".encode() not in code:
        return None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code.decode()).readline):
            if tok.type in (tokenize.STRING, tokenize.FSTRING_MIDDLE) and re.search(
                "[○◯]{2,}", tok.string
            ):
                return tok.start[0]
    except (tokenize.TokenError, IndentationError):
        return None
    return None


def _book_issue(tree: ast.Module) -> str | None:
    books: set[str] = set()
    saved: dict[str, int] = {}
    changed: set[str] = set()
    charts = []
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if not isinstance(target, ast.Name):
                    continue
                books.discard(target.id)
                saved.pop(target.id, None)
                changed.discard(target.id)
                value = statement.value
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Name)
                    and value.func.id == "Book"
                ):
                    books.add(target.id)
        if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
            continue
        call = statement.value
        method = call.func
        if not (
            isinstance(method, ast.Attribute)
            and isinstance(method.value, ast.Name)
            and method.value.id in books
        ):
            continue
        name = method.value.id
        if method.attr == "save":
            saved[name] = call.lineno
            changed.discard(name)
        elif name in saved and method.attr in {
            "page",
            "cover",
            "chapter",
            "para",
            "table",
            "figure",
            "summary",
            "bars",
            "colchart",
        }:
            changed.add(name)
        keys = {kw.arg for kw in call.keywords}
        if method.attr == "colchart" and keys.intersection({"caption", "source"}):
            charts.append(str(call.lineno))
        if (
            method.attr == "table"
            and None not in keys
            and not any(isinstance(a, ast.Starred) for a in call.args)
        ):
            required = ("cols", "header", "rows")[len(call.args) :]
            if not keys.issuperset(required):
                return (
                    f"{call.lineno}번째 줄의 table 호출에 필요한 값이 빠졌습니다. "
                    "자동 폭은 table(None, header, rows)로 지정하세요."
                )
    if changed:
        line = min(saved[name] for name in changed)
        return f"{line}번째 줄에서 저장한 뒤에 본문이 추가됐습니다. save를 본문 끝으로 옮기세요."
    if charts:
        return (
            f"{', '.join(charts[:8])}번째 줄의 colchart에는 caption과 source를 넣을 수 없습니다. "
            "제목은 차트 앞에 caption(제목)으로 따로 쓰고, 출처는 colchart의 note에 넣으세요."
        )
    return None


def _call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _reachable_code(tree: ast.Module) -> ast.Module:
    """A draft can stop between defining the writer and calling it."""
    pending: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    body: list[ast.stmt] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and not stmt.decorator_list:
            pending[stmt.name] = stmt
        else:
            body.append(stmt)
    i = 0
    while pending and i < len(body):
        for node in ast.walk(body[i]):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in pending:
                body.append(pending.pop(node.id))
        i += 1
    return ast.Module(body=body, type_ignores=[])


_QUERIES = {
    "exists",
    "is_file",
    "is_dir",
    "isfile",
    "isdir",
    "stat",
    "getsize",
    "read_bytes",
    "read_text",
}
_PATH_BUILDERS = {
    "get",
    "getenv",
    "Path",
    "str",
    "fspath",
    "resolve",
    "absolute",
    "abspath",
    "basename",
    "as_posix",
    "with_suffix",
}


def _not_output(call: ast.Call, kind: str) -> bool:
    name = _call_name(call)
    if name in _QUERIES or name in {"print", "mkdir", "makedirs", "dirname", "splitext"}:
        return True
    if name == "with_suffix" and call.args and isinstance(call.args[0], ast.Constant):
        return call.args[0].value != f".{kind}"
    if name not in {"open", "ZipFile"}:
        return False
    mode = next((kw.value for kw in call.keywords if kw.arg == "mode"), None)
    if mode is None:
        path_method = (
            name == "open"
            and isinstance(call.func, ast.Attribute)
            and not (
                isinstance(call.func.value, ast.Name)
                and call.func.value.id in {"io", "os", "builtins"}
            )
        )
        index = 0 if path_method else 1
        if len(call.args) <= index:
            return True
        mode = call.args[index]
    return isinstance(mode, ast.Constant) and mode.value in {"r", "rb", "rt"}


def _argv(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "argv") or (
        isinstance(node, ast.Attribute) and node.attr == "argv"
    )


def _has_export(tree: ast.Module, kind: str) -> bool:
    """Distinguish the final output from intermediate slide and image files."""
    tree = _reachable_code(tree)
    paths: set[str] = set()

    def destination(expr: ast.AST) -> bool:
        nodes = [expr]
        while nodes:
            node = nodes.pop()
            if isinstance(node, ast.Attribute) and node.attr in {"parent", "parents", "stem"}:
                continue
            if isinstance(node, ast.Call) and _not_output(node, kind):
                continue
            if (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value == 0
                and _argv(node.value)
            ):
                continue
            if isinstance(node, ast.Constant) and node.value in {"OUTPUT", f"result.{kind}"}:
                return True
            if _argv(node) or (isinstance(node, ast.Name) and node.id in paths):
                return True
            nodes.extend(ast.iter_child_nodes(node))
        return False

    for statement in ast.walk(tree):
        if isinstance(statement, ast.Assign) and destination(statement.value):
            paths.update(t.id for t in statement.targets if isinstance(t, ast.Name))
        elif (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.value is not None
            and destination(statement.value)
        ):
            paths.add(statement.target.id)
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        if _call_name(call) in _PATH_BUILDERS:
            continue
        if destination(call):
            return True
    return False


def next_step(kind: str, code: bytes, complete: bool | None) -> str | None:
    try:
        tree = ast.parse(code.decode())
    except SyntaxError as exc:
        return (
            f"{exc.lineno}번째 줄까지 읽었습니다. 문장이 끝나지 않았거나 문법을 확인해야 합니다. "
            "받은 draft를 base에 넣어 이어 쓰거나 old와 code로 해당 부분을 고치세요."
        )
    except (ValueError, RecursionError):
        return "받은 draft를 base로 두고 old와 code로 복잡한 식을 나누세요."
    if kind == "hwpx":
        if line := _empty_marker(code):
            return (
                f"{line}번째 줄에 빈칸이 있습니다. 값이 없으면 '미정'으로 쓰세요. "
                "받은 draft를 base로 두고 old와 code로 이 부분만 고치세요."
            )
        if issue := _book_issue(tree):
            return f"{issue} 받은 draft를 base로 두고 old와 code로 이 부분만 고치세요."
    if complete is False:
        return _CONTINUE
    if not _has_export(tree, kind):
        return "파일 저장 단계가 아직 없습니다. " + _CONTINUE
    names = {_call_name(c) for c in ast.walk(tree) if isinstance(c, ast.Call)}
    if kind == "hwpx" and complete is None and {"Book", "cover"} <= names and "page" not in names:
        return (
            "표지 다음에 본문이 필요하면 받은 draft를 base로 두고 old와 code로 "
            "마지막 save 앞에 본문을 넣으세요. 요청한 분량이 이미 완성됐다면 "
            "같은 base에 code를 빈 문자열로 두고 complete=true로 확인하세요. "
            "사용자에게 다시 물을 필요는 없습니다."
        )
    return None
