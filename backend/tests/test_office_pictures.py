from __future__ import annotations

import base64
import hashlib
import io
import zipfile

import pytest
from PIL import Image

from app.services.artifacts import office_checks, office_fields


def bitmap(color, size=(12, 8)):
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


def slides(*, repeat=False):
    b = io.BytesIO()
    pic = (
        '<p:pic><p:nvPicPr><p:cNvPr id="5" name="검수"/></p:nvPicPr>'
        '<p:blipFill><a:blip r:embed="rId9"/></p:blipFill></p:pic>'
    )
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/presentation.xml", "<presentation/>")
        z.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="ppt" xmlns:a="art" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><a:t>유지</a:t>'
            + pic * (2 if repeat else 1)
            + "</p:sld>",
        )
        z.writestr(
            "ppt/slides/_rels/slide1.xml.rels",
            '<Relationships><Relationship Id="rId9" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            'Target="../media/one.png"/></Relationships>',
        )
        z.writestr("ppt/media/one.png", bitmap("red"))
    return b.getvalue()


def test_picture_target_is_unique_and_only_its_bytes_change():
    data = slides()
    fields = office_fields.fields(data, "pptx")
    assert [f["kind"] for f in fields] == ["slide", "picture"]
    original = fields[1]
    assert original["shape"] == 5 and original["slide"] == 1
    replacement = bitmap("blue")
    change = {
        **original,
        "before": original["value"],
        "after": hashlib.sha256(replacement).hexdigest(),
        "png": base64.b64encode(replacement).decode(),
    }
    after = office_fields.replace_runs(data, "pptx", [change])
    parts = office_checks.read_package(data)
    parts["ppt/media/one.png"] = replacement
    assert office_checks.read_package(after) == parts
    assert office_fields.fields(after, "pptx")[1]["value"] == change["after"]
    with pytest.raises(ValueError, match="Picture mismatch"):
        office_fields.replace_runs(data, "pptx", [{**change, "after": "0" * 64}])
    stretched = bitmap("green", (12, 12))
    with pytest.raises(ValueError, match="Picture mismatch"):
        office_fields.replace_runs(
            data,
            "pptx",
            [
                {
                    **change,
                    "after": hashlib.sha256(stretched).hexdigest(),
                    "png": base64.b64encode(stretched).decode(),
                }
            ],
        )
    assert [f["kind"] for f in office_fields.fields(slides(repeat=True), "pptx")] == ["slide"]


def test_replace_shared_picture_in_presentation_order():
    parts = office_checks.read_package(slides())
    parts["[Content_Types].xml"] = (
        b'<Types><Default Extension="png" ContentType="image/png"/></Types>'
    )
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    parts["ppt/presentation.xml"] = (
        f'<p:presentation xmlns:p="ppt" xmlns:r="{ns}">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/>'
        "</p:sldIdLst></p:presentation>"
    ).encode()
    parts["ppt/_rels/presentation.xml.rels"] = (
        b"<Relationships>"
        + b"".join(
            f'<Relationship Id="rId{n}" Type="{ns}/slide" Target="slides/slide{n}.xml"/>'.encode()
            for n in [1, 2]
        )
        + b"</Relationships>"
    )
    parts["ppt/slides/slide2.xml"] = parts["ppt/slides/slide1.xml"].replace(b'id="5"', b'id="6"')
    rel = "ppt/slides/_rels/slide1.xml.rels"
    parts["ppt/slides/_rels/slide2.xml.rels"] = parts[rel]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for part, raw in parts.items():
            z.writestr(part, raw)
    original = b.getvalue()
    pictures = [f for f in office_fields.fields(original, "pptx") if f["kind"] == "picture"]
    assert [(p["slide"], p["shape"]) for p in pictures] == [(1, 6), (2, 5)]
    target = pictures[1]
    raw = bitmap("green")
    digest = hashlib.sha256(raw).hexdigest()
    edited = office_fields.replace_runs(
        original,
        "pptx",
        [
            {
                **target,
                "before": target["value"],
                "after": digest,
                "png": base64.b64encode(raw).decode(),
            }
        ],
    )
    updated = office_checks.read_package(edited)
    assert {k for k in parts if parts[k] != updated[k]} == {rel}
    (extra,) = updated.keys() - parts.keys()
    assert updated[extra] == raw
    assert [f["value"] for f in office_fields.fields(edited, "pptx") if f["kind"] == "picture"] == [
        target["value"],
        digest,
    ]
