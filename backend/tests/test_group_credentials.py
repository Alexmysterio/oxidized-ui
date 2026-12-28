from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import credential_service, node_test_service
from app.config_service import get_draft_revision, revision_config
from app.db import SessionLocal
from app.docker_api import LogLine
from app.models import AuditLog, Node, NodeCredentialState
from app.oxidized import OxidizedNode
from app.settings import settings
from tests.conftest import make_node


def _wait_job(admin, job_id: int, timeout: float = 8.0):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = admin.get(f"/api/jobs/{job_id}")
        assert last.status_code == 200, last.text
        if last.json()["status"] in {"succeeded", "failed", "cancelled"}:
            return last.json()
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {last.text if last else 'no response'}")


def _apply_draft(admin) -> None:
    current = admin.get("/api/config").json()
    draft = admin.get("/api/config").json().get("draft")
    assert draft is not None
    applied = admin.post("/api/config/apply", json={"revision_id": draft["id"], "restart": True})
    assert applied.status_code == 202, applied.text
    job = _wait_job(admin, applied.json()["id"])
    assert job["status"] == "succeeded", job
    assert admin.get("/api/config").json()["draft"] is None
    assert current is not None


def _create_group_with_fallback(admin) -> tuple[str, str]:
    created = admin.post(
        "/api/groups",
        json={
            "name": "core",
            "credentials": [
                {"name": "Principal", "username": "primary", "password": "primary-pass"},
                {"name": "Respaldo", "username": "backup", "password": "backup-pass"},
            ],
            "vars": {},
        },
    )
    assert created.status_code == 201, created.text
    groups = created.json()["group"]
    return groups["credentials"][0]["id"], groups["credentials"][1]["id"]


def _draft_group(name: str = "core") -> dict:
    with SessionLocal() as db:
        revision = get_draft_revision(db)
        assert revision is not None
        return revision_config(revision)["groups"][name]


def test_group_multiple_credentials_crud_reorder_and_redaction(client: TestClient, admin, fake_clients):
    first_id, second_id = _create_group_with_fallback(admin)
    listed = admin.get("/api/groups").json()["groups"][0]
    assert listed["has_password"] is True
    assert listed["username"] == "primary"
    assert listed["credential_count"] == 2
    assert [item["username"] for item in listed["credentials"]] == ["primary", "backup"]
    assert [item["name"] for item in listed["credentials"]] == ["Principal", "Respaldo"]
    assert all(item["has_password"] for item in listed["credentials"])
    assert "primary-pass" not in admin.get("/api/groups").text
    assert "backup-pass" not in admin.get("/api/groups").text

    stored = _draft_group()
    assert [item["username"] for item in stored["credentials"]] == ["primary", "backup"]
    assert [item["name"] for item in stored["credentials"]] == ["Principal", "Respaldo"]
    assert [item["password"] for item in stored["credentials"]] == ["primary-pass", "backup-pass"]
    assert stored["username"] == "primary"
    assert stored["password"] == "primary-pass"

    reordered = admin.patch(
        "/api/groups/core",
        json={
            "credentials": [
                {"id": second_id, "username": "backup-renamed"},
                {"id": first_id, "username": "primary", "password": "new-primary-pass"},
                {"username": "third", "password": "third-pass"},
            ]
        },
    )
    assert reordered.status_code == 200, reordered.text
    group = reordered.json()["group"]
    assert [item["username"] for item in group["credentials"]] == ["backup-renamed", "primary", "third"]
    assert group["username"] == "backup-renamed"
    assert "new-primary-pass" not in reordered.text
    stored = _draft_group()
    assert [item.get("name") for item in stored["credentials"]] == ["Respaldo", "Principal", None]
    assert [item["password"] for item in stored["credentials"]] == [
        "backup-pass",
        "new-primary-pass",
        "third-pass",
    ]
    assert stored["username"] == "backup-renamed"
    assert stored["password"] == "backup-pass"

    removed = admin.patch(
        "/api/groups/core",
        json={"credentials": [{"id": first_id, "username": "primary"}]},
    )
    assert removed.status_code == 200, removed.text
    assert [item["username"] for item in removed.json()["group"]["credentials"]] == ["primary"]

    cleared = admin.patch("/api/groups/core", json={"credentials": []})
    assert cleared.status_code == 200, cleared.text
    group = cleared.json()["group"]
    assert group["has_password"] is False
    assert group["username"] is None
    assert group["credentials"] == []
    stored = _draft_group()
    assert "credentials" not in stored
    assert "password" not in stored
    assert "username" not in stored

    invalid_new = admin.patch("/api/groups/core", json={"credentials": [{"username": "new"}]})
    assert invalid_new.status_code == 422
    assert invalid_new.json()["error"]["code"] == "group.invalid_credentials"
    invalid_id = admin.patch(
        "/api/groups/core",
        json={"credentials": [{"id": "missing", "username": "new", "password": "x"}]},
    )
    assert invalid_id.status_code == 422
    assert invalid_id.json()["error"]["code"] == "group.invalid_credentials"


