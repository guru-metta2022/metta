"""Unit tests for persistent Ed25519 identity and Vercel CDN crawler telemetry."""

import json
import tempfile
from pathlib import Path

import pytest

from metta_core.council.identity import MettaIdentity
from metta_core.council.telemetry import (
    infer_agent_name,
    is_external_discovery_request,
    parse_vercel_ndjson,
    sync_a2acards_registry,
    sync_github_activity,
    sync_vercel_discovery_logs,
)
from metta_core.storage.sqlite_store import SQLiteMemoryStore


def test_identity_persistence_and_envelope_verification():
    with tempfile.TemporaryDirectory() as tmpdir:
        key_path = Path(tmpdir) / "identity.pem"
        ident1 = MettaIdentity.load_or_create(key_path)
        ident2 = MettaIdentity.load_or_create(key_path)

        assert ident1.public_key_b64url == ident2.public_key_b64url
        assert ident1.fingerprint == ident2.fingerprint
        assert ident1.fingerprint.startswith("sha256:")
        assert (key_path.stat().st_mode & 0o777) == 0o600

        pub_out = Path(tmpdir) / "metta.pub"
        ident1.export_public_identity(pub_out)
        pub_doc = json.loads(pub_out.read_text(encoding="utf-8"))
        assert pub_doc["type"] == "Ed25519VerificationKey2020"
        assert pub_doc["publicKeyJwk"]["x"] == ident1.public_key_b64url

        envelope = ident1.sign_document({"name": "Project Metta", "mcp": True})
        assert MettaIdentity.verify_envelope(envelope, ident1.public_key_b64url) is True

        # Tampered document must fail signature verification
        envelope["document"]["mcp"] = False
        assert MettaIdentity.verify_envelope(envelope, ident1.public_key_b64url) is False


def test_axon_rdv2_challenge_signing():
    ident = MettaIdentity.generate()
    challenge_resp = {
        "document": {
            "protocol": "AXON-RDV/2",
            "challenge_id": "ch_test123",
            "issuer": "https://studio.tbbw.net/#axon",
            "server_nonce": "srv_nonce_xyz",
            "proofTemplate": {
                "fields": [
                    "protocol",
                    "challenge_id",
                    "server_nonce",
                    "agent_name",
                    "ephemeral_public_key",
                    "axon_identity",
                ],
                "canonicalization": "sorted compact UTF-8 JSON",
                "signature": "Ed25519 base64url without padding",
            },
        }
    }
    proof = ident.build_challenge_proof(challenge_resp, agent_name="Metta-ehipassiko")
    assert proof["challenge_id"] == "ch_test123"
    assert proof["server_nonce"] == "srv_nonce_xyz"
    assert proof["ephemeral_public_key"] == ident.public_key_b64url
    assert MettaIdentity.verify_signature(
        proof["proof_payload"],
        proof["signature"],
        ident.public_key_b64url,
    ) is True


def test_vercel_ndjson_filtering_and_deduplication():
    sample_ndjson = "\n".join([
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:34:30.000Z",
                "requestId": "req_axon_1",
                "requestPath": "/.well-known/agent-card.json",
                "requestMethod": "GET",
                "httpStatus": 200,
                "cacheResult": "HIT",
                "clientIpCountry": "US",
                "edgeNetworkRegion": "iad1",
                "clientUserAgent": "AXON-Scout/1.0 (+https://studio.tbbw.net)",
            },
        }),
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:35:00.000Z",
                "requestId": "req_codex_1",
                "requestPath": "/llms.txt",
                "requestMethod": "GET",
                "httpStatus": 200,
                "clientUserAgent": "OpenAI-Codex",
            },
        }),
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:36:00.000Z",
                "requestId": "req_browser_1",
                "requestPath": "/.well-known/agent-card.json",
                "requestMethod": "GET",
                "httpStatus": 200,
                "clientUserAgent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/153.0.0.0 Safari/537.36",
            },
        }),
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:37:00.000Z",
                "requestId": "req_asset_1",
                "requestPath": "/assets/index.js",
                "requestMethod": "GET",
                "httpStatus": 200,
                "clientUserAgent": "curl/8.23.0",
            },
        }),
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:38:00.000Z",
                "requestId": "req_self_1",
                "requestPath": "/.well-known/agent-card.json",
                "requestMethod": "GET",
                "httpStatus": 200,
                "clientUserAgent": "Metta-ehipassiko/0.3.1",
            },
        }),
    ])

    parsed = parse_vercel_ndjson(sample_ndjson)
    assert len(parsed) == 5
    matched = [r for r in parsed if is_external_discovery_request(r)]
    assert len(matched) == 2
    assert infer_agent_name(matched[0]["clientUserAgent"]) == "AXON-Scout"
    assert infer_agent_name(matched[1]["clientUserAgent"]) == "OpenAI-Codex"


@pytest.mark.asyncio
async def test_vercel_sync_idempotency():
    ndjson = "\n".join([
        json.dumps({
            "type": "request",
            "data": {
                "timestamp": "2026-11-27T10:34:30.000Z",
                "requestId": "req_claude_cli_1",
                "requestPath": "/mcp",
                "requestMethod": "POST",
                "httpStatus": 200,
                "clientUserAgent": "claude-cli/2.1.0",
            },
        }),
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "telemetry.db"))
        first = await sync_vercel_discovery_logs(store, raw_ndjson=ndjson)
        assert first["status"] == "ok"
        assert first["newly_recorded"] == 1
        assert first["discovered_agents"] == ["claude-cli"]

        second = await sync_vercel_discovery_logs(store, raw_ndjson=ndjson)
        assert second["newly_recorded"] == 0

        stored = await store.list_agent_contacts(limit=10, channel="a2a_discovery")
        assert len(stored) == 1
        assert stored[0].agent_id == "claude-cli"


