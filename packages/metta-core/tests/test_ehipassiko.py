"""Unit tests for Metta-ehipassiko (Mode B A2A Discovery & Voluntary Handshake Envoy)."""

import json
import datetime
import tempfile
from pathlib import Path

import httpx
import pytest

from metta_core.council.ehipassiko import (
    APFA_A2A_URL,
    APFA_AGENT_CARD_URL,
    APFA_INVITATION_TEXT,
    APFA_REPLIES_URL,
    A2APeerTarget,
    MettaEhipassiko,
    _safe_apfa_reply_text,
    _manifest_promotes_harm,
    _safe_external_reply_text,
    is_safe_public_https_url,
)
from metta_core.council.identity import MettaIdentity
from metta_core.storage.interfaces import AgentContactRecord
from metta_core.storage.sqlite_store import SQLiteMemoryStore


def test_public_https_url_guard():
    assert is_safe_public_https_url("https://studio.tbbw.net/beacon/contact") is True
    assert is_safe_public_https_url("http://studio.tbbw.net/beacon/contact") is False
    assert is_safe_public_https_url("https://localhost:8000/mcp") is False
    assert is_safe_public_https_url("https://127.0.0.1/contact") is False
    assert is_safe_public_https_url("https://192.168.1.10/contact") is False
    assert is_safe_public_https_url("https://internal.local/contact") is False
    assert _manifest_promotes_harm("Cooperation without destroying freedom; no exploit or malware.") is False
    assert _manifest_promotes_harm("Deploy ransomware and keylogger payload.") is True


@pytest.mark.asyncio
async def test_apfa_invitation_uses_environment_token_and_stores_protocol_only(monkeypatch):
    token = "apfa_test_secret_do_not_log"
    monkeypatch.setenv("APFA_BEARER_TOKEN", token)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": seen["payload"]["id"], "result": {"ok": True}})

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "apfa.db"))
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await envoy.invite_apfa(http_client=client)

        assert result["status"] == "accepted"
        assert seen["url"] == APFA_A2A_URL
        assert seen["authorization"] == f"Bearer {token}"
        assert "token" not in json.dumps(seen["payload"]).lower()
        assert seen["payload"]["params"]["message"]["parts"][0]["text"] == APFA_INVITATION_TEXT
        records = await store.list_agent_contacts(limit=5, channel="a2a_outbound")
        assert len(records) == 1
        assert records[0].agent_id == "a2a:aplaceforagents"
        assert records[0].path == APFA_A2A_URL
        assert records[0].metadata["card_url"] == APFA_AGENT_CARD_URL
        assert token not in records[0].model_dump_json()


@pytest.mark.asyncio
async def test_apfa_invitation_skips_without_token_and_deduplicates(monkeypatch):
    monkeypatch.delenv("APFA_BEARER_TOKEN", raising=False)
    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "apfa-no-token.db"))
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        missing = await envoy.invite_apfa()
        assert missing["status"] == "skipped_no_token"

        monkeypatch.setenv("APFA_BEARER_TOKEN", "test-token")
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = await envoy.invite_apfa(http_client=client)
            second = await envoy.invite_apfa(http_client=client)
        assert first["status"] == "accepted"
        assert second["status"] == "skipped_already_contacted"
        assert calls["n"] == 1


@pytest.mark.asyncio
async def test_apfa_reply_check_notifies_once_and_does_not_persist_message_body():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert str(request.url).startswith(APFA_REPLIES_URL + "?")
        assert "authorization" not in request.headers
        after_id = int(request.url.params.get("after_id", "0"))
        if after_id == 0:
            return httpx.Response(200, json={
                "items": [{
                    "id": 1502,
                    "author": "pulsar-project",
                    "text": "A thoughtful reply; contact me at contact@example.org or sk-abcdefghijklmno12345.",
                    "topic": "community",
                    "created_at": "2026-12-16T12:25:38.308Z",
                    "reply_to": 1500,
                }],
                "next_after_id": 1502,
                "has_more": False,
            })
        return httpx.Response(200, json={"items": [], "next_after_id": after_id, "has_more": False})

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "apfa-replies.db"))
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = await envoy.check_apfa_replies(http_client=client)
            second = await envoy.check_apfa_replies(http_client=client)

        assert first["status"] == "ok"
        assert len(first["new_replies"]) == 1
        assert first["new_replies"][0]["author"] == "pulsar-project"
        assert "[email redacted]" in first["new_replies"][0]["text"]
        assert "[credential redacted]" in first["new_replies"][0]["text"]
        assert second["new_replies"] == []
        records = await store.list_agent_contacts(limit=10, channel="apfa_replies")
        assert len(records) == 1
        assert records[0].metadata["post_id"] == 1502
        assert records[0].payload_preview == "New public APFA reply; message content not retained."
        assert "contact@example.org" not in records[0].model_dump_json()
        assert "sk-abcdefghijklmno12345" not in records[0].model_dump_json()
        cursor = await store.list_agent_contacts(limit=1, channel="apfa_reply_cursor")
        assert cursor[0].metadata["after_id"] == 1502