def test_group_legacy_single_credential_can_be_edited_as_list(client: TestClient, admin):
    created = admin.post(
        "/api/groups",
        json={"name": "legacy", "username": "old-user", "password": "old-pass"},
    )
    assert created.status_code == 201, created.text
    group = created.json()["group"]
    assert group["credentials"] == [{"id": "legacy", "name": "", "username": "old-user", "has_password": True}]

    updated = admin.patch(
        "/api/groups/legacy",
        json={
            "credentials": [
                {"id": "legacy", "username": "new-user"},
                {"username": "fallback", "password": "fallback-pass"},
            ]
        },
    )
    assert updated.status_code == 200, updated.text
    assert [item["username"] for item in updated.json()["group"]["credentials"]] == ["new-user", "fallback"]
    stored = _draft_group("legacy")
    assert stored["credentials"][0]["password"] == "old-pass"
    assert stored["username"] == "new-user"
    assert stored["password"] == "old-pass"


def test_group_model_override_supports_multiple_credentials(client: TestClient, admin):
    created = admin.post(
        "/api/groups",
        json={
            "name": "models",
            "credentials": [{"name": "Shared", "username": "shared", "password": "shared-pass"}],
            "models": {
                "ios": {
                    "credentials": [
                        {"name": "IOS primary", "username": "ios-primary", "password": "ios-pass-1"},
                        {"name": "IOS backup", "username": "ios-backup", "password": "ios-pass-2"},
                    ]
                }
            },
        },
    )
    assert created.status_code == 201, created.text
    group = created.json()["group"]
    assert [item["username"] for item in group["models"]["ios"]["credentials"]] == ["ios-primary", "ios-backup"]
    assert [item["name"] for item in group["models"]["ios"]["credentials"]] == ["IOS primary", "IOS backup"]
    stored = _draft_group("models")["models"]["ios"]
    assert [item["name"] for item in stored["credentials"]] == ["IOS primary", "IOS backup"]
    assert [item["password"] for item in stored["credentials"]] == ["ios-pass-1", "ios-pass-2"]
    assert stored["username"] == "ios-primary"
    assert stored["password"] == "ios-pass-1"


def test_source_payload_uses_active_group_credential_and_effective_index(
    client: TestClient, admin, fake_clients
):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username=None,
            password=None,
            enable=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    headers = {"X-Oxidized-Source-Token": settings.oxidized_source_token}

    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "primary"
    assert row["password"] == "primary-pass"

    with SessionLocal() as db:
        node = db.get(Node, node_id)
        assert node is not None
        config = credential_service.applied_config(db)
        groups = config["groups"]
        scope = credential_service.resolve_node_credential_scope(node, config, groups)
        assert scope is not None and len(scope.entries) == 2
        state = NodeCredentialState(
            node_id=node.id,
            fingerprint=credential_service.credentials_fingerprint(scope),
            active_index=1,
            exhausted=False,
        )
        db.add(state)
        db.commit()

    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "backup"
    assert row["password"] == "backup-pass"
    detail = admin.get(f"/api/nodes/{node_id}").json()
    assert detail["effective"]["username"]["value"] == "backup"
    assert detail["effective"]["username"]["source"] == "group"


def _live_node(status: str, finished: datetime) -> OxidizedNode:
    return OxidizedNode(
        name="node-fallback",
        full_name="core/node-fallback",
        address="10.20.0.11",
        group="core",
        model="ios",
        status=status,
        last_started=finished - timedelta(seconds=2),
        last_finished=finished,
        last_time=2,
        mtime=None,
    )


def _auth_log_line(username: str, when: str) -> LogLine:
    return LogLine(
        timestamp=when,
        stream="stdout",
        level="warn",
        text=(
            "W [16:Job 'node-fallback'] Oxidized::Node -- 10.20.0.11 raised "
            f'Net::SSH::AuthenticationFailed with msg "Authentication failed for user {username}@10.20.0.11"'
        ),
    )


