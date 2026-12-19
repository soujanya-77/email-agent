"""HTTP API and dashboard integration tests (FastAPI + demo workspace)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from inboxpilot.gateway.demo import DemoWorkspaceGateway
from inboxpilot.llm import HeuristicEngine
from inboxpilot.server import create_app

from conftest import SIM_NOW, TZ

HEADERS = {"X-InboxPilot-Request": "1"}


@pytest.fixture
def client(settings):
    gateway = DemoWorkspaceGateway(
        settings.data_dir, owner_name=settings.owner_name, owner_email=settings.owner_email, tz_name=settings.timezone
    )
    app = create_app(
        settings,
        gateway=gateway,
        engine=HeuristicEngine(),
        now_fn=lambda: SIM_NOW,
    )
    with TestClient(app) as test_client:
        yield test_client


def _run_triage(client: TestClient) -> dict:
    response = client.post("/api/triage/run", json={"limit": 50}, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def _workspace_state(settings) -> dict:
    return json.loads(Path(settings.demo_workspace_path).read_text(encoding="utf-8"))


def test_static_pages_and_health(client):
    root = client.get("/")
    assert root.status_code == 200
    assert "InboxPilot" in root.text
    assert root.headers["cache-control"] == "no-cache"

    for asset in ("/static/app.js", "/static/styles.css", "/static/favicon.svg"):
        response = client.get(asset)
        assert response.status_code == 200, asset
        assert len(response.content) > 100

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200

    health = client.get("/api/health").json()
    assert health == {
        "status": "ok",
        "version": "1.0.0",
        "workspace_mode": "demo",
        "workspace_transport": "rest",
        "engine": "heuristic-offline-v1",
    }


def test_empty_dashboard_is_a_preview_without_sending(client):
    payload = client.get("/api/dashboard").json()
    assert payload["stats"] == {
        "total": 0,
        "labeled": 0,
        "needs_attention": 0,
        "routine": 0,
        "pending_drafts": 0,
        "sent_drafts": 0,
        "rejected_drafts": 0,
    }
    assert payload["emails"] == []
    assert payload["drafts"] == []
    assert payload["activity"] == []
    assert payload["digest"]["sent"] is False
    assert payload["digest"]["status"] == "preview"
    assert payload["digest"]["email_count"] == 0  # no processed emails yet
    assert payload["digest"]["subject"].startswith("Morning Digest")
    assert payload["workspace"]["owner_email"] == "soujanya@example.com"
    assert payload["workspace"]["now"] == SIM_NOW.isoformat()
    assert payload["workspace"]["timezone"] == TZ
    assert len(payload["labels"]) == 6
    assert all(label["count"] == 0 for label in payload["labels"])
    assert len(payload["calendar"]["events"]) == 3  # today's three demo events


def test_mutations_require_the_dashboard_header(client):
    attempts = [
        ("post", "/api/triage/run", {"limit": 10}),
        ("patch", "/api/drafts/whatever", {"subject": "x"}),
        ("post", "/api/drafts/whatever/approve", None),
        ("post", "/api/drafts/whatever/reject", None),
        ("post", "/api/digest/send", None),
    ]
    for method, url, body in attempts:
        kwargs = {"json": body} if body is not None else {}
        response = getattr(client, method)(url, **kwargs)
        assert response.status_code == 403, (method, url, response.status_code)
        assert "X-InboxPilot-Request" in response.json()["detail"]

    # Wrong header value is also rejected.
    response = client.post("/api/triage/run", json={"limit": 10}, headers={"X-InboxPilot-Request": "0"})
    assert response.status_code == 403

    # Read-only endpoints stay open.
    assert client.get("/api/dashboard").status_code == 200
    assert client.get("/api/emails").status_code == 200
    assert client.get("/api/drafts").status_code == 200


def test_triage_run_dashboard_and_email_filters(client, settings):
    body = _run_triage(client)
    assert body["ok"] is True
    result = body["result"]
    assert result["fetched"] == 50
    assert result["newly_processed"] == 50
    assert result["drafts_created"] == 11
    assert result["needs_human"] == 25
    assert result["engine"] == "heuristic-offline-v1"

    dashboard = body["dashboard"]
    assert dashboard["stats"] == {
        "total": 50,
        "labeled": 50,
        "needs_attention": 25,
        "routine": 11,
        "pending_drafts": 11,
        "sent_drafts": 0,
        "rejected_drafts": 0,
    }
    assert len(dashboard["emails"]) == 50
    assert len(dashboard["drafts"]) == 11
    assert all(d["status"] == "pending" for d in dashboard["drafts"])
    assert all(d["edited_by_user"] is False for d in dashboard["drafts"])
    assert sum(label["count"] for label in dashboard["labels"]) == 50
    assert dashboard["digest"]["sent"] is False
    assert len(dashboard["activity"]) == 12  # capped at 12 most recent entries

    # Emails can be filtered by label, needs_human and free-text search.
    action = client.get("/api/emails", params={"label": "Action Needed"}).json()["emails"]
    assert len(action) == 10
    assert all(email["label"] == "Action Needed" for email in action)

    attention = client.get("/api/emails", params={"needs_human": "true", "limit": 200}).json()["emails"]
    assert len(attention) == 25
    assert all(email["needs_human"] for email in attention)

    found = client.get("/api/emails", params={"search": "NPTEL exam hall ticket"}).json()["emails"]
    assert len(found) == 1
    assert found[0]["label"] == "Action Needed"
    assert found[0]["draft_id"]

    unknown = client.get("/api/emails", params={"label": "Bogus"})
    assert unknown.status_code == 422
    assert "Unknown label" in unknown.json()["detail"]

    # A second run is idempotent.
    again = _run_triage(client)["result"]
    assert again["newly_processed"] == 0
    assert again["skipped"] == 50
    assert again["drafts_created"] == 0
    assert len(client.get("/api/drafts").json()["drafts"]) == 11


def test_draft_edit_approve_reject_flow(client, settings):
    _run_triage(client)
    drafts = client.get("/api/drafts", params={"status": "pending"}).json()["drafts"]
    assert len(drafts) == 11
    first, second, third = drafts[0], drafts[1], drafts[2]

    # ---- edit: validation errors
    assert client.patch(f"/api/drafts/{first['id']}", json={}, headers=HEADERS).status_code == 422
    empty_subject = client.patch(f"/api/drafts/{first['id']}", json={"subject": "   "}, headers=HEADERS)
    assert empty_subject.status_code == 422
    assert "Subject cannot be empty" in empty_subject.json()["detail"]
    empty_body = client.patch(f"/api/drafts/{first['id']}", json={"body": " \n "}, headers=HEADERS)
    assert empty_body.status_code == 422
    assert "body cannot be empty" in empty_body.json()["detail"]
    missing = client.patch("/api/drafts/draft-does-not-exist", json={"subject": "Re: x"}, headers=HEADERS)
    assert missing.status_code == 404

    # ---- edit: success, including header-injection characters being collapsed
    edited = client.patch(
        f"/api/drafts/{first['id']}",
        json={"subject": "Re: Edited subject\r\nBcc: attacker@example.com", "body": "Hi,\n\nEdited body from the dashboard.\n\nBest,\nSoujanya"},
        headers=HEADERS,
    )
    assert edited.status_code == 200, edited.text
    edited_payload = edited.json()
    assert edited_payload["ok"] is True
    assert edited_payload["draft"]["edited_by_user"] is True
    assert "\n" not in edited_payload["draft"]["subject"]
    assert "\r" not in edited_payload["draft"]["subject"]
    assert edited_payload["draft"]["body"] == "Hi,\n\nEdited body from the dashboard.\n\nBest,\nSoujanya"
    assert edited_payload["dashboard"]["stats"]["pending_drafts"] == 11

    # ---- approve: sends exactly once, with the edited content
    approved = client.post(f"/api/drafts/{first['id']}/approve", headers=HEADERS)
    assert approved.status_code == 200, approved.text
    approved_payload = approved.json()
    assert approved_payload["sent"] is True
    assert approved_payload["draft"]["status"] == "sent"
    assert approved_payload["draft"]["sent_at"] is not None
    assert approved_payload["dashboard"]["stats"]["pending_drafts"] == 10
    assert approved_payload["dashboard"]["stats"]["sent_drafts"] == 1

    state = _workspace_state(settings)
    outbox = [item for item in state["outbox"] if item["kind"] == "email"]
    assert len(outbox) == 1
    assert outbox[0]["subject"] == edited_payload["draft"]["subject"]
    assert outbox[0]["body"] == edited_payload["draft"]["body"]
    assert outbox[0]["to"] == first["to_email"]
    assert outbox[0]["in_reply_to"] == first["email_id"]

    # Second approval / rejection / edit of a sent draft is a conflict.
    assert client.post(f"/api/drafts/{first['id']}/approve", headers=HEADERS).status_code == 409
    assert client.post(f"/api/drafts/{first['id']}/reject", headers=HEADERS).status_code == 409
    assert client.patch(f"/api/drafts/{first['id']}", json={"subject": "Re: x"}, headers=HEADERS).status_code == 409

    # Sent tab / filter includes it.
    sent = client.get("/api/drafts", params={"status": "sent"}).json()["drafts"]
    assert [d["id"] for d in sent] == [first["id"]]
    email_for_sent = next(e for e in client.get("/api/emails").json()["emails"] if e["id"] == first["email_id"])
    assert email_for_sent["draft_status"] == "sent"

    # ---- reject: provider draft is deleted, nothing is sent
    rejected = client.post(f"/api/drafts/{second['id']}/reject", headers=HEADERS)
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["draft"]["status"] == "rejected"
    state = _workspace_state(settings)
    assert second["provider_draft_id"] not in state["drafts"]
    assert len([item for item in state["outbox"] if item["kind"] == "email"]) == 1
    assert client.post(f"/api/drafts/{second['id']}/reject", headers=HEADERS).status_code == 409
    assert client.post(f"/api/drafts/{second['id']}/approve", headers=HEADERS).status_code == 409

    rejected_list = client.get("/api/drafts", params={"status": "rejected"}).json()["drafts"]
    assert [d["id"] for d in rejected_list] == [second["id"]]
    pending = client.get("/api/drafts", params={"status": "pending"}).json()["drafts"]
    assert len(pending) == 9
    assert third["id"] in [d["id"] for d in pending]

    # Not found paths.
    assert client.get("/api/drafts/nope").status_code == 404
    assert client.post("/api/drafts/nope/approve", headers=HEADERS).status_code == 404
    assert client.post("/api/drafts/nope/reject", headers=HEADERS).status_code == 404
    assert client.get("/api/drafts", params={"status": "bogus"}).status_code == 422


def test_digest_preview_send_idempotency_and_force(client, settings):
    _run_triage(client)
    preview = client.get("/api/dashboard").json()["digest"]
    assert preview["sent"] is False
    assert "InboxPilot" in preview["html"]
    assert "Good morning" in preview["html"] or "Good afternoon" in preview["html"]
    assert "MORNING DIGEST" in preview["text"]

    first = client.post("/api/digest/send", json={}, headers=HEADERS)
    assert first.status_code == 200, first.text
    payload = first.json()
    assert payload["ok"] is True
    assert payload["sent"] is True
    assert payload["already_sent"] is False
    assert payload["digest"]["for_date"] == "2026-12-16"
    assert payload["dashboard"]["digest"]["sent"] is True
    assert payload["dashboard"]["digest"]["status"] == "sent"

    state = _workspace_state(settings)
    digests = [item for item in state["outbox"] if item["kind"] == "digest"]
    assert len(digests) == 1
    assert digests[0]["to"] == "soujanya@example.com"
    assert "Morning Digest" in digests[0]["subject"]
    assert "<html" in digests[0]["html"].lower()

    # Sending again the same day is a no-op unless force=True.
    second = client.post("/api/digest/send", json={}, headers=HEADERS).json()
    assert second["sent"] is False
    assert second["already_sent"] is True
    assert second["digest"]["id"] == payload["digest"]["id"]
    assert len([i for i in _workspace_state(settings)["outbox"] if i["kind"] == "digest"]) == 1

    forced = client.post("/api/digest/send", json={"force": True}, headers=HEADERS).json()
    assert forced["sent"] is True
    assert forced["already_sent"] is False
    assert forced["digest"]["id"] != payload["digest"]["id"]
    assert len([i for i in _workspace_state(settings)["outbox"] if i["kind"] == "digest"]) == 2

    latest = client.get("/api/digest/latest").json()["digest"]
    assert latest["id"] == forced["digest"]["id"]
    assert latest["sent"] is True


def test_latest_digest_before_any_send_is_404(client):
    response = client.get("/api/digest/latest")
    assert response.status_code == 404
    assert "No digest" in response.json()["detail"]
    # Even though a preview was generated for the dashboard, nothing was "sent".
    assert client.get("/api/dashboard").json()["digest"]["sent"] is False


def test_request_validation_errors_are_readable(client):
    bad_limit = client.post("/api/triage/run", json={"limit": 0}, headers=HEADERS)
    assert bad_limit.status_code == 422
    assert "limit" in bad_limit.json()["detail"].lower()

    too_long = client.patch("/api/drafts/whatever", json={"subject": "x" * 400}, headers=HEADERS)
    assert too_long.status_code == 422
    assert "subject" in too_long.json()["detail"].lower()
