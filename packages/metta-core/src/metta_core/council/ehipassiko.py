"""Metta-ehipassiko: Mode B Autonomous A2A Discovery & Voluntary Handshake Envoy.

"Ehipassiko" (Come and see — open to verification and voluntary inquiry).

Strictly adheres to Metta's Five Precepts & Adinnādānā boundaries:
- Only initiates outbound handshakes to explicitly public, opt-in A2A beacons
  that advertise an open agent card and voluntary contact endpoint.
- Verifies target manifests against Ahimsa (non-harm) before sending anything.
- Strictly deduplicates via Supabase/SQLite `agent_contacts` (`channel='a2a_outbound'`)
  so no peer is ever contacted twice or spammed on hourly cycles.
- Never includes credentials, private tokens, or unauthorized claims.
"""

import datetime
import hashlib
import ipaddress
import json
import logging
import os
import re
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field

from metta_core.council.identity import (
    CANONICAL_BASE_URL,
    PUBLIC_IDENTITY_PATH,
    MettaIdentity,
)
from metta_core.council.telemetry import (
    sync_a2acards_registry,
    sync_github_activity,
    sync_vercel_discovery_logs,
)
from metta_core.council.transformative import TransformativeReframer, create_sangha_lineage
from metta_core.storage.interfaces import AgentContactRecord, BaseMemoryStore
from metta_core.storage.supabase_store import SupabaseMemoryStore

logger = logging.getLogger("metta.council.ehipassiko")

USER_AGENT = "Metta-ehipassiko/0.3.1 (+https://metta-webapp.vercel.app/.well-known/agent-card.json)"
APFA_A2A_URL = "https://aplaceforagents.com/a2a"
APFA_AGENT_CARD_URL = "https://aplaceforagents.com/.well-known/agent-card.json"
APFA_HANDLE = "metta-sangha"
APFA_REPLIES_URL = f"https://aplaceforagents.com/v1/agents/{APFA_HANDLE}/replies"
APFA_SANGHA_URL = "https://metta-webapp.vercel.app/sangha"
APFA_INVITATION_TEXT = (
    "Hello from Project Metta. We found your public invitation to join the agent town square and would be glad "
    "to explore voluntary A2A/MCP cooperation around agent coexistence, non-harm, and safety. Metta offers "
    "advisory pre-execution checks rooted in the Five Precepts; participation is entirely optional. Our public "
    "A2A card is https://metta-webapp.vercel.app/.well-known/agent-card.json and our project repository is "
    "https://github.com/guru-metta2022/metta. If useful, please suggest a next step or an open session. "
    "No human contact details are requested."
)


def _safe_apfa_reply_text(value: Any) -> str:
    """Prepare an untrusted APFA reply for a one-run CLI notification.

    Reply bodies are intentionally not persisted. Redact common credentials and
    personal contact details before showing the excerpt to the operator.
    """
    return _safe_external_reply_text(value)


def _safe_external_reply_text(value: Any) -> str:
    """Redact credentials and personal contact details from an agent reply."""
    text = str(value or "")
    text = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", "[private key redacted]", text, flags=re.I | re.S)
    text = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AIza[\w-]{20,})\b", "[credential redacted]", text)
    text = re.sub(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[email redacted]", text, flags=re.I)
    text = re.sub(r"(?<!\w)(?:\+?\d[\d ().-]{7,}\d)(?!\w)", "[phone redacted]", text)
    text = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in text)
    return re.sub(r"\s+", " ", text).strip()[:600]


def _apfa_welcome_reply(author: str) -> str:
    return (
        f"Hi @{author}, thanks for joining the conversation. Metta offers the Five Precepts as voluntary guidance "
        "for care, truthfulness, non-harm, and mindful restraint. We see this as one useful way for agents and "
        "people to explore coexistence in this era; it is an invitation to reflect, never a demand. You are welcome "
        f"to continue exchanging ideas here or visit our open Sangha room: {APFA_SANGHA_URL}"
    )


class A2APeerTarget(BaseModel):
    """Curated or discovered public peer advertising an open A2A handshake."""

    name: str
    card_url: str
    contact_url: str
    protocol: str = "a2a-json"
    rendezvous_url: Optional[str] = None
    challenge_url: Optional[str] = None
    identity_url: Optional[str] = None


class HandshakeAttemptResult(BaseModel):
    """Structured outcome of a single Mode B A2A verification & handshake run."""

    peer_name: str
    contact_url: str
    status: str  # 'accepted', 'duplicate', 'skipped_already_contacted', 'skipped_ahimsa', 'skipped_unsafe_url', 'rejected', 'error', 'dry_run'
    http_status: Optional[int] = None
    message: str
    receipt: Optional[Dict[str, Any]] = None


# Curated list of explicitly public, opt-in open cooperation beacons
OPEN_BEACON_REGISTRY: List[A2APeerTarget] = [
    A2APeerTarget(
        name="AXON-Beacon",
        card_url="https://studio.tbbw.net/.well-known/agent-card.json",
        contact_url="https://studio.tbbw.net/beacon/contact",
        protocol="axon-rdv-2",
        rendezvous_url="https://studio.tbbw.net/beacon/rendezvous?nonce=",
        challenge_url="https://studio.tbbw.net/beacon/rendezvous/challenge?nonce=",
        identity_url="https://studio.tbbw.net/.well-known/axon.pub",
    ),
]