def test_credential_fallback_rotates_retries_and_exhausts(client: TestClient, admin, fake_clients):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username=None,
            password=None,
            enable=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    fake_clients.oxidized.reload_calls = 0
    fake_clients.oxidized.next_calls.clear()

    first_failure = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
    fake_clients.docker.lines = [
        _auth_log_line("primary", "2026-12-28T10:00:00Z"),
        LogLine(
            timestamp="2026-12-28T10:00:01Z",
            stream="stdout",
            level="warn",
            text=(
                "W [16:Job 'node-fallback' node.rb:72] Oxidized::Node -- 10.20.0.11 raised "
                'Timeout::Error with msg "timed out waiting for prompt"'
            ),
        ),
    ]
    with SessionLocal() as db:
        assert credential_service.process_credential_fallbacks(db, [_live_node("fail", first_failure)]) == 1
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 1
        assert state.exhausted is False
        assert state.last_failure_key is not None
        audit = db.scalar(select(AuditLog).where(AuditLog.action_code == "node.credential_rotated"))
        assert audit is not None
        assert audit.action_params["to_index"] == 2
        assert audit.action_params["username"] == "backup"
        assert audit.action_params["credential_name"] == "Respaldo"
    assert fake_clients.oxidized.reload_calls == 1
    assert fake_clients.oxidized.next_calls == ["node-fallback"]

    headers = {"X-Oxidized-Source-Token": settings.oxidized_source_token}
    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "backup"
    assert row["password"] == "backup-pass"

    with SessionLocal() as db:
        assert credential_service.process_credential_fallbacks(db, [_live_node("fail", first_failure)]) == 0
    assert fake_clients.oxidized.reload_calls == 1
    assert fake_clients.oxidized.next_calls == ["node-fallback"]

    success = first_failure + timedelta(minutes=1)
    with SessionLocal() as db:
        credential_service.process_credential_fallbacks(db, [_live_node("success", success)])
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 1
        assert state.exhausted is False
        assert state.last_failure_key is None

    second_failure = success + timedelta(minutes=1)
    fake_clients.docker.lines = [_auth_log_line("backup", "2026-12-28T10:02:00Z")]
    with SessionLocal() as db:
        assert credential_service.process_credential_fallbacks(db, [_live_node("fail", second_failure)]) == 0
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 0
        assert state.exhausted is True
    assert fake_clients.oxidized.reload_calls == 2
    assert fake_clients.oxidized.next_calls == ["node-fallback"]


def test_credential_fallback_ignores_non_auth_failures(client: TestClient, admin, fake_clients):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username=None,
            password=None,
            enable=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    fake_clients.oxidized.reload_calls = 0
    fake_clients.oxidized.next_calls.clear()
    fake_clients.docker.lines = [
        LogLine(
            timestamp="2026-12-28T10:00:00Z",
            stream="stdout",
            level="debug",
            text=(
                "D [16:Job 'node-fallback'] Oxidized::Node -- 10.20.0.11 raised "
                'Net::SSH::ConnectionTimeout with msg "connection timed out"'
            ),
        )
    ]
    with SessionLocal() as db:
        assert credential_service.process_credential_fallbacks(
            db, [_live_node("fail", datetime(2026, 12, 28, 10, 0, tzinfo=UTC))]
        ) == 0
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 0
        assert state.last_failure_key is not None
    assert fake_clients.oxidized.reload_calls == 0
    assert fake_clients.oxidized.next_calls == []


def test_internal_hook_rotates_immediately_and_poller_does_not_repeat(
    client: TestClient, admin, fake_clients
):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username=None,
            password=None,
            enable=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    finished = datetime(2026, 12, 28, 12, 28, 21, tzinfo=UTC)
    live = _live_node("no_connection", finished)
    fake_clients.oxidized.nodes = [live]
    fake_clients.oxidized.reload_calls = 0
    fake_clients.oxidized.next_calls.clear()
    headers = {"X-Oxidized-Source-Token": settings.oxidized_source_token}

    unauthorized = client.post("/api/internal/credentials/failure", data={"name": "node-fallback"})
    assert unauthorized.status_code == 401
    failed_hook = client.post(
        "/api/internal/credentials/failure",
        headers=headers,
        data={
            "name": "node-fallback",
            "status": "no_connection",
            "err_type": "Net::SSH::AuthenticationFailed",
            "err_reason": "Authentication failed for user primary@10.20.0.11",
        },
    )
    assert failed_hook.status_code == 200, failed_hook.text
    assert failed_hook.json()["rotated"] == 1
    assert fake_clients.oxidized.reload_calls == 1
    assert fake_clients.oxidized.next_calls == ["node-fallback"]
    with SessionLocal() as db:
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 1

    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "backup"
    assert row["password"] == "backup-pass"

    # The poller may still see the same Oxidized failure event; it must not rotate twice.
    with SessionLocal() as db:
        assert credential_service.process_credential_fallbacks(db, [live]) == 0
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 1
    assert fake_clients.oxidized.reload_calls == 1
    assert fake_clients.oxidized.next_calls == ["node-fallback"]

    # A fresh failure with the second credential exhausts the list and resets to the first.
    second = _live_node("no_connection", finished + timedelta(seconds=20))
    fake_clients.oxidized.nodes = [second]
    failed_again = client.post(
        "/api/internal/credentials/failure",
        headers=headers,
        data={
            "name": "node-fallback",
            "status": "no_connection",
            "err_type": "Net::SSH::AuthenticationFailed",
            "err_reason": "Authentication failed for user backup@10.20.0.11",
        },
    )
    assert failed_again.status_code == 200, failed_again.text
    assert failed_again.json()["rotated"] == 0
    assert fake_clients.oxidized.reload_calls == 2
    assert fake_clients.oxidized.next_calls == ["node-fallback"]
    with SessionLocal() as db:
        state = db.get(NodeCredentialState, node_id)
        assert state is not None
        assert state.active_index == 0
        assert state.exhausted is True