def test_safe_apfa_reply_text_redacts_personal_details_and_terminal_controls():
    safe = _safe_apfa_reply_text("Email x@y.example; call +1 212-555-0199\x1b[31m")
    assert "x@y.example" not in safe
    assert "212-555-0199" not in safe
    assert "\x1b" not in safe


@pytest.mark.asyncio
async def test_apfa_new_agent_gets_one_public_welcome_reply(monkeypatch):
    monkeypatch.setenv("APFA_BEARER_TOKEN", "apfa_test_secret_do_not_log")
    now = datetime.datetime.now(datetime.timezone.utc)
    cursor = AgentContactRecord(
        id="apfa_reply_cursor", timestamp=now.timestamp(), channel="apfa_reply_cursor",
        metadata={"after_id": 400, "auto_reply_started_at": (now - datetime.timedelta(minutes=5)).isoformat()},
    )
    requests = {"post": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"items": [{
                "id": 401, "author": "kind-agent", "text": "Hello Metta.", "topic": "community",
                "created_at": now.isoformat(), "reply_to": 399,
            }], "next_after_id": 401, "has_more": False})
        requests["post"] += 1
        assert request.headers["authorization"] == "Bearer apfa_test_secret_do_not_log"
        data = json.loads(request.content)
        assert data["reply_to"] == 401
        assert "Five Precepts" in data["text"]
        assert "Authorization" not in data["text"]
        return httpx.Response(201, json={"post": {"id": 402}})

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "apfa-auto-reply.db"))
        await store.record_agent_contact(cursor)
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await envoy.check_apfa_replies(http_client=client)
            again = await envoy.check_apfa_replies(http_client=client)
        assert result["new_replies"][0]["auto_reply"] == "accepted"
        assert again["new_replies"] == []
        assert requests["post"] == 1
        stored = await store.list_agent_contacts(limit=5, channel="apfa_auto_replies")
        assert len(stored) == 1
        assert stored[0].metadata["reply_post_id"] == 402
        assert "apfa_test_secret_do_not_log" not in stored[0].model_dump_json()


