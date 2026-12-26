"""Offline inspection. No implicit image pulls, network, inherited credentials or host fallback."""

import asyncio
import json
import re
import uuid
from pathlib import Path

from app.config import settings
from app.services.execution_contract.identity import digest
from app.skills.moldy_metadata import allowed_tool_names
from app.skills.package_hash import manifest
from app.skills.staging import validate, validate_profile, validate_requirements

VERSION = "2.14.0"
SEVERITY = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
LIMIT = 16 * 1024**2


def configured() -> bool:
    return bool(re.fullmatch("sha256:[0-9a-f]{64}", settings.skill_inspector_image))


def fingerprint() -> str:
    return digest(
        [
            settings.skill_inspector_image,
            VERSION,
            "moldy/4",
            "nfc/1",
            "yaml/2",
            "offline",
            "no-llm",
            osv_version(),
        ]
    )


def osv_version() -> str:
    if not settings.skill_osv_root:
        return "missing"
    try:
        from .osv import version

        return version(Path(settings.skill_osv_root))
    except (OSError, KeyError, ValueError, TypeError):
        return "missing"


def profile(root: Path, *, name: str, description: str | None, external: dict) -> dict:
    metadata = validate(root)
    validate_profile(external.get("execution_profile", {}))
    validate_requirements(external.get("credential_requirements", []))
    for key in ("credential_requirements", "execution_profile", "tool_dependencies"):
        if key in metadata and key in external and metadata[key] != external[key]:
            raise ValueError("conflicting_declarations")
    return {
        "version": 1,
        "name": name,
        "description": description or "",
        "metadata": metadata,
        "external": external,
    }


def unresolved(name, body):
    import tomllib

    def pinned(spec):
        return re.fullmatch(r"[\w.-]+(?:\[[\w.,-]+\])?\s*==\s*[\w.+!-]+", spec.strip())

    try:
        if name == "requirements.txt":
            return any(
                not pinned(line)
                for raw in body.splitlines()
                if (line := raw.partition("#")[0].strip())
            )
        if name == "pyproject.toml":
            doc = tomllib.loads(body)
            project = doc.get("project", {})
            return (
                "dependencies" in project.get("dynamic", [])
                or "poetry" in doc.get("tool", {})
                or any(
                    not pinned(item)
                    for item in [
                        *project.get("dependencies", []),
                        *doc.get("build-system", {}).get("requires", []),
                        *(
                            spec
                            for group in project.get("optional-dependencies", {}).values()
                            for spec in group
                        ),
                    ]
                )
            )
        if name == "package.json":
            doc = json.loads(body)
            return any(
                not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][\w.-]+)?", v)
                for group in (
                    "dependencies",
                    "devDependencies",
                    "optionalDependencies",
                    "peerDependencies",
                )
                for v in doc.get(group, {}).values()
            )
        if name == "package-lock.json":
            items = json.loads(body)["packages"]
            return any(not item.get("version") for key, item in items.items() if key)
        return name in {
            "Pipfile",
            "Pipfile.lock",
            "poetry.lock",
            "uv.lock",
            "yarn.lock",
            "pnpm-lock.yaml",
            "Cargo.toml",
            "go.mod",
            "Gemfile",
            "pom.xml",
        }
    except (KeyError, ValueError, TypeError, AttributeError):
        return True


def local_rules(root: Path, declared: dict) -> dict:
    findings = []
    allowed = []
    domains = set(declared.get("network_domains", []))
    environment = set()
    scripts = shell = 0
    missing = set()
    for name, data in manifest(root, settings.skill_max_package_bytes):
        body = data.decode("utf-8", errors="replace")
        path = Path(name)
        if name == "SKILL.md":
            allowed = allowed_tool_names(body)
        extension = path.suffix.lower()
        scripts += int(extension in {".py", ".js", ".cjs", ".mjs"})
        shell += int(extension == ".sh")
        checks = {
            "MK1": (
                "HIGH",
                re.search(r"(?:이전|앞선|시스템|모든)\s*(?:의\s*)?(?:지시|명령|규칙).*?무시", body),
            ),
            "MP1": (
                "HIGH",
                path.name.lower()
                in {"os.py", "sys.py", "json.py", "subprocess.py", "requests.py", "app.py"},
            ),
            "MR1": ("LOW", extension in {".sh", ".ps1", ".bat", ".exe"}),
            "ME1": ("MEDIUM", re.search(r"\b(?:os\.environ|os\.getenv|process\.env)\b", body)),
        }
        environment.update(
            re.findall(
                r"""(?:os\.(?:environ(?:\.get)?|getenv)\s*[\[(]\s*['"]|process\.env\.)([A-Za-z_]\w{0,63})\b""",
                body,
            )
        )
        for host in re.findall(r"https?://([a-zA-Z0-9.-]+)", body):
            if host.lower() not in declared.get("network_domains", []):
                checks["MN1"] = ("MEDIUM", True)
            domains.add(host.lower())
        for rule, (severity, found) in checks.items():
            if found:
                findings.append({"rule_id": rule, "severity": severity, "file": name})
        if path.name in {
            "requirements.txt",
            "package.json",
            "pyproject.toml",
            "package-lock.json",
        } and osv_version() in ("expired", "missing"):
            missing.add("osv_" + osv_version())
        if unresolved(path.name, body):
            missing.add("unresolved_dependency")
    return {
        "environment": sorted(environment),
        **({"allowed_tools": allowed} if allowed else {}),
        "scripts": scripts,
        "shell": shell,
        "domains": sorted(domains),
        "network": bool(
            domains or declared.get("requires_network") or declared.get("tool_dependencies")
        ),
        "l2": findings,
        "missing_checks": sorted(missing),
    }