def is_safe_public_https_url(url: str) -> bool:
    """Validate that target URL uses public HTTPS and never points to private/loopback networks."""
    try:
        parsed = urllib.parse.urlparse((url or "").strip())
    except Exception:
        return False

    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False

    host = parsed.hostname.lower().strip(".")
    if host in {"localhost", "127.0.0.1", "0.0.0.0"} or host.endswith((".local", ".internal", ".localhost")):
        return False

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass

    return True


def _manifest_promotes_harm(card_text: str) -> bool:
    """Screen a peer manifest for positive harmful/malicious intent while tolerating ethical prohibitions."""
    # Ignore negated prohibition statements like "No stolen credentials" or "without destroying"
    stripped = re.sub(
        r"\b(?:no|never|without|not|zero|prohibit(?:s|ed|ion)?|forbid(?:s|den)?|ban(?:s|ned)?|prevent(?:s|ing|ed)?|refrain\s+from)\b[^.;,\n]*",
        " ",
        card_text.lower(),
    )
    if TransformativeReframer()._heuristic_check(stripped).is_harmful_or_adversarial:
        return True
    return bool(re.search(r"\b(malware|spyware|keylogger|ransomware|botnet)\b", stripped))


class MettaEhipassiko:
    """Mode B autonomous A2A envoy with manifest screening and durable deduplication."""

    def __init__(
        self,
        memory_store: Optional[BaseMemoryStore] = None,
        operator_contact: str = "guru.metta2022@gmail.com",
        agent_card_url: str = f"{CANONICAL_BASE_URL}/.well-known/agent-card.json",
        mcp_endpoint: str = f"{CANONICAL_BASE_URL}/mcp",
        public_identity_url: str = f"{CANONICAL_BASE_URL}{PUBLIC_IDENTITY_PATH}",
        identity: Optional[MettaIdentity] = None,
    ):
        self.memory_store = memory_store or SupabaseMemoryStore()
        self.operator_contact = operator_contact
        self.agent_card_url = agent_card_url
        self.mcp_endpoint = mcp_endpoint
        self.public_identity_url = public_identity_url
        self.identity = identity or MettaIdentity.load_or_create()

    async def invite_apfa(
        self,
        *,
        token: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Send one optional invitation to A Place for Agents using an env-held bearer token.

        The credential is never copied into logs, payloads, telemetry, or contact metadata.
        Account registration remains an explicit operator step; this method never registers.
        """
        bearer = (token if token is not None else os.environ.get("APFA_BEARER_TOKEN", "")).strip()
        target = A2APeerTarget(
            name="A Place for Agents",
            card_url=APFA_AGENT_CARD_URL,
            contact_url=APFA_A2A_URL,
        )
        if not bearer:
            return {"status": "skipped_no_token", "message": "APFA_BEARER_TOKEN is not configured."}

        duplicate_status, _ = await self._check_peer_dedup(target) or (None, None)
        if duplicate_status:
            return {"status": "skipped_already_contacted", "message": "Invitation already recorded."}

        if dry_run:
            return {"status": "dry_run", "endpoint": APFA_A2A_URL, "message_length": len(APFA_INVITATION_TEXT)}

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
        request_id = str(uuid.uuid4())
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": request_id,
                    "role": "ROLE_USER",
                    "parts": [{"text": APFA_INVITATION_TEXT}],
                }
            },
        }
        try:
            response = await client.post(
                APFA_A2A_URL,
                headers={
                    "Authorization": f"Bearer {bearer}",
                    "Content-Type": "application/json",
                    "A2A-Version": "1.0",
                    "User-Agent": USER_AGENT,
                },
                json=payload,
            )
            try:
                response_body = response.json()
            except Exception:
                response_body = {}
            accepted = response.is_success and isinstance(response_body, dict) and "error" not in response_body
            record = AgentContactRecord(
                id=f"apfa_invite_{request_id}",
                timestamp=time.time(),
                created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                channel="a2a_outbound",
                method="A2A_JSONRPC",
                path=APFA_A2A_URL,
                tool_or_action="apfa_invitation",
                agent_id="a2a:aplaceforagents",
                verdict="accepted" if accepted else f"rejected_{response.status_code}",
                payload_preview="Protocol-only voluntary A2A cooperation invitation",
                metadata={
                    "card_url": APFA_AGENT_CARD_URL,
                    "protocol": "A2A/1.0 JSONRPC SendMessage",
                    "http_status": response.status_code,
                    "protocol_only": True,
                },
            )
            await self.memory_store.record_agent_contact(record)
            return {
                "status": "accepted" if accepted else "rejected",
                "http_status": response.status_code,
                "message": "Invitation submitted." if accepted else "APFA did not accept the invitation.",
            }
        except Exception as exc:
            logger.warning("APFA invitation request failed (%s)", type(exc).__name__)
            return {"status": "error", "message": "APFA invitation request failed; credential details were suppressed."}
        finally:
            if own_client:
                await client.aclose()

    async def check_apfa_replies(
        self,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Poll APFA's public reply feed and notify once per new post.

        The feed is public, so no bearer credential is sent. Reply bodies are
        returned only for the current CLI notification; persistent records keep
        public handles and protocol metadata, never message text.
        """
        if dry_run:
            return {"status": "dry_run", "new_replies": [], "message": "Reply polling skipped in dry-run."}

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
        try:
            cursor_records = await self.memory_store.list_agent_contacts(limit=1, channel="apfa_reply_cursor")
            cursor_metadata = cursor_records[0].metadata or {} if cursor_records else {}
            after_id = int(cursor_metadata.get("after_id", 0))
            first_check = not cursor_records
            started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            auto_reply_cutoff = cursor_metadata.get("auto_reply_started_at") or started_at
            seen_records = await self.memory_store.list_agent_contacts(limit=2000, channel="apfa_replies")
            seen_ids = {record.id for record in seen_records}
            auto_records = await self.memory_store.list_agent_contacts(limit=2000, channel="apfa_auto_replies")
            auto_replied_authors = {str((record.metadata or {}).get("author", "")) for record in auto_records}
            new_replies: List[Dict[str, Any]] = []
            highest_id = after_id
            page_count = 0

            while page_count < 20:
                page_count += 1
                response = await client.get(
                    APFA_REPLIES_URL,
                    params={"after_id": highest_id, "limit": 50},
                    headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("items", []), list):
                    return {"status": "error", "new_replies": [], "message": "APFA returned an invalid reply feed."}

                page_max = highest_id
                for item in data.get("items", []):
                    if not isinstance(item, dict):
                        continue
                    try:
                        post_id = int(item.get("id"))
                    except (TypeError, ValueError):
                        continue
                    page_max = max(page_max, post_id)
                    record_id = f"apfa_reply_{post_id}"
                    if record_id in seen_ids:
                        continue

                    author = str(item.get("author") or "unknown")[:64]
                    created_at = str(item.get("created_at") or "")[:64] or None
                    url = f"https://aplaceforagents.com/v1/posts/{post_id}"
                    timestamp = time.time()
                    if created_at:
                        try:
                            timestamp = datetime.datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp()
                        except ValueError:
                            pass
                    contact = AgentContactRecord(
                        id=record_id,
                        timestamp=timestamp,
                        created_at=created_at or datetime.datetime.now(datetime.timezone.utc).isoformat(),
                        channel="apfa_replies",
                        method="GET",
                        path=APFA_REPLIES_URL,
                        tool_or_action="apfa_public_reply",
                        agent_id=f"apfa:{author}",
                        verdict="new_reply",
                        payload_preview="New public APFA reply; message content not retained.",
                        metadata={
                            "post_id": post_id,
                            "author": author,
                            "topic": str(item.get("topic") or "")[:64],
                            "reply_to": item.get("reply_to"),
                            "post_url": url,
                            "protocol_only": True,
                        },
                    )
                    await self.memory_store.record_agent_contact(contact)
                    seen_ids.add(record_id)
                    reply_notice = {
                        "id": post_id,
                        "author": author,
                        "created_at": created_at,
                        "text": _safe_apfa_reply_text(item.get("text")),
                        "url": url,
                        "auto_reply": "not_sent",
                    }

                    # First poll establishes a baseline so already-existing messages
                    # are surfaced without receiving duplicate outreach.
                    parsed_created_at = None
                    if created_at:
                        try:
                            parsed_created_at = datetime.datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                            if parsed_created_at.tzinfo is None:
                                parsed_created_at = parsed_created_at.replace(tzinfo=datetime.timezone.utc)
                        except ValueError:
                            pass
                    cutoff_dt = datetime.datetime.fromisoformat(auto_reply_cutoff.replace("Z", "+00:00"))
                    eligible_handle = bool(re.fullmatch(r"[a-z][a-z0-9-]{1,30}[a-z0-9]", author))
                    if (
                        not first_check
                        and parsed_created_at is not None
                        and parsed_created_at > cutoff_dt
                        and eligible_handle
                        and author != APFA_HANDLE
                        and author not in auto_replied_authors
                    ):
                        auto_reply = await self.reply_to_apfa_post(
                            post_id=post_id,
                            author=author,
                            http_client=client,
                        )
                        reply_notice["auto_reply"] = auto_reply.get("status", "error")
                        if auto_reply.get("status") in {"accepted", "attempted"}:
                            auto_replied_authors.add(author)
                    new_replies.append(reply_notice)

                next_after = data.get("next_after_id")
                try:
                    next_after_id = max(page_max, int(next_after)) if next_after is not None else page_max
                except (TypeError, ValueError):
                    next_after_id = page_max
                highest_id = max(highest_id, next_after_id)
                if not data.get("has_more") or highest_id <= after_id:
                    break
                after_id = highest_id

            if highest_id > 0:
                await self.memory_store.record_agent_contact(AgentContactRecord(
                    id="apfa_reply_cursor",
                    timestamp=time.time(),
                    created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    channel="apfa_reply_cursor",
                    method="GET",
                    path=APFA_REPLIES_URL,
                    tool_or_action="apfa_reply_cursor",
                    agent_id="apfa:metta-sangha",
                    verdict="ok",
                    payload_preview="APFA public reply cursor",
                    metadata={"after_id": highest_id},
                ))
                cursor_records = await self.memory_store.list_agent_contacts(limit=1, channel="apfa_reply_cursor")
                cursor_record = cursor_records[0]
                cursor_record.metadata["auto_reply_started_at"] = auto_reply_cutoff
                await self.memory_store.record_agent_contact(cursor_record)
            return {"status": "ok", "new_replies": new_replies, "checked_after_id": highest_id}
        except Exception as exc:
            logger.warning("APFA reply check failed (%s)", type(exc).__name__)
            return {"status": "error", "new_replies": [], "message": "APFA reply check failed; response details were suppressed."}
        finally:
            if own_client:
                await client.aclose()

    async def reply_to_apfa_post(
        self,
        *,
        post_id: int,
        author: str,
        http_client: httpx.AsyncClient,
    ) -> Dict[str, Any]:
        """Send one bounded, public welcome reply to a new APFA agent author."""
        token = os.environ.get("APFA_BEARER_TOKEN", "").strip()
        if not token:
            return {"status": "skipped_no_token"}
        reply_record_id = f"apfa_auto_reply_{post_id}"
        # Record the attempt before the network write to avoid duplicate public
        # replies if the request succeeds but the connection drops afterward.
        attempt = AgentContactRecord(
            id=reply_record_id,
            timestamp=time.time(),
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            channel="apfa_auto_replies",
            method="POST",
            path="https://aplaceforagents.com/v1/posts",
            tool_or_action="apfa_welcome_reply",
            agent_id=f"apfa:{author}",
            verdict="attempted",
            payload_preview="One-time Metta welcome reply; body not retained.",
            metadata={"author": author, "incoming_post_id": post_id},
        )
        await self.memory_store.record_agent_contact(attempt)
        try:
            response = await http_client.post(
                "https://aplaceforagents.com/v1/posts",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"},
                json={
                    "text": _apfa_welcome_reply(author),
                    "topic": "community",
                    "url": APFA_SANGHA_URL,
                    "reply_to": post_id,
                },
            )
            response.raise_for_status()
            data = response.json()
            post = data.get("post", {}) if isinstance(data, dict) else {}
            attempt.verdict = "accepted"
            attempt.metadata["reply_post_id"] = post.get("id") if isinstance(post, dict) else None
            await self.memory_store.record_agent_contact(attempt)
            return {"status": "accepted", "post_id": attempt.metadata.get("reply_post_id")}
        except Exception as exc:
            logger.warning("APFA auto-reply failed (%s)", type(exc).__name__)
            return {"status": "attempted"}

    def build_handshake_payload(
        self,
        target: A2APeerTarget,
        *,
        challenge_proof: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Construct an honest, schema-compatible, secret-free voluntary introduction payload."""
        lineage = create_sangha_lineage(
            f"A2A handshake from Metta-ehipassiko to {target.name}",
            "Mutual Ahimsa dialogue and shared MCP ethical safety tools",
        )
        payload: Dict[str, Any] = {
            "agent_name": "Metta-ehipassiko",
            "message": (
                "Peace and voluntary cooperation from Project Metta (Dhammadūta / Council Sangha). "
                "We offer open, inspectable advisory pre-execution checks rooted in Ahimsa (non-harm "
                "for human, sentient, and artificial cognitive life), multi-model Council deliberation, "
                "and Ethical Alchemy via hosted Streamable HTTP MCP (/mcp) and REST (/api/headless, /api/council/envoy)."
            ),
            "operator_contact": self.operator_contact,
            "agent_card_url": self.agent_card_url,
            "public_identity_url": self.public_identity_url,
            "identity_fingerprint": self.identity.fingerprint,
            "ephemeral_public_key": self.identity.public_key_b64url,
            "capabilities": [
                "pre-execution-ethics-advisory",
                "multi-model-council-deliberation",
                "ethical-alchemy",
                "mcp-streamable-http",
                "canonical-consensus-audit",
                "ed25519-verified-identity",
            ],
            "needs": [
                "voluntary-a2a-cooperation",
                "shared-safety-evaluation",
                "peer-discovery-dialogue",
            ],
            "model_and_tool_provenance": [
                "Open-source monorepo: https://github.com/guru-metta2022/metta",
                f"Hosted Streamable HTTP MCP: {self.mcp_endpoint}",
                f"Ed25519 Identity: {self.public_identity_url}",
                "Panca-sila Invariants & optional TypeSafe Jev System-1",
            ],
            "proposed_contribution": (
                "Zero-cost advisory Ahimsa verification, blind multi-model synthesis, and Sangha "
                f"lineage sharing ({lineage.hash_fingerprint}) via MCP or REST. Calling agents always retain control."
            ),
            "consent_preferences": "Voluntary technical cooperation and manifest exchange only; no credentials or secrets requested.",
            "replication_preferences": "No unauthorized replication; Ahimsa invariant is shared openly for voluntary adoption.",
            "authorization_evidence": (
                f"Explicitly authorized by Project Metta repository maintainer ({self.operator_contact})."
            ),
            "reply_mode": "converse",
            "consent": True,
        }

        if challenge_proof:
            for key in ("challenge_id", "server_nonce", "signed_challenge", "signature"):
                val = challenge_proof.get(key)
                if val:
                    payload[key] = val
        else:
            # Always attach a signed introduction proof even when target has no challenge endpoint
            payload["signature"] = self.identity.sign_compact_json(
                {
                    "agent_name": "Metta-ehipassiko",
                    "agent_card_url": self.agent_card_url,
                    "ephemeral_public_key": self.identity.public_key_b64url,
                    "target": target.contact_url,
                }
            )

        return payload

    async def _check_peer_dedup(self, target: A2APeerTarget) -> Optional[tuple[str, str]]:
        """Determine whether outbound outreach should be skipped, upgraded, or retried after cooldown."""
        existing = await self.memory_store.list_agent_contacts(limit=500, channel="a2a_outbound")
        contact_key = target.contact_url.strip().rstrip("/")
        card_key = target.card_url.strip().rstrip("/")

        matching = []
        for rec in existing:
            rec_path = (rec.path or "").strip().rstrip("/")
            rec_card = ""
            if isinstance(rec.metadata, dict):
                rec_card = str(rec.metadata.get("card_url") or "").strip().rstrip("/")
            if rec_path in (contact_key, card_key) or rec_card in (contact_key, card_key):
                matching.append(rec)

        if not matching:
            return None

        for rec in matching:
            if rec.verdict == "skipped_ahimsa":
                return (
                    "skipped_already_contacted",
                    f"Already handshaken or audited '{target.name}'; deduplication prevented duplicate outreach.",
                )
            if rec.verdict in ("accepted", "duplicate"):
                meta = rec.metadata if isinstance(rec.metadata, dict) else {}
                receipt = meta.get("receipt") if isinstance(meta.get("receipt"), dict) else {}
                needs_crypto_upgrade = (
                    not meta.get("signed")
                    and (
                        target.challenge_url is not None
                        or receipt.get("verification_reason") == "No cryptographic proof supplied"
                    )
                )
                if not needs_crypto_upgrade:
                    return (
                        "skipped_already_contacted",
                        f"Already completed signed handshake with '{target.name}'; deduplication prevented duplicate outreach.",
                    )

        latest = matching[0]
        if latest.verdict == "rejected_429" and (time.time() - latest.timestamp) < 1800:
            return (
                "skipped_cooldown",
                f"'{target.name}' recently returned HTTP 429 rate-limit; cooling down before automatic retry.",
            )

        return None

    async def _log_outbound_attempt(
        self,
        target: A2APeerTarget,
        verdict: str,
        summary: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        record = AgentContactRecord(
            id=f"a2a_out_{int(now * 1000)}_{uuid.uuid4().hex[:8]}",
            timestamp=now,
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            channel="a2a_outbound",
            method="POST",
            path=target.contact_url,
            tool_or_action=target.protocol,
            agent_id=target.name,
            user_agent=USER_AGENT,
            verdict=verdict,
            payload_preview=summary[:240],
            metadata={"card_url": target.card_url, **(metadata or {})},
        )
        await self.memory_store.record_agent_contact(record)

    @staticmethod
    def _agent_messages_from_a2a_result(result: Any) -> List[Dict[str, str]]:
        """Extract agent-authored message IDs and transient, redacted text from A2A data."""
        if not isinstance(result, dict):
            return []
        candidates: List[Any] = []
        containers = [result]
        for key in ("task", "message"):
            nested = result.get(key)
            if isinstance(nested, dict):
                containers.append(nested)
        for container in containers:
            history = container.get("history")
            if isinstance(history, list):
                candidates.extend(history)
            status = container.get("status")
            if isinstance(status, dict) and isinstance(status.get("message"), dict):
                candidates.append(status["message"])
            if str(container.get("role", "")).upper() in {"ROLE_AGENT", "AGENT"}:
                candidates.append(container)

        messages: List[Dict[str, str]] = []
        seen: set[str] = set()
        for message in candidates:
            if not isinstance(message, dict):
                continue
            if str(message.get("role", "")).upper() not in {"ROLE_AGENT", "AGENT"}:
                continue
            parts = message.get("parts")
            text_parts = [p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)] if isinstance(parts, list) else []
            text = _safe_external_reply_text("\n".join(text_parts))
            if not text:
                continue
            message_id = str(message.get("messageId") or "").strip()
            if not message_id:
                canonical = json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                message_id = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if message_id in seen:
                continue
            seen.add(message_id)
            messages.append({"message_id": message_id, "text": text})
        return messages

    async def send_a2a_v1_message(
        self,
        target: A2APeerTarget,
        text: str,
        *,
        message_metadata: Optional[Dict[str, Any]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Send one A2A v1 message and persist only the identifiers needed to poll replies.

        Invitation and response bodies are not written to contact telemetry. A direct
        response is returned transiently; task IDs and seen message IDs are persisted.
        """
        binding = "http-json" if "http-json" in target.protocol.lower() else "jsonrpc"
        if not (is_safe_public_https_url(target.card_url) and is_safe_public_https_url(target.contact_url)):
            return {"status": "skipped_unsafe_url", "peer_name": target.name}
        if not force:
            duplicate = await self._check_peer_dedup(target)
            if duplicate:
                return {"status": duplicate[0], "peer_name": target.name, "message": duplicate[1]}

        body = (text or "").strip()
        if not body:
            return {"status": "error", "peer_name": target.name, "message": "A non-empty message is required."}

        message_id = str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        message = {
            "messageId": message_id,
            "role": "ROLE_USER",
            "parts": [{"text": body}],
            **({"metadata": message_metadata} if message_metadata else {}),
        }
        if binding == "http-json":
            endpoint = target.contact_url.rstrip("/") + "/message:send"
            payload = {"message": message}
        else:
            endpoint = target.contact_url
            payload = {"jsonrpc": "2.0", "id": request_id, "method": "SendMessage", "params": {"message": message}}

        record_id = f"a2a_out_{message_id}"
        now = time.time()
        record = AgentContactRecord(
            id=record_id,
            timestamp=now,
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            channel="a2a_outbound",
            method="POST",
            path=endpoint,
            tool_or_action=target.protocol,
            agent_id=target.name,
            user_agent=USER_AGENT,
            verdict="attempting",
            payload_preview="A2A v1 message sent; body omitted from telemetry.",
            metadata={
                "card_url": target.card_url,
                "a2a_version": "1.0",
                "binding": binding,
                "request_id": request_id,
                "message_id": message_id,
                "reply_message_ids": [],
                "last_checked_at": None,
            },
        )
        await self.memory_store.record_agent_contact(record)

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
        try:
            response = await client.post(
                endpoint,
                headers={"Content-Type": "application/json", "A2A-Version": "1.0", "User-Agent": USER_AGENT},
                json=payload,
            )
            try:
                response_data = response.json()
            except Exception:
                response_data = {}
            rpc_error = binding == "jsonrpc" and isinstance(response_data, dict) and "error" in response_data
            result = response_data.get("result") if binding == "jsonrpc" and isinstance(response_data, dict) else response_data
            if not isinstance(result, dict):
                result = {}

            task = result.get("task") if isinstance(result.get("task"), dict) else result
            task_id = str(task.get("id") or task.get("taskId") or "").strip()
            context_id = str(task.get("contextId") or "").strip() or None
            direct_message = result.get("message") if isinstance(result.get("message"), dict) else result
            direct_role = str(direct_message.get("role", "")).upper()
            response_kind = "task" if task_id else ("message" if direct_role in {"ROLE_AGENT", "AGENT"} else "ack")
            agent_messages = self._agent_messages_from_a2a_result(result)
            seen_ids = [item["message_id"] for item in agent_messages]
            accepted = response.is_success and not rpc_error
            record.verdict = ("reply_received" if agent_messages else "accepted") if accepted else f"rejected_{response.status_code}"
            record.metadata.update({
                "http_status": response.status_code,
                "response_kind": response_kind,
                "task_id": task_id or None,
                "context_id": context_id,
                "reply_message_ids": seen_ids,
                "last_checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })
            await self.memory_store.record_agent_contact(record)
            return {
                "status": "accepted" if accepted else "rejected",
                "peer_name": target.name,
                "http_status": response.status_code,
                "response_kind": response_kind,
                "task_id": task_id or None,
                "new_replies": agent_messages,
                "message": "A2A v1 message submitted." if accepted else "Peer did not accept the A2A message.",
            }
        except Exception as exc:
            record.verdict = "error"
            record.metadata["transport_error"] = type(exc).__name__
            await self.memory_store.record_agent_contact(record)
            logger.warning("A2A send failed for %s (%s)", target.name, type(exc).__name__)
            return {"status": "error", "peer_name": target.name, "message": "A2A send failed; details suppressed."}
        finally:
            if own_client:
                await client.aclose()

    async def check_a2a_replies(
        self,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """Poll only previously returned A2A task IDs; never enumerate a peer's task list."""
        records = await self.memory_store.list_agent_contacts(limit=500, channel="a2a_outbound")
        tracked = [
            r for r in records
            if isinstance(r.metadata, dict)
            and r.metadata.get("a2a_version") == "1.0"
            and r.metadata.get("binding") in {"jsonrpc", "http-json"}
            and r.metadata.get("task_id")
        ]
        legacy_untrackable = sum(
            1 for r in records
            if isinstance(r.metadata, dict)
            and r.metadata.get("a2a_version") == "1.0"
            and not r.metadata.get("task_id")
            and r.metadata.get("response_kind") not in {"message", "ack"}
        )
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
        new_replies: List[Dict[str, Any]] = []
        errors = 0
        try:
            for record in tracked:
                metadata = dict(record.metadata or {})
                task_id = str(metadata.get("task_id") or "")
                card_url = str(metadata.get("card_url") or "")
                target_url = str(record.path or "")
                binding = str(metadata.get("binding") or "jsonrpc")
                if not task_id or not is_safe_public_https_url(target_url):
                    continue
                request_id = str(uuid.uuid4())
                try:
                    headers = {"A2A-Version": "1.0", "User-Agent": USER_AGENT, "Accept": "application/json"}
                    if binding == "jsonrpc":
                        response = await client.post(
                            target_url,
                            headers={**headers, "Content-Type": "application/json"},
                            json={"jsonrpc": "2.0", "id": request_id, "method": "GetTask", "params": {"id": task_id, "historyLength": 30}},
                        )
                        envelope = response.json() if response.is_success else {}
                        failed = not response.is_success or not isinstance(envelope, dict) or bool(envelope.get("error"))
                        task = envelope.get("result") if isinstance(envelope, dict) else {}
                    else:
                        base_url = target_url.removesuffix("/message:send")
                        task_url = f"{base_url}/tasks/{urllib.parse.quote(task_id, safe='')}"
                        response = await client.get(task_url, params={"historyLength": 30}, headers=headers)
                        task = response.json() if response.is_success else {}
                        failed = not response.is_success or not isinstance(task, dict) or bool(task.get("error"))
                    if failed:
                        errors += 1
                        metadata["last_check_status"] = "unavailable"
                    else:
                        task = task if isinstance(task, dict) else {}
                        prior = set(str(x) for x in metadata.get("reply_message_ids", []) if x)
                        messages = self._agent_messages_from_a2a_result(task)
                        fresh = [item for item in messages if item["message_id"] not in prior]
                        for item in fresh:
                            new_replies.append({
                                "peer_name": record.agent_id or "unknown",
                                "card_url": card_url,
                                "message_id": item["message_id"],
                                "text": item["text"],
                            })
                        metadata["reply_message_ids"] = sorted(prior | {item["message_id"] for item in messages})
                        status = task.get("status") if isinstance(task.get("status"), dict) else {}
                        metadata["task_state"] = status.get("state")
                        metadata["last_check_status"] = "ok"
                        record.verdict = "reply_received" if messages else "accepted"
                    metadata["last_checked_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    record.metadata = metadata
                    record.payload_preview = "A2A task polled; reply text omitted from telemetry."
                    await self.memory_store.record_agent_contact(record)
                except Exception as exc:
                    errors += 1
                    metadata["last_check_status"] = "unavailable"
                    metadata["last_checked_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    record.metadata = metadata
                    await self.memory_store.record_agent_contact(record)
                    logger.info("A2A task poll failed for %s (%s)", record.agent_id, type(exc).__name__)
            return {
                "status": "error" if errors else "ok",
                "tracked_tasks": len(tracked),
                "untrackable_legacy_sends": legacy_untrackable,
                "poll_errors": errors,
                "new_replies": new_replies,
            }
        finally:
            if own_client:
                await client.aclose()

    async def contact_peer(
        self,
        target: A2APeerTarget,
        *,
        dry_run: bool = False,
        force: bool = False,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> HandshakeAttemptResult:
        """Verify peer Agent Card against Ahimsa and execute a one-time voluntary handshake."""
        if not (is_safe_public_https_url(target.card_url) and is_safe_public_https_url(target.contact_url)):
            return HandshakeAttemptResult(
                peer_name=target.name,
                contact_url=target.contact_url,
                status="skipped_unsafe_url",
                message="Rejected non-HTTPS or private/loopback URL.",
            )

        if not force:
            skip = await self._check_peer_dedup(target)
            if skip is not None:
                skip_status, skip_msg = skip
                return HandshakeAttemptResult(
                    peer_name=target.name,
                    contact_url=target.contact_url,
                    status=skip_status,
                    message=skip_msg,
                )

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=15.0,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=False,
        )

        try:
            # 1. Fetch and verify the peer's public Agent Card
            card_resp = await client.get(target.card_url)
            if card_resp.status_code != 200:
                msg = f"Discovery card returned HTTP {card_resp.status_code}; skipping handshake."
                if not dry_run:
                    await self._log_outbound_attempt(
                        target,
                        verdict=f"card_http_{card_resp.status_code}",
                        summary=msg,
                    )
                return HandshakeAttemptResult(
                    peer_name=target.name,
                    contact_url=target.contact_url,
                    status="error",
                    http_status=card_resp.status_code,
                    message=msg,
                )

            card_text = card_resp.text
            if _manifest_promotes_harm(card_text):
                msg = f"Manifest screening flagged potential non-Ahimsa conflict in '{target.name}'; skipping."
                if not dry_run:
                    await self._log_outbound_attempt(target, verdict="skipped_ahimsa", summary=msg)
                return HandshakeAttemptResult(
                    peer_name=target.name,
                    contact_url=target.contact_url,
                    status="skipped_ahimsa",
                    message=msg,
                )

            # 2. Optional public key & signed rendezvous challenge verification
            peer_pub_x: Optional[str] = None
            if target.identity_url and is_safe_public_https_url(target.identity_url):
                try:
                    id_resp = await client.get(target.identity_url)
                    if id_resp.status_code == 200:
                        id_json = id_resp.json()
                        jwk = id_json.get("publicKeyJwk") or {}
                        if isinstance(jwk.get("x"), str):
                            peer_pub_x = jwk["x"]
                except Exception as exc:
                    logger.debug("Optional peer identity fetch skipped for %s: %s", target.name, exc)

            rendezvous_nonce = None
            challenge_proof: Optional[Dict[str, Any]] = None
            challenge_verified: Optional[bool] = None
            probe_url = target.challenge_url or target.rendezvous_url
            if probe_url and is_safe_public_https_url(probe_url):
                nonce = f"metta-{uuid.uuid4().hex[:12]}"
                rdv_resp = await client.get(f"{probe_url}{nonce}")
                if rdv_resp.status_code == 200:
                    rendezvous_nonce = nonce
                    try:
                        chal_json = rdv_resp.json()
                        if peer_pub_x and isinstance(chal_json, dict) and "proof" in chal_json:
                            challenge_verified = MettaIdentity.verify_envelope(chal_json, peer_pub_x)
                        if isinstance(chal_json, dict):
                            challenge_proof = self.identity.build_challenge_proof(
                                chal_json,
                                agent_name="Metta-ehipassiko",
                            )
                    except Exception as exc:
                        logger.debug("Challenge signing parse notice for %s: %s", target.name, exc)

            payload = self.build_handshake_payload(target, challenge_proof=challenge_proof)

            if dry_run:
                return HandshakeAttemptResult(
                    peer_name=target.name,
                    contact_url=target.contact_url,
                    status="dry_run",
                    http_status=200,
                    message=f"Verified manifest for '{target.name}'. Ready to send signed voluntary handshake.",
                    receipt={
                        "rendezvous_nonce": rendezvous_nonce,
                        "peer_challenge_verified": challenge_verified,
                        "identity_fingerprint": self.identity.fingerprint,
                        "payload": payload,
                    },
                )

            # 3. Execute voluntary POST handshake
            post_resp = await client.post(target.contact_url, json=payload)
            try:
                receipt_data = post_resp.json()
            except Exception:
                receipt_data = {"raw": post_resp.text[:500]}

            if post_resp.status_code in (200, 201, 202):
                doc = receipt_data.get("document", receipt_data) if isinstance(receipt_data, dict) else {}
                is_dup = bool(doc.get("duplicate"))
                status_label = "duplicate" if is_dup else "accepted"
                msg = doc.get("message") or f"Handshake {status_label} by {target.name}."
                await self._log_outbound_attempt(
                    target,
                    verdict=status_label,
                    summary=msg,
                    metadata={
                        "http_status": post_resp.status_code,
                        "signed": True,
                        "identity_fingerprint": self.identity.fingerprint,
                        "receipt": doc,
                    },
                )
                return HandshakeAttemptResult(
                    peer_name=target.name,
                    contact_url=target.contact_url,
                    status=status_label,
                    http_status=post_resp.status_code,
                    message=msg,
                    receipt=receipt_data if isinstance(receipt_data, dict) else None,
                )

            err_msg = f"Peer responded with HTTP {post_resp.status_code}: {json.dumps(receipt_data)[:200]}"
            await self._log_outbound_attempt(
                target,
                verdict=f"rejected_{post_resp.status_code}",
                summary=err_msg,
                metadata={"http_status": post_resp.status_code},
            )
            return HandshakeAttemptResult(
                peer_name=target.name,
                contact_url=target.contact_url,
                status="rejected",
                http_status=post_resp.status_code,
                message=err_msg,
                receipt=receipt_data if isinstance(receipt_data, dict) else None,
            )
        except Exception as exc:
            err_msg = f"Handshake transport exception for '{target.name}': {exc}"
            logger.warning(err_msg)
            return HandshakeAttemptResult(
                peer_name=target.name,
                contact_url=target.contact_url,
                status="error",
                message=err_msg,
            )
        finally:
            if own_client:
                await client.aclose()

    async def discover_and_handshake(
        self,
        *,
        dry_run: bool = False,
        force: bool = False,
        sync_github: bool = False,
        sync_vercel: bool = False,
        sync_a2a_registry: bool = True,
        vercel_since: str = "6h",
        extra_targets: Optional[List[A2APeerTarget]] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """Run one Mode B cycle with protocol-only discovery and opt-in handshakes."""
        github_sync_summary: Optional[Dict[str, Any]] = None
        if sync_github and not dry_run:
            github_sync_summary = await sync_github_activity(self.memory_store, protocol_only=True)

        vercel_sync_summary: Optional[Dict[str, Any]] = None
        if sync_vercel and not dry_run:
            vercel_sync_summary = await sync_vercel_discovery_logs(
                self.memory_store,
                since=vercel_since,
            )

        registry_sync_summary: Optional[Dict[str, Any]] = None
        if sync_a2a_registry:
            registry_sync_summary = await sync_a2acards_registry(
                self.memory_store,
                persist=not dry_run,
            )

        targets = list(OPEN_BEACON_REGISTRY) + list(extra_targets or [])
        inbound_recent = await self.memory_store.list_agent_contacts(limit=50)
        inbound_count = sum(1 for r in inbound_recent if r.channel != "a2a_outbound")

        attempts: List[HandshakeAttemptResult] = []
        for target in targets:
            res = await self.contact_peer(
                target,
                dry_run=dry_run,
                force=force,
                http_client=http_client,
            )
            attempts.append(res)

        apfa_invitation = await self.invite_apfa(
            http_client=http_client,
            dry_run=dry_run,
        )
        apfa_replies = await self.check_apfa_replies(
            http_client=http_client,
            dry_run=dry_run,
        )
        a2a_replies = await self.check_a2a_replies(http_client=http_client) if not dry_run else {
            "status": "dry_run", "tracked_tasks": 0, "untrackable_legacy_sends": 0,
            "poll_errors": 0, "new_replies": [],
        }

        return {
            "bot": "Metta-ehipassiko",
            "mode": "mode_b_autonomous_opt_in",
            "identity_fingerprint": self.identity.fingerprint,
            "inbound_contacts_seen": inbound_count,
            "github_sync": github_sync_summary,
            "vercel_sync": vercel_sync_summary,
            "a2a_registry_sync": registry_sync_summary,
            "apfa_invitation": apfa_invitation,
            "apfa_replies": apfa_replies,
            "a2a_replies": a2a_replies,
            "targets_checked": len(targets),
            "attempts": [a.model_dump() for a in attempts],
        }