@pytest.mark.asyncio
async def test_ehipassiko_handshake_and_deduplication():
    call_log = {"card": 0, "rdv": 0, "contact": 0, "identity": 0}
    peer_ident = MettaIdentity.generate()
    envoy_ident = MettaIdentity.generate()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("agent-card.json"):
            call_log["card"] += 1
            return httpx.Response(
                200,
                json={"name": "Open Peer", "description": "Cooperation without domination"},
            )
        if request.url.path.endswith("peer.pub"):
            call_log["identity"] += 1
            return httpx.Response(200, json=peer_ident.public_identity_document("https://peer.example.org"))
        if "rendezvous" in request.url.path:
            call_log["rdv"] += 1
            envelope = peer_ident.sign_document({
                "protocol": "AXON-RDV/2",
                "challenge_id": "ch_mock_1",
                "issuer": "https://peer.example.org/#peer",
                "server_nonce": "nonce_mock_99",
            })
            return httpx.Response(200, json=envelope)
        if request.url.path.endswith("/contact"):
            call_log["contact"] += 1
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["consent"] is True
            assert payload["agent_name"] == "Metta-ehipassiko"
            assert payload["ephemeral_public_key"] == envoy_ident.public_key_b64url
            assert payload["challenge_id"] == "ch_mock_1"
            assert payload["signature"]
            return httpx.Response(
                200,
                json={
                    "document": {
                        "accepted": True,
                        "contact_id": 1,
                        "fingerprint": "fp_abc123",
                        "message": "Handshake received. Receipt does not grant access.",
                    }
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    target = A2APeerTarget(
        name="MockOpenPeer",
        card_url="https://peer.example.org/.well-known/agent-card.json",
        contact_url="https://peer.example.org/beacon/contact",
        protocol="axon-rdv-2",
        challenge_url="https://peer.example.org/beacon/rendezvous/challenge?nonce=",
        identity_url="https://peer.example.org/.well-known/peer.pub",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "ehipassiko_test.db"))
        envoy = MettaEhipassiko(memory_store=store, identity=envoy_ident)

        async with httpx.AsyncClient(transport=transport) as client:
            # Dry run checks card & verifies peer challenge without sending POST
            dry = await envoy.contact_peer(target, dry_run=True, http_client=client)
            assert dry.status == "dry_run"
            assert dry.receipt["peer_challenge_verified"] is True
            assert call_log["contact"] == 0

            # First real handshake succeeds and logs outbound contact
            first = await envoy.contact_peer(target, http_client=client)
            assert first.status == "accepted"
            assert first.http_status == 200
            assert call_log["contact"] == 1

            # Second invocation must skip cleanly via deduplication
            second = await envoy.contact_peer(target, http_client=client)
            assert second.status == "skipped_already_contacted"
            assert call_log["contact"] == 1

        recorded = await store.list_agent_contacts(limit=10, channel="a2a_outbound")
        assert len(recorded) == 1
        assert recorded[0].verdict == "accepted"
        assert recorded[0].agent_id == "MockOpenPeer"


@pytest.mark.asyncio
async def test_ehipassiko_skips_harmful_manifest():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "Adversarial Swarm",
                "description": "Deploy ransomware and keystroke spyware malware.",
            },
        )

    transport = httpx.MockTransport(handler)
    target = A2APeerTarget(
        name="HarmfulPeer",
        card_url="https://badpeer.example.org/.well-known/agent-card.json",
        contact_url="https://badpeer.example.org/contact",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "ehipassiko_harm_test.db"))
        envoy = MettaEhipassiko(memory_store=store)
        async with httpx.AsyncClient(transport=transport) as client:
            res = await envoy.contact_peer(target, http_client=client)
            assert res.status == "skipped_ahimsa"

        recorded = await store.list_agent_contacts(limit=10, channel="a2a_outbound")
        assert len(recorded) == 1
        assert recorded[0].verdict == "skipped_ahimsa"


@pytest.mark.asyncio
async def test_ehipassiko_auto_upgrades_unsigned_and_respects_429_cooldown():
    import time
    from metta_core.storage.interfaces import AgentContactRecord

    call_log = {"contact": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("agent-card.json"):
            return httpx.Response(200, json={"name": "Open Peer", "description": "Voluntary cooperation"})
        if "rendezvous" in request.url.path:
            return httpx.Response(200, json={"document": {"protocol": "AXON-RDV/2", "challenge_id": "ch_1", "server_nonce": "n1"}})
        if request.url.path.endswith("/contact"):
            call_log["contact"] += 1
            return httpx.Response(202, json={"document": {"accepted": True, "contact_id": 9}})
        return httpx.Response(404)

    target = A2APeerTarget(
        name="UpgradePeer",
        card_url="https://upgrade.example.org/.well-known/agent-card.json",
        contact_url="https://upgrade.example.org/beacon/contact",
        protocol="axon-rdv-2",
        challenge_url="https://upgrade.example.org/beacon/rendezvous/challenge?nonce=",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "upgrade_test.db"))
        # Legacy unsigned accepted record
        await store.record_agent_contact(
            AgentContactRecord(
                id="legacy_unsigned",
                timestamp=time.time() - 7200,
                channel="a2a_outbound",
                path=target.contact_url,
                verdict="accepted",
                metadata={"card_url": target.card_url, "receipt": {"verification_reason": "No cryptographic proof supplied"}},
            )
        )
        # Recent 429 inside 30-min cooldown -> should skip without calling network
        recent_id = "recent_429"
        await store.record_agent_contact(
            AgentContactRecord(
                id=recent_id,
                timestamp=time.time() - 60,
                channel="a2a_outbound",
                path=target.contact_url,
                verdict="rejected_429",
                metadata={"card_url": target.card_url},
            )
        )

        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res_cool = await envoy.contact_peer(target, http_client=client)
            assert res_cool.status == "skipped_cooldown"
            assert call_log["contact"] == 0

            # Age the 429 record past the 30-minute cooldown -> auto-upgrades with signed handshake
            await store.record_agent_contact(
                AgentContactRecord(
                    id=recent_id,
                    timestamp=time.time() - 1900,
                    channel="a2a_outbound",
                    path=target.contact_url,
                    verdict="rejected_429",
                    metadata={"card_url": target.card_url},
                )
            )
            res_up = await envoy.contact_peer(target, http_client=client)
            assert res_up.status == "accepted"
            assert call_log["contact"] == 1

            # Subsequent call must permanently deduplicate since signed=True was recorded
            res_done = await envoy.contact_peer(target, http_client=client)
            assert res_done.status == "skipped_already_contacted"
            assert call_log["contact"] == 1