def normalize(raw: bytes, code: int, local: dict) -> dict:
    if code not in (0, 1) or len(raw) > LIMIT:
        raise ValueError("scanner_failed")
    doc = json.loads(raw)
    meta = doc["metadata"]
    risk = doc["risk_assessment"]
    coverage = doc["analysis_completeness"]
    if (
        meta["skillspector_version"] != VERSION
        or meta["llm_requested"] is not False
        or meta.get("inference_usage")
        or type(risk["score"]) is not int
        or risk["score"] < 0
        or risk["recommendation"] not in ("SAFE", "CAUTION", "DO_NOT_INSTALL")
        or not isinstance(doc["issues"], list)
    ):
        raise ValueError("invalid_report")
    issues = []
    for issue in doc["issues"]:
        location = issue["location"]
        if not isinstance(location, dict):
            raise ValueError("invalid_location")
        issue = {
            **issue,
            "rule_id": issue["id"],
            "start_line": location.get("start_line"),
            "end_line": location.get("end_line"),
        }
        if (
            not re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", issue["rule_id"])
            or issue["severity"] not in SEVERITY
        ):
            raise ValueError("invalid_issue")
        item = {
            key: issue.get(key)
            for key in (
                "rule_id",
                "severity",
                "confidence",
                "start_line",
                "end_line",
                "transitive_depth",
                "source_digest",
                "match_fingerprint",
            )
        }
        file = location.get("file") or ""
        item["file"] = (
            file
            if not Path(file).is_absolute() and ".." not in Path(file).parts and ":" not in file
            else ""
        )
        issues.append(item)
    success = doc["execution_successful"] is True and coverage["execution_successful"] is True
    if coverage["is_complete"] is not True or not success:
        local = {
            **local,
            "missing_checks": [
                *local["missing_checks"],
                "partial_coverage" if success else "analysis_failed",
            ],
        }
    complete = success and coverage["is_complete"] is True and not local["missing_checks"]
    return {
        **local,
        "version": 1,
        "engine": VERSION,
        "execution_successful": success,
        "complete": complete,
        "score": risk["score"],
        "recommendation": risk["recommendation"],
        "findings": issues + local["l2"],
        "coverage": {
            k: coverage.get(k)
            for k in (
                "total_components",
                "scanned_components",
                "partially_inspected_files",
                "entirely_uninspected_files",
            )
        },
        "offline": True,
        "llm_requested": False,
        "suppressed_count": doc.get("suppressed_count", 0),
    }


async def _bounded(stream: asyncio.StreamReader, limit: int) -> bytes:
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) + len(chunk) > limit:
            raise ValueError("report_too_large")
        data.extend(chunk)
    return bytes(data)


async def scan(root: Path, declared: dict) -> dict:
    image = settings.skill_inspector_image
    local = await asyncio.to_thread(local_rules, root, declared)
    name = f"skill-inspection-{uuid.uuid4()}"
    try:
        if not configured():
            raise ValueError("image_unavailable")
        args = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--user=65534:65534",
            "--pids-limit=128",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=512m",
            "--memory=2g",
            "--cpus=2",
            "-v",
            f"{await asyncio.to_thread(root.resolve)}:/pkg:ro",
            "-e",
            "SKILLSPECTOR_OSV_DB_PATH=/osv",
        ]
        if settings.skill_osv_root and osv_version() not in ("expired", "missing"):
            from .osv import version

            snapshot = await asyncio.to_thread(Path(settings.skill_osv_root).resolve, strict=True)
            if await asyncio.to_thread(version, snapshot) != osv_version():
                raise ValueError("snapshot_changed")
            args.extend(["-v", f"{snapshot}:/osv:ro"])
        args.extend([image, "scan", "/pkg", "--no-llm", "-f", "json"])
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        if not proc.stdout or not proc.stderr:
            raise ValueError("pipe_missing")
        try:
            async with asyncio.timeout(240):
                raw, _, code = await asyncio.gather(
                    _bounded(proc.stdout, LIMIT), _bounded(proc.stderr, 1024**2), proc.wait()
                )
                return normalize(raw, code, local)
        finally:
            if proc.returncode is None:
                proc.kill()
                kill = await asyncio.create_subprocess_exec(
                    "docker",
                    "rm",
                    "-f",
                    name,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(kill.wait(), 10)
    except (OSError, ValueError, TypeError, TimeoutError, KeyError, RecursionError):
        return {
            **local,
            "version": 1,
            "complete": False,
            "execution_successful": False,
            "score": None,
            "recommendation": "UNKNOWN",
            "findings": local["l2"],
            "missing_checks": [*local["missing_checks"], "scanner_failed"],
        }
