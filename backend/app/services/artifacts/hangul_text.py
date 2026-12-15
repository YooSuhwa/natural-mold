"""Match visible paragraphs to original text without flattening styles or objects."""

from collections import Counter
from collections.abc import Iterator
from xml.etree.ElementTree import Element


def content(node: Element) -> str:
    text = node.text or ""
    for child in node:
        if not child.tag.endswith(("}nbSpace", "}fwSpace")):
            raise ValueError("Unsupported markup")
        text += " " + (child.tail or "")
    return text


def pages(root: Element) -> list[list[tuple[int, str]]]:
    result: list[list[tuple[int, str]]] = [[]]
    for index, p in enumerate(root.findall("{*}p")):
        if p.get("pageBreak") == "1":
            result.append([])
        if any(p.find(".//{*}" + kind) is not None for kind in ("tbl", "container", "pic")):
            continue
        text = "".join(content(t) for t in p.findall(".//{*}t"))
        if text.strip():
            result[-1].append((index, text))
    return result


def report_fields(root: Element, geometry: list[dict], start: int) -> list[dict]:
    """Keep cell indices stable. Require a matching line in the renderer and the original XML."""
    if len(geometry) != 2 or not geometry[0].get("paragraphs"):
        return []
    try:
        sections = pages(root)
    except ValueError:
        return []
    if len(sections) != 3 or any(
        not lines or not lines[0][1].startswith(f"0{i}    /    ")
        for i, lines in enumerate(sections, 1)
    ):
        return []
    cover, analysis, plan = sections
    if (
        len(cover) not in (7, 8)
        or len(analysis) != 6
        or not 11 <= len(plan) <= 14
        or not analysis[3][1].endswith("에서 주목할 점")
        or plan[-7][1] != "다음 단계의 판단 기준"
        or plan[-5][1] != "자료와 가정"
    ):
        return []
    nodes = root.findall("{*}p")
    rendered = geometry[0]["paragraphs"]
    result = []
    for role, page, (index, value), limit in (
        ("headline", 1, cover[1], 26),
        ("summary", 1, cover[2], 86),
        ("insight", 2, analysis[4], 86),
        ("decision", 3, plan[-6], 50),
    ):
        node = nodes[index]
        visible = [r for r in rendered if r["paragraph"] == index]
        if (
            len(node) == len(node[0]) == 1
            and node.find("{*}run/{*}t") is not None
            and len(value) <= limit
            and visible == [{"paragraph": index, "page": page, "text": value}]
        ):
            result.append(
                {
                    "kind": "paragraph",
                    "index": start + len(result),
                    "paragraph": index,
                    "page": page,
                    "role": role,
                    "value": value,
                    "limit": limit,
                }
            )
    return result


def caption_fields(root: Element, geometry: list[dict], start: int) -> list[dict]:
    return _standalone(root, geometry[0].get("captions", []), start, "caption", 120)


def body_fields(root: Element, geometry: list[dict], start: int) -> list[dict]:
    if not geometry or geometry[0].get("paragraphs") or start >= 2000:
        return []
    labels = geometry[0].get("body", [])
    body = _standalone(root, labels, start, "body", 256)
    if len(body) > 2000 - start:
        return []
    version = geometry[0].get("styled_body")
    if version in (1, 2):
        for field in _styled_runs(root, labels, spaces=version == 2):
            if start + len(body) == 2000:
                break
            body.append({**field, "index": start + len(body)})
    return body


def _styled_runs(root: Element, labels: list[dict], *, spaces: bool) -> Iterator[dict]:
    nodes = root.findall("{*}p")
    occurrences = Counter(label["paragraph"] for label in labels)
    for label in labels:
        index = label["paragraph"]
        if occurrences[index] != 1 or not 0 <= index < len(nodes) or not 1 <= label["page"] <= 50:
            continue
        p = nodes[index]
        texts = p.findall("{*}run/{*}t")
        if len(p) < 2 or len(texts) != len(p) or any(len(run) != 1 for run in p):
            continue
        try:
            whole = "".join(content(t) for t in texts)
        except ValueError:
            continue
        if len(whole) > 256 or whole != label["text"] or whole.startswith("<표 "):
            continue
        for part, node in enumerate(texts):
            value = content(node).strip()
            if (len(node) and not spaces) or not value:
                continue
            yield {
                "kind": "paragraph",
                "role": "body",
                "page": label["page"],
                "paragraph": index,
                "run_index": part,
                "value": value,
                "limit": 256 - len(whole) + len(value),
            }


def replace_run(paragraph: Element, edit: dict) -> None:
    text = paragraph.findall("{*}run/{*}t")
    index = edit["run_index"]
    if not 0 <= index < len(text):
        raise ValueError("Unsupported run")
    node = text[index]
    before = content(node)
    if not before.strip() or before.strip() != edit["before"]:
        raise ValueError("Run changed")
    after = before.replace(edit["before"], edit["after"], 1)
    start = 0
    for i, part in enumerate([node.text, *(c.tail for c in node)]):
        end = start + len(part or "")
        remaining = len(before) - end
        if (
            len(after) >= start + remaining
            and after.startswith(before[:start])
            and after.endswith(before[end:])
        ):
            updated = after[start : len(after) - remaining]
            if i == 0:
                node.text = updated
            else:
                node[i - 1].tail = updated
            return
        start = end + 1
    raise ValueError("Edit crosses a space control")


def _standalone(root: Element, labels: list[dict], start: int, role: str, limit: int) -> list[dict]:
    nodes = root.findall("{*}p")
    occurrences = Counter(label["paragraph"] for label in labels)
    result = []
    for label in labels:
        index = label["paragraph"]
        value = label["text"]
        if occurrences[index] != 1 or not 0 <= index < len(nodes) or not 1 <= label["page"] <= 50:
            continue
        p = nodes[index]
        t = p.find("{*}run/{*}t")
        if t is None or len(p) != 1 or len(p[0]) != 1 or len(value) > limit:
            continue
        if (
            not value.strip()
            or value.startswith("<표 ") != (role == "caption")
            or not all(c.tag.endswith(("}nbSpace", "}fwSpace")) for c in t)
            or content(t) != value
        ):
            continue
        result.append(
            {
                "kind": "paragraph",
                "index": start + len(result),
                "paragraph": index,
                "page": label["page"],
                "role": role,
                "value": value,
                "limit": limit,
            }
        )
    return result
