from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import node_error_service
from .audit import add_audit
from .config_model import scope_credential_entries
from .config_service import applied_config
from .crypto import decrypt_optional
from .errors import AppError
from .models import Node, NodeCredentialState
from .oxidized import client_for as oxidized_client_for
from .timeutil import ensure_utc, utcnow

logger = logging.getLogger("oxidized_ui.credentials")

MAX_FALLBACK_CREDENTIALS = 20
_CREDENTIAL_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class CredentialScope:
    source: str
    detail: str | None
    scope_key: str
    entries: tuple[dict[str, Any], ...]


def _scope_defines_credentials(scope: dict[str, Any]) -> bool:
    if "credentials" in scope:
        return True
    return bool(scope.get("username")) or scope.get("password") not in (None, "")


def _node_own_credential(node: Node, base_entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    username = node.username
    try:
        password = decrypt_optional(node.password_ciphertext)
    except Exception:  # noqa: BLE001 - a damaged secret must not hide fallback
        password = None
    if not username and not password:
        return None
    if not username and base_entries:
        username = base_entries[0]["username"]
    if not password and base_entries:
        password = base_entries[0]["password"]
    if not username or not password:
        return None
    return {"id": "node", "username": str(username), "password": str(password)}


def resolve_node_credential_scope(
    node: Node,
    config: dict[str, Any],
    groups: dict[str, Any],
) -> CredentialScope | None:
    if not node.group_name:
        return None
    group = groups.get(node.group_name)
    if not isinstance(group, dict):
        return None
    models = group.get("models") if isinstance(group.get("models"), dict) else {}
    group_model = models.get(node.model) if isinstance(models, dict) else None
    source = "group"
    detail: str | None = node.group_name
    scope_key = f"group:{node.group_name}"
    base_entries: list[dict[str, Any]] = []
    if isinstance(group_model, dict) and _scope_defines_credentials(group_model):
        base_entries = scope_credential_entries(group_model)
        if not base_entries:
            return None
        source = "group_model"
        detail = f"{node.group_name}/{node.model}"
        scope_key = f"group_model:{node.group_name}:{node.model}"
    elif _scope_defines_credentials(group):
        base_entries = scope_credential_entries(group)
        if not base_entries:
            return None
    else:
        return None

    entries = list(base_entries)
    if len(base_entries) >= 2:
        own = _node_own_credential(node, base_entries)
        if own is not None:
            combined: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for entry in [own, *base_entries]:
                key = (entry["username"], entry["password"])
                if key in seen:
                    continue
                seen.add(key)
                combined.append(entry)
            entries = combined
    return CredentialScope(
        source=source,
        detail=detail,
        scope_key=scope_key,
        entries=tuple(entries[:MAX_FALLBACK_CREDENTIALS]),
    )


def credentials_fingerprint(scope: CredentialScope) -> str:
    payload = {
        "scope": scope.scope_key,
        "entries": [[entry["id"], entry["username"], entry["password"]] for entry in scope.entries],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def active_credential_index(
    db: Session,
    node: Node,
    scope: CredentialScope,
    *,
    state: NodeCredentialState | None = None,
) -> int:
    if len(scope.entries) <= 1:
        return 0
    fingerprint = credentials_fingerprint(scope)
    row = state if state is not None else db.get(NodeCredentialState, node.id)
    if row is None or row.fingerprint != fingerprint:
        return 0
    index = int(row.active_index or 0)
    if 0 <= index < len(scope.entries):
        return index
    return 0


def active_credential(
    db: Session,
    node: Node,
    config: dict[str, Any],
    groups: dict[str, Any],
    *,
    state: NodeCredentialState | None = None,
) -> tuple[CredentialScope, dict[str, Any], int] | None:
    scope = resolve_node_credential_scope(node, config, groups)
    if scope is None:
        return None
    index = active_credential_index(db, node, scope, state=state)
    return scope, scope.entries[index], index


def _event_key(live: Any) -> str | None:
    finished = ensure_utc(getattr(live, "last_finished", None))
    status = str(getattr(live, "status", "") or "")
    if finished is None or not status:
        return None
    return f"{finished.isoformat()}|{status}"


def _ensure_state(
    db: Session,
    states: dict[int, NodeCredentialState],
    node: Node,
    fingerprint: str,
    base_index: int,
) -> NodeCredentialState:
    state = states.get(node.id)
    existing = db.get(NodeCredentialState, node.id)
    if existing is not None and existing is not state:
        state = existing
    if state is None:
        state = NodeCredentialState(
            node_id=node.id,
            fingerprint=fingerprint,
            active_index=base_index,
            exhausted=False,
            last_failure_key=None,
        )
        db.add(state)
        states[node.id] = state
        return state
    if state.fingerprint != fingerprint:
        state.fingerprint = fingerprint
        state.active_index = base_index
        state.exhausted = False
        state.last_failure_key = None
    state.updated_at = utcnow()
    return state


def _advance_credentials(
    db: Session,
    node: Node,
    scope: CredentialScope,
    state: NodeCredentialState,
    *,
    event_key: str,
) -> tuple[bool, dict[str, Any] | None]:
    state.last_failure_key = event_key
    state.updated_at = utcnow()
    current = int(state.active_index or 0)
    if current + 1 < len(scope.entries):
        next_index = current + 1
        entry = scope.entries[next_index]
        state.active_index = next_index
        state.exhausted = False
        logger.info(
            "Rotating credentials for node %s (%s): %s -> %s (%s)",
            node.name,
            node.group_name,
            current + 1,
            next_index + 1,
            entry.get("name") or entry["username"],
        )
        add_audit(
            db,
            actor=None,
            action_code="node.credential_rotated",
            action_params={
                "name": node.name,
                "group": node.group_name,
                "source": scope.source,
                "from_index": current + 1,
                "to_index": next_index + 1,
                "count": len(scope.entries),
                "username": entry["username"],
                "credential_name": entry.get("name"),
            },
            target_type="node",
            target_id=node.id,
        )
        return True, {"node": node, "scope": scope, "entry": entry}
    state.active_index = 0
    state.exhausted = True
    logger.warning(
        "All %s credentials failed for node %s (%s); stopping fallback until the next run",
        len(scope.entries),
        node.name,
        node.group_name,
    )
    return False, None


def _apply_reload_and_retry(
    db: Session,
    rotations: list[dict[str, Any]],
    *,
    reload_needed: bool,
) -> int:
    if not reload_needed:
        return 0
    client = oxidized_client_for(db)
    try:
        client.reload()
    except AppError:
        logger.warning("Credential fallback could not reload Oxidized source")
        return 0
    retried = 0
    for item in rotations:
        node = item["node"]
        try:
            client.next_node(node.name)
            retried += 1
        except AppError:
            logger.warning("Credential fallback could not queue node %s", node.name)
    return retried


def process_credential_fallbacks(
    db: Session,
    live_nodes: list[Any],
    *,
    log_lines: list[Any] | None = None,
) -> int:
    """Rotate group credentials for nodes that failed authentication."""
    with _CREDENTIAL_LOCK:
        return _process_credential_fallbacks(db, live_nodes, log_lines=log_lines)


def _process_credential_fallbacks(
    db: Session,
    live_nodes: list[Any],
    *,
    log_lines: list[Any] | None = None,
) -> int:
    config = applied_config(db)
    groups = config.get("groups") if isinstance(config.get("groups"), dict) else {}
    nodes_by_name = {node.name: node for node in db.scalars(select(Node)).all()}
    states = {state.node_id: state for state in db.scalars(select(NodeCredentialState)).all()}
    pending: list[tuple[Node, CredentialScope, dict[str, Any]]] = []
    changed = False

    for live in live_nodes:
        node = nodes_by_name.get(str(getattr(live, "name", "")))
        if node is None:
            continue
        status = str(getattr(live, "status", "") or "").casefold()
        existing_state = states.get(node.id)
        if status == "success":
            if existing_state is not None and (existing_state.exhausted or existing_state.last_failure_key):
                existing_state.exhausted = False
                existing_state.last_failure_key = None
                existing_state.updated_at = utcnow()
                changed = True
            continue
        if status in {"", "never", "none", "unknown"}:
            continue
        event_key = _event_key(live)
        if event_key is None:
            continue
        scope = resolve_node_credential_scope(node, config, groups)
        if scope is None or len(scope.entries) < 2:
            continue
        fingerprint = credentials_fingerprint(scope)
        base_index = 0
        if existing_state is not None and existing_state.fingerprint == fingerprint:
            index = int(existing_state.active_index or 0)
            if 0 <= index < len(scope.entries):
                base_index = index
        if (
            existing_state is not None
            and existing_state.fingerprint == fingerprint
            and existing_state.last_failure_key == event_key
        ):
            continue
        pending.append(
            (
                node,
                scope,
                {"fingerprint": fingerprint, "base_index": base_index, "event_key": event_key},
            )
        )

    if not pending:
        if changed:
            db.commit()
        return 0

    if log_lines is None:
        try:
            log_lines = node_error_service.client_for(db).log_snapshot(tail=20000)
        except AppError:
            logger.warning("Credential fallback skipped: Oxidized logs unavailable")
            if changed:
                db.commit()
            return 0

    rotations: list[dict[str, Any]] = []
    reload_needed = False
    for node, scope, meta in pending:
        event_key = str(meta["event_key"])
        state = _ensure_state(db, states, node, meta["fingerprint"], meta["base_index"])
        changed = True
        error = node_error_service.auth_error_from_lines(log_lines, node)
        if error is None:
            state.last_failure_key = event_key
            state.updated_at = utcnow()
            continue
        rotated, rotation = _advance_credentials(db, node, scope, state, event_key=event_key)
        reload_needed = True
        if rotated and rotation is not None:
            rotations.append(rotation)

    if changed:
        db.commit()
    return _apply_reload_and_retry(db, rotations, reload_needed=reload_needed)


def _hook_has_auth_failure(err_type: str, err_reason: str) -> bool:
    lowered = f"{err_type} {err_reason}".casefold()
    return "authenticationfailed" in lowered or "authentication failed" in lowered


def handle_node_failure_hook(
    db: Session,
    *,
    name: str,
    status: str = "",
    err_type: str = "",
    err_reason: str = "",
) -> int:
    """Fast path triggered by the managed Oxidized ``node_fail`` hook."""
    with _CREDENTIAL_LOCK:
        return _handle_node_failure_hook(
            db,
            name=name,
            status=status,
            err_type=err_type,
            err_reason=err_reason,
        )


def _handle_node_failure_hook(
    db: Session,
    *,
    name: str,
    status: str = "",
    err_type: str = "",
    err_reason: str = "",
) -> int:
    node = db.scalar(select(Node).where(Node.name_key == name.casefold()))
    if node is None:
        return 0
    config = applied_config(db)
    groups = config.get("groups") if isinstance(config.get("groups"), dict) else {}
    scope = resolve_node_credential_scope(node, config, groups)
    if scope is None or len(scope.entries) < 2:
        return 0
    fingerprint = credentials_fingerprint(scope)
    existing_state = db.get(NodeCredentialState, node.id)
    base_index = 0
    if existing_state is not None and existing_state.fingerprint == fingerprint:
        index = int(existing_state.active_index or 0)
        if 0 <= index < len(scope.entries):
            base_index = index

    event_key: str | None = None
    try:
        live_nodes = oxidized_client_for(db).list_nodes()
    except AppError:
        live_nodes = []
    for live in live_nodes:
        if str(getattr(live, "name", "")) == node.name:
            event_key = _event_key(live)
            break
    if event_key is None:
        event_key = f"hook:{ensure_utc(utcnow()).isoformat()}|{status or err_type or 'fail'}"
    if (
        existing_state is not None
        and existing_state.fingerprint == fingerprint
        and existing_state.last_failure_key == event_key
    ):
        return 0

    is_auth = _hook_has_auth_failure(err_type, err_reason)
    if not is_auth:
        try:
            log_lines = node_error_service.client_for(db).log_snapshot(tail=20000)
            is_auth = node_error_service.auth_error_from_lines(log_lines, node) is not None
        except AppError:
            is_auth = False
    if not is_auth:
        return 0

    state = _ensure_state(db, {}, node, fingerprint, base_index)
    rotated, rotation = _advance_credentials(db, node, scope, state, event_key=event_key)
    db.commit()
    rotations = [rotation] if rotated and rotation is not None else []
    return _apply_reload_and_retry(db, rotations, reload_needed=True)
