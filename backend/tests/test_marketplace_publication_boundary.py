import ast

import pytest

from tests.app_sources import app_sources_with


def _name(node: ast.expr | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _item_by_slug(node: ast.Call) -> bool:
    if _name(node.func) not in {"where", "filter", "filter_by"}:
        return False
    if not any(
        isinstance(call, ast.Call)
        and _name(call.func) == "select"
        and any(_name(arg) == "MarketplaceItem" for arg in call.args)
        for call in ast.walk(node.func)
    ):
        return False
    return any(k.arg == "slug" for k in node.keywords) or any(
        isinstance(attr, ast.Attribute)
        and attr.attr == "slug"
        and _name(attr.value) == "MarketplaceItem"
        for condition in node.args
        for attr in ast.walk(condition)
    )


def _issues(source: str) -> list[str]:
    tree = ast.parse(source)
    issues = []
    for fn in tree.body:
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        publisher = fn.name.startswith("publish_") and (
            _name(fn.returns) == "MarketplaceItem"
            or any(arg.arg == "body" for arg in (*fn.args.args, *fn.args.kwonlyargs))
        )
        if not publisher and fn.name != "publication_item":
            continue
        if publisher and not any(
            isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and _name(node.value.func) == "publication_item"
            for node in ast.walk(fn)
        ):
            issues.append(f"{fn.name}에서 publication_item을 호출하세요")
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and _item_by_slug(node):
                issues.append(f"{node.lineno}행의 게시물 조회에 원본과 이름을 사용하세요")
        if publisher:
            for node in ast.walk(tree):
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.strip("_") == "slugify"
                ):
                    issues.append(f"{node.lineno}행에서 publish_common.slugify를 사용하세요")
    return issues


def test_publication_boundary():
    problems = {
        path: issues
        for path, source in app_sources_with({"MarketplaceItem", "publication_item", "publish_"})
        if path.startswith("marketplace/") and (issues := _issues(source))
    }
    assert not problems, problems


@pytest.mark.parametrize(
    "query",
    [
        "select(MarketplaceItem).where(MarketplaceItem.slug == name)",
        "select(MarketplaceItem).filter_by(slug=name)",
    ],
)
def test_publication_rules(query):
    head = "async def publish_example(body):\n"
    valid = head + "    return await publication_item()\n"
    assert not _issues(valid + "def read(): return " + query)
    assert not _issues("async def publication_item(): return select(MarketplaceItem.slug)")
    assert _issues("async def publication_item(): return " + query)
    assert _issues(head + "    return await another()")
    assert _issues(valid + "def _slugify(value): return value")
