from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .config_service import applied_config
from .docker_api import client_for
from .models import Node
from .settings import settings

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
JOB_ERROR_RE = re.compile(
    r"Oxidized::Node\s+--\s+(?P<address>\S+)\s+raised\s+(?P<class>[\w:]+)"
    r"(?:\s+with msg\s+\"(?P<message>.*)\")?"
)
JOB_NAME_RE = re.compile(r"Job '(?P<job>[^'\]]*)")
LEADING_TIMESTAMP_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
AUTH_USER_RE = re.compile(r"for user ([^@\s]+)@")
CRASH_HEADER_RE = re.compile(r"^(?P<message>.*?)\s*\[(?P<class>[\w:]+)\]$")
MAX_CRASH_BYTES = 200_000
MAX_BACKTRACE_LINES = 40
AUTH_ERROR_WINDOW_SECONDS = 300


def _classify(error_class: str, message: str) -> tuple[str, dict[str, str]]:
    lowered = f"{error_class} {message}".casefold()
    if "authenticationfailed" in lowered:
        match = AUTH_USER_RE.search(message)
        return "node.auth_failed", {"user": match.group(1) if match else "?"}
    if "hostkeyunknown" in lowered:
        return "node.host_key_unknown", {}
    if "connectiontimeout" in lowered or "timeout" in lowered:
        return "node.connection_timeout", {}
    if "econnrefused" in lowered or "connection refused" in lowered:
        return "node.connection_refused", {}
    if "name or service not known" in lowered or "getaddrinfo" in lowered or "socketerror" in lowered:
        return "node.dns_error", {}
    if "nomethoderror" in lowered or "creating crashfile" in lowered:
        return "node.crash", {"class": error_class.rsplit("::", 1)[-1]}
    return "node.connection_error", {"class": error_class.rsplit("::", 1)[-1]}


def _timestamp(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except ValueError:
        return value


def _crash_directory(db: Session) -> tuple[Path, bool]:
    try:
        config = applied_config(db)
    except Exception:  # noqa: BLE001 - on-demand diagnostics must never fail
        config = {}
    crash = config.get("crash") if isinstance(config.get("crash"), dict) else {}
    raw = str(crash.get("directory") or "~/.config/oxidized/crashes")
    raw = raw.replace("~/.config/oxidized", str(settings.oxidized_config_dir), 1)
    path = Path(raw)
    if not path.is_absolute():
        path = settings.oxidized_config_dir / path
    return path, bool(crash.get("hostnames"))


def _read_crash(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_CRASH_BYTES:
            return None
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = [line.rstrip() for line in content.splitlines()]
    if len(lines) < 2:
        return None
    at = lines[0].strip() or None
    header = CRASH_HEADER_RE.match(lines[1].strip())
    message = header.group("message") if header else lines[1].strip()
    error_class = header.group("class") if header else None
    backtrace = [
        line.strip()
        for line in lines[2:]
        if line.strip() and not set(line.strip()) <= {"-"}
    ]
    return {
        "at": at,
        "message": message,
        "error_class": error_class,
        "backtrace": backtrace[:MAX_BACKTRACE_LINES],
    }


def _crash_detail(db: Session, node: Node) -> dict[str, Any] | None:
    directory, hostnames = _crash_directory(db)
    names = [node.name, node.address] if hostnames else [node.address, node.name]
    candidates = [directory / name for name in names if name]
    existing = []
    for candidate in candidates:
        try:
            existing.append((candidate.stat().st_mtime, candidate))
        except OSError:
            continue
    if not existing:
        return None
    existing.sort(reverse=True)
    return _read_crash(existing[0][1])


def _line_time(line: Any, text: str) -> datetime | None:
    raw = getattr(line, "timestamp", None)
    if not raw:
        match = LEADING_TIMESTAMP_RE.match(text.strip())
        raw = match.group("ts") if match else None
    if not raw:
        return None
    value = str(raw).strip()
    if value.endswith(" UTC"):
        value = value[:-4] + "+00:00"
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    if len(value) > 10 and value[10] == " ":
        value = value[:10] + "T" + value[11:]
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _line_matches_node(job: str | None, address: str, node: Any) -> bool:
    node_address = getattr(node, "address", None)
    if node_address and address == node_address:
        return True
    if not job:
        return False
    node_name = str(getattr(node, "name", "") or "")
    if job == node_name:
        return True
    # SemanticLogger shortens thread names to 30 characters, which can cut
    # "Job 'long-node-name'" before the closing quote.
    return len(job) >= 8 and node_name.startswith(job)


def _parse_error_line(line: Any, node: Any) -> tuple[dict[str, Any], datetime | None] | None:
    raw_text = str(getattr(line, "text", "") or "")
    text = ANSI_ESCAPE_RE.sub("", raw_text)
    match = JOB_ERROR_RE.search(text)
    if match is None:
        return None
    job_match = JOB_NAME_RE.search(text)
    job = job_match.group("job").strip() if job_match else None
    address = match.group("address")
    if not _line_matches_node(job, address, node):
        return None
    error_class = match.group("class")
    message = match.group("message") or ""
    code, params = _classify(error_class, message)
    raw_time = getattr(line, "timestamp", None)
    if not raw_time:
        leading = LEADING_TIMESTAMP_RE.match(text.strip())
        raw_time = leading.group("ts") if leading else None
    result = {
        "code": code,
        "params": params,
        "error_class": error_class,
        "at": _timestamp(str(raw_time)) if raw_time else None,
        "crash": None,
        "message": message,
    }
    return result, _line_time(line, text)


def _node_errors(lines: list[Any], node: Any, limit: int = 250) -> list[tuple[dict[str, Any], datetime | None]]:
    result: list[tuple[dict[str, Any], datetime | None]] = []
    for line in reversed(lines):
        parsed = _parse_error_line(line, node)
        if parsed is None:
            continue
        result.append(parsed)
        if len(result) >= limit:
            break
    return result


def latest_error_from_lines(lines: list[Any], node: Any) -> dict[str, Any] | None:
    errors = _node_errors(lines, node, limit=1)
    return errors[0][0] if errors else None


def auth_error_from_lines(
    lines: list[Any],
    node: Any,
    *,
    window_seconds: int = AUTH_ERROR_WINDOW_SECONDS,
) -> dict[str, Any] | None:
    errors = _node_errors(lines, node)
    if not errors:
        return None
    latest_time = errors[0][1]
    if latest_time is None:
        for result, _when in errors[:10]:
            if result["code"] == "node.auth_failed":
                return result
        return None
    for result, when in errors:
        if when is not None and (latest_time - when).total_seconds() > window_seconds:
            break
        if result["code"] == "node.auth_failed":
            return result
    return None


def latest_error(db: Session, node: Node) -> dict[str, Any] | None:
    """Read the latest Oxidized node exception from the container log.

    Oxidized's HTTP API exposes only success/no_connection/never, so the useful
    reason lives in its log. This is deliberately on-demand: it runs for the
    node detail endpoint, not for every node in a list.
    """

    lines = client_for(db).log_snapshot(tail=2000)
    result = latest_error_from_lines(lines, node)
    if result is None:
        return None
    message = str(result.pop("message", ""))
    if result["code"] == "node.crash" or "crash" in message.casefold():
        result["crash"] = _crash_detail(db, node)
    return result