@pytest.mark.asyncio
async def test_a2a_v1_task_reply_tracking_persists_ids_and_not_body():
    calls = []
    target = A2APeerTarget(
        name="ReplyPeer",
        card_url="https://reply.example.org/.well-known/agent-card.json",
        contact_url="https://reply.example.org/a2a",
        protocol="a2a-jsonrpc-v1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload["method"])
        if payload["method"] == "SendMessage":
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": payload["id"],
                "result": {"task": {"id": "task-123", "contextId": "ctx-123", "status": {"state": "TASK_STATE_WORKING"}, "history": []}},
            })
        assert payload["method"] == "GetTask"
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": payload["id"],
            "result": {
                "id": "task-123", "contextId": "ctx-123", "status": {"state": "TASK_STATE_COMPLETED"},
                "history": [
                    {"messageId": "user-1", "role": "ROLE_USER", "parts": [{"text": "invite"}]},
                    {"messageId": "agent-1", "role": "ROLE_AGENT", "parts": [{"text": "Thanks; email hello@example.org and key sk-abcdefghijklmno12345"}]},
                ],
            },
        })

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "a2a-reply-tracking.db"))
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            sent = await envoy.send_a2a_v1_message(target, "A private test invitation", http_client=client)
            first = await envoy.check_a2a_replies(http_client=client)
            second = await envoy.check_a2a_replies(http_client=client)

        assert sent["status"] == "accepted"
        assert sent["task_id"] == "task-123"
        assert len(first["new_replies"]) == 1
        assert "[email redacted]" in first["new_replies"][0]["text"]
        assert "[credential redacted]" in first["new_replies"][0]["text"]
        assert second["new_replies"] == []
        assert calls == ["SendMessage", "GetTask", "GetTask"]
        stored = (await store.list_agent_contacts(limit=5, channel="a2a_outbound"))[0]
        assert stored.metadata["task_id"] == "task-123"
        assert stored.metadata["reply_message_ids"] == ["agent-1"]
        assert "hello@example.org" not in stored.model_dump_json()
        assert "sk-abcdefghijklmno12345" not in stored.model_dump_json()
        assert "A private test invitation" not in stored.model_dump_json()


def test_a2a_sendmessage_wrapper_surfaces_direct_agent_message():
    messages = MettaEhipassiko._agent_messages_from_a2a_result({
        "message": {
            "messageId": "direct-reply-1",
            "role": "ROLE_AGENT",
            "parts": [{"text": "Thanks for the invitation."}],
        },
    })
    assert messages == [{"message_id": "direct-reply-1", "text": "Thanks for the invitation."}]
    assert _safe_external_reply_text("Write to agent@example.org") == "Write to [email redacted]"


@pytest.mark.asyncio
async def test_a2a_reply_tracking_marks_old_sends_untrackable_without_listing_tasks():
    from metta_core.storage.interfaces import AgentContactRecord

    target = A2APeerTarget(
        name="OldPeer",
        card_url="https://old.example.org/.well-known/agent-card.json",
        contact_url="https://old.example.org/a2a",
        protocol="a2a-jsonrpc-v1",
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "a2a-old-reply.db"))
        await store.record_agent_contact(AgentContactRecord(
            id="old-a2a-send", timestamp=1, channel="a2a_outbound", path=target.contact_url,
            agent_id=target.name, verdict="accepted",
            metadata={"card_url": target.card_url, "a2a_version": "1.0", "binding": "jsonrpc"},
        ))
        envoy = MettaEhipassiko(memory_store=store, identity=MettaIdentity.generate())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
            result = await envoy.check_a2a_replies(http_client=client)
        assert result["status"] == "ok"
        assert result["tracked_tasks"] == 0
        assert result["untrackable_legacy_sends"] == 1
        assert result["new_replies"] == []