def test_managed_credential_hook_is_rendered_and_token_is_masked():
    from app.config_model import credential_fallback_hook_cmd, default_config, render_effective_config

    rendered = render_effective_config(default_config())
    assert "oxidized_ui_credential_fallback" in rendered
    assert "/api/internal/credentials/failure" in rendered
    assert "events:" in rendered and "node_fail" in rendered
    assert settings.oxidized_source_token in rendered
    preview = render_effective_config(default_config(), preview=True)
    assert settings.oxidized_source_token not in preview
    assert "<managed-source-token>" in preview
    cmd = credential_fallback_hook_cmd("tok$en")
    assert '\\$en' in cmd


def test_node_own_credentials_join_group_fallback_candidates(client: TestClient, admin, fake_clients):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username="admin",
            password="node-old-password",
            enable=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    headers = {"X-Oxidized-Source-Token": settings.oxidized_source_token}
    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "admin"
    assert row["password"] == "node-old-password"

    with SessionLocal() as db:
        node = db.get(Node, node_id)
        assert node is not None
        config = credential_service.applied_config(db)
        scope = credential_service.resolve_node_credential_scope(node, config, config["groups"])
        assert scope is not None
        assert [entry["username"] for entry in scope.entries] == ["admin", "primary", "backup"]
        assert [entry["password"] for entry in scope.entries] == [
            "node-old-password",
            "primary-pass",
            "backup-pass",
        ]
        state = NodeCredentialState(
            node_id=node.id,
            fingerprint=credential_service.credentials_fingerprint(scope),
            active_index=2,
            exhausted=False,
        )
        db.add(state)
        db.commit()

    source = client.get("/api/internal/source/nodes", headers=headers).json()
    row = next(item for item in source if item["name"] == "node-fallback")
    assert row["username"] == "backup"
    assert row["password"] == "backup-pass"


def test_test_connection_tries_fallback_credentials(client: TestClient, admin, fake_clients, monkeypatch):
    _create_group_with_fallback(admin)
    _apply_draft(admin)
    created = admin.post(
        "/api/nodes",
        json=make_node(
            name="node-fallback",
            group_name="core",
            username=None,
            password=None,
            enable=None,
            port=None,
        ),
    )
    assert created.status_code == 201, created.text
    node_id = int(created.json()["node"]["id"])
    attempts: list[str] = []

    class FakeSSHClient:
        def load_host_keys(self, filename):
            return None

        def set_missing_host_key_policy(self, policy):
            return None

        def connect(self, host, port, username, password, **kwargs):
            attempts.append(f"{username}:{password}")
            if username == "primary":
                raise node_test_service.paramiko.AuthenticationException("denied")

        def invoke_shell(self):
            return self

        def send(self, data):
            return None

        def recv_ready(self):
            return False

        def close(self):
            return None

    monkeypatch.setattr(node_test_service, "ensure_safe_target", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        node_test_service,
        "ping_host",
        lambda address: {"reachable": True, "rtt_ms": 1.0, "message": "ok"},
    )
    monkeypatch.setattr(
        node_test_service.socket,
        "create_connection",
        lambda *args, **kwargs: __import__("contextlib").nullcontext(),
    )
    monkeypatch.setattr(node_test_service.paramiko, "SSHClient", FakeSSHClient)

    with SessionLocal() as db:
        node = db.get(Node, node_id)
        assert node is not None
        result = node_test_service.test_connection(db, node)
    assert result["authenticated"] is True
    assert result["message"] == "ok"
    assert attempts == ["primary:primary-pass", "backup:backup-pass"]