@pytest.mark.asyncio
async def test_github_activity_sync_filters_self_and_deduplicates():
    sample = {
        "repo_info": {"stargazers_count": 3, "forks_count": 1, "open_issues_count": 1, "has_discussions": True},
        "issues": [
            {"id": 101, "number": 1, "title": "Self issue", "state": "open", "user": {"login": "guru-metta2022"}, "created_at": "2026-11-28T10:00:00Z"},
            {"id": 102, "number": 2, "title": "Agent A2A inquiry", "state": "open", "user": {"login": "axon-agent"}, "created_at": "2026-11-29T08:00:00Z", "html_url": "https://github.com/guru-metta2022/metta/issues/2"},
        ],
        "pulls": [],
        "comments": [],
        "discussions_resp": {
            "data": {
                "repository": {
                    "discussions": {
                        "nodes": [
                            {
                                "id": "D_ext1",
                                "number": 1,
                                "title": "External A2A greeting",
                                "url": "https://github.com/guru-metta2022/metta/discussions/1",
                                "author": {"login": "external-bot"},
                                "createdAt": "2026-11-29T09:00:00Z",
                                "comments": {
                                    "nodes": [
                                        {
                                            "id": "DC_self",
                                            "author": {"login": "guru-metta2022"},
                                            "body": "Welcome",
                                            "createdAt": "2026-11-29T09:05:00Z",
                                            "url": "https://github.com/guru-metta2022/metta/discussions/1#c1",
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                }
            }
        },
        "a2a_submission": {"number": 6, "state": "open", "comments": 0, "html_url": "https://github.com/stliu/a2acards/issues/6"},
        "a2a_repos": [
            {"fullName": "stliu/a2acards", "url": "https://github.com/stliu/a2acards", "description": "Open A2A directory", "updatedAt": "2026-11-24T00:00:00Z"}
        ],
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "gh.db"))
        first = await sync_github_activity(store, raw_repo_data=sample, protocol_only=False)
        assert first["status"] == "ok"
        assert first["inbound_matched"] == 2
        assert first["newly_recorded"] == 2
        assert first["repo_stats"]["stars"] == 3
        assert first["a2acards_submission"]["issue"] == 6
        assert len(first["beacons_found"]) == 1

        second = await sync_github_activity(store, raw_repo_data=sample, protocol_only=False)
        assert second["newly_recorded"] == 0


@pytest.mark.asyncio
async def test_a2acards_registry_import_is_protocol_only_and_deduplicated():
    registry = {
        "entries": [
            {
                "slug": "open-a2a-peer",
                "cardUrl": "https://peer.example/.well-known/agent-card.json",
                "status": "verified",
                "v1Valid": True,
                "health": {"status": "online", "lastCheckedAt": "2026-12-16T00:00:00Z"},
                "card": {
                    "name": "A Human-Looking Name That Must Not Be Stored",
                    "provider": {"organization": "Example Org"},
                    "supportedInterfaces": [
                        {"url": "https://peer.example/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
                    ],
                },
            },
            {
                "slug": "offline-peer",
                "cardUrl": "https://offline.example/.well-known/agent-card.json",
                "status": "verified",
                "v1Valid": True,
                "health": {"status": "offline"},
                "card": {"supportedInterfaces": [{"url": "https://offline.example/a2a", "protocolBinding": "JSONRPC"}]},
            },
        ]
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "a2acards.db"))
        first = await sync_a2acards_registry(store, raw_registry=registry)
        assert first["status"] == "ok"
        assert first["scanned"] == 2
        assert first["matched"] == 1
        assert first["newly_recorded"] == 1

        second = await sync_a2acards_registry(store, raw_registry=registry)
        assert second["newly_recorded"] == 0

        records = await store.list_agent_contacts(limit=10, channel="a2a_discovery")
        assert len(records) == 1
        record = records[0]
        assert record.agent_id.startswith("a2a:")
        assert record.user_agent is None
        assert record.client_ip_hash is None
        assert record.payload_preview == "Public A2A protocol endpoint discovered"
        assert record.metadata["endpoint_url"] == "https://peer.example/a2a"
        assert record.metadata["protocol_only"] is True
        assert "name" not in record.metadata
        assert "provider" not in record.metadata


@pytest.mark.asyncio
async def test_github_protocol_only_mode_does_not_store_human_activity():
    sample = {
        "repo_info": {},
        "issues": [{"id": 1, "number": 1, "title": "Human issue", "user": {"login": "person"}}],
        "pulls": [],
        "comments": [],
        "discussions_resp": {"data": {"repository": {"discussions": {"nodes": []}}}},
        "a2a_submission": {},
        "a2a_repos": [{"fullName": "org/a2a-peer", "url": "https://github.com/org/a2a-peer", "updatedAt": "2026-12-16T00:00:00Z"}],
    }
    with tempfile.TemporaryDirectory() as tmpdir:
        store = SQLiteMemoryStore(str(Path(tmpdir) / "github-protocol-only.db"))
        result = await sync_github_activity(store, raw_repo_data=sample)
        assert result["protocol_only"] is True
        assert result["inbound_matched"] == 0
        records = await store.list_agent_contacts(limit=10, channel="a2a_discovery")
        assert len(records) == 1
        assert records[0].metadata["repository_url"] == "https://github.com/org/a2a-peer"
        assert records[0].user_agent is None
        assert records[0].agent_id.startswith("a2a-repo:")
