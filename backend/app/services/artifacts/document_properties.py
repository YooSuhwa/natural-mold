"""Application properties for newly generated packages, before publication."""

import io
import re
import zipfile

from defusedxml import ElementTree

APPLICATION = "몰디"
PROPERTIES = "docProps/app.xml"
EXTENDED = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
RELATIONSHIP = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties"
)
CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.extended-properties+xml"


def replace_parts(data: bytes, updates: dict[str, bytes]) -> bytes:
    updates = updates.copy()
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for part in source.infolist():
            value = updates.pop(part.filename, None)
            target.writestr(part, source.read(part) if value is None else value)
        for path, value in updates.items():
            target.writestr(path, value, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def office(data: bytes, parts: dict[str, bytes]) -> bytes:
    updates = {}
    if PROPERTIES in parts:
        props = parts[PROPERTIES]
        props = re.sub(
            rb"<Application>[^<]*</Application>",
            f"<Application>{APPLICATION}</Application>".encode(),
            props,
        )
        props = re.sub(rb"<AppVersion>[^<]*</AppVersion>", b"", props)
    else:
        props = (
            f'<Properties xmlns="{EXTENDED}"><Application>{APPLICATION}</Application></Properties>'
        ).encode()
        types = parts["[Content_Types].xml"]
        rels = parts["_rels/.rels"]
        if b"</Types>" not in types or b"</Relationships>" not in rels:
            raise ValueError("Unsupported package metadata")
        if any(
            r.get("Type") == RELATIONSHIP or r.get("Id") == "rIdMoldyApp"
            for r in ElementTree.fromstring(rels)
        ):
            raise ValueError("Conflicting application relationship")
        if any(t.get("PartName") == "/" + PROPERTIES for t in ElementTree.fromstring(types)):
            raise ValueError("Conflicting application content type")
        updates["[Content_Types].xml"] = types.replace(
            b"</Types>",
            f'<Override PartName="/{PROPERTIES}" ContentType="{CONTENT_TYPE}"/></Types>'.encode(),
        )
        updates["_rels/.rels"] = rels.replace(
            b"</Relationships>",
            (
                f'<Relationship Id="rIdMoldyApp" Type="{RELATIONSHIP}" '
                f'Target="{PROPERTIES}"/></Relationships>'
            ).encode(),
        )
    if ElementTree.fromstring(props).findtext(f"{{{EXTENDED}}}Application") != APPLICATION:
        raise ValueError("Missing application property")
    updates[PROPERTIES] = props
    return replace_parts(data, updates)


def hangul(data: bytes, version: bytes) -> bytes:
    xml = re.sub(rb'application="[^"]*"', f'application="{APPLICATION}"'.encode(), version)
    xml = re.sub(rb'appVersion="[^"]*"', b'appVersion="0.1.2"', xml)
    if ElementTree.fromstring(xml).get("application") != APPLICATION:
        raise ValueError("Missing application property")
    return replace_parts(data, {"version.xml": xml})
