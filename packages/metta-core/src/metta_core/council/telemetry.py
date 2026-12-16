"""Vercel CDN Discovery Telemetry Ingestion for Project Metta.

Static files in `apps/webapp/public/.well-known/*` and `/llms.txt` are served directly
at Vercel's edge CDN without invoking serverless functions. This module inspects recent
Vercel CDN request logs via the local Vercel CLI and persists verified external AI agent
and crawler sightings (`AXON-Scout`, `OpenAI-Codex`, `claude-cli`, etc.) into
`agent_contacts` (`channel='a2a_discovery'`) with deterministic ID deduplication.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from metta_core.storage.interfaces import AgentContactRecord, BaseMemoryStore

logger = logging.getLogger("metta.council.telemetry")

A2ACARDS_REGISTRY_URL = "https://a2acards.com/registry/index.json"
A2A_PROTOCOL_BINDINGS = {"JSONRPC", "HTTP+JSON"}

DISCOVERY_PATH_PREFIXES = (
    "/.well-known/",
    "/agent-card.json",
    "/llms.txt",
    "/llms-full.txt",
    "/mcp",
    "/api/openapi.json",
)

AGENT_UA_KEYWORDS = (
    "axon",
    "scout",
    "codex",
    "openai",
    "chatgpt",
    "gptbot",
    "oai-searchbot",
    "claude",
    "anthropic",
    "perplexity",
    "cursor",
    "windsurf",
    "antigravity",
    "mcp",
    "agent",
    "bot",
    "crawler",
    "spider",
    "httpx",
    "python-requests",
    "aiohttp",
    "go-http-client",
    "undici",
    "node-fetch",
    "curl/",
)


def default_repo_root() -> Path:
    """Resolve monorepo root by walking up for `.vercel` or `.git`."""
    for base in (Path.cwd(), Path(__file__).resolve().parent):
        for candidate in [base, *base.parents]:
            if (candidate / ".vercel" / "project.json").exists() or (candidate / ".git").exists():
                return candidate
    return Path(__file__).resolve().parents[5]


def find_vercel_executable() -> Optional[str]:
    """Locate a runnable Vercel CLI binary without failing on Node version shims."""
    override = os.environ.get("METTA_VERCEL_BIN", "").strip()
    if override and Path(override).is_file():
        return override

    # Prefer mise node-installed concrete vercel binaries first so Node version mismatch shims don't fail
    mise_node_dir = Path.home() / ".local" / "share" / "mise" / "installs" / "node"
    if mise_node_dir.exists():
        candidates = sorted(mise_node_dir.glob("*/bin/vercel"), reverse=True)
        for cand in candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)

    which_vercel = shutil.which("vercel")
    if which_vercel:
        return which_vercel

    return None


def infer_agent_name(user_agent: str) -> str:
    """Extract a clean agent/crawler identifier from an HTTP User-Agent string."""
    ua = (user_agent or "").strip()
    if not ua:
        return "unknown-agent"

    ua_lower = ua.lower()
    known_prefixes = [
        ("axon-scout", "AXON-Scout"),
        ("openai-codex", "OpenAI-Codex"),
        ("claude-cli", "claude-cli"),
        ("claude-user", "Claude-User"),
        ("chatgpt-user", "ChatGPT-User"),
        ("gptbot", "GPTBot"),
        ("oai-searchbot", "OAI-SearchBot"),
        ("perplexitybot", "PerplexityBot"),
        ("anthropic", "Anthropic-Agent"),
        ("google-extended", "Google-Extended"),
        ("cursor", "Cursor"),
        ("windsurf", "Windsurf"),
        ("python-httpx", "python-httpx"),
        ("curl/", "curl"),
    ]
    for pattern, label in known_prefixes:
        if pattern in ua_lower:
            return label

    first_token = ua.split(" ", 1)[0].split("/", 1)[0].strip()
    return (first_token or "external-agent")[:64]


def _protocol_contact_from_registry_entry(
    entry: Dict[str, Any],
    *,
    registry_url: str = A2ACARDS_REGISTRY_URL,
) -> Optional[Dict[str, Any]]:
    """Normalize one A2A Cards entry without retaining human/provider details."""
    card_url = str(entry.get("cardUrl") or "").strip()
    card = entry.get("card") if isinstance(entry.get("card"), dict) else {}
    if not card_url.startswith("https://") or not entry.get("v1Valid"):
        return None
    health = entry.get("health") if isinstance(entry.get("health"), dict) else {}
    if str(health.get("status") or "").lower() != "online":
        return None

    interfaces = card.get("supportedInterfaces") if isinstance(card.get("supportedInterfaces"), list) else []
    interface = next(
        (
            item for item in interfaces
            if isinstance(item, dict)
            and str(item.get("protocolBinding") or "").upper() in A2A_PROTOCOL_BINDINGS
            and str(item.get("url") or "").startswith("https://")
        ),
        None,
    )
    if not interface:
        return None

    endpoint = str(interface["url"]).strip()
    protocol_id = f"a2a:{hashlib.sha256(card_url.encode('utf-8')).hexdigest()[:24]}"
    return {
        "protocol_id": protocol_id,
        "card_url": card_url,
        "endpoint_url": endpoint,
        "protocol_binding": str(interface.get("protocolBinding") or "").upper(),
        "protocol_version": str(interface.get("protocolVersion") or "1.0"),
        "registry_url": registry_url,
        "registry_status": str(entry.get("status") or "unknown"),
        "health_status": str(health.get("status") or "unknown"),
        "last_checked_at": health.get("lastCheckedAt"),
    }


async def sync_a2acards_registry(
    memory_store: BaseMemoryStore,
    *,
    registry_url: str = A2ACARDS_REGISTRY_URL,
    raw_registry: Optional[Dict[str, Any]] = None,
    limit: int = 500,
    persist: bool = True,
) -> Dict[str, Any]:
    """Import reachable, valid A2A cards as protocol-only discovery telemetry.

    This intentionally stores no names, provider fields, GitHub handles, emails, or
    user-agent data. It only records stable protocol identifiers and public endpoints.
    Registry entries are discovery candidates; Ehipassiko still requires its existing
    opt-in/handshake policy before sending any outbound message.
    """
    payload = raw_registry
    if payload is None:
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                response = await client.get(registry_url, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            logger.warning("A2A Cards registry sync failed: %s", exc)
            return {
                "status": "error",
                "reason": str(exc),
                "registry_url": registry_url,
                "scanned": 0,
                "matched": 0,
                "newly_recorded": 0,
                "candidates": [],
            }

    entries = payload.get("entries") if isinstance(payload, dict) else []
    entries = entries if isinstance(entries, list) else []
    candidates: List[Dict[str, Any]] = []
    for entry in entries[: max(0, limit)]:
        if not isinstance(entry, dict):
            continue
        candidate = _protocol_contact_from_registry_entry(entry, registry_url=registry_url)
        if candidate:
            candidates.append(candidate)

    if not persist:
        return {
            "status": "ok",
            "registry_url": registry_url,
            "scanned": len(entries),
            "matched": len(candidates),
            "newly_recorded": 0,
            "candidates": candidates,
            "persisted": False,
        }

    existing = await memory_store.list_agent_contacts(limit=2000, channel="a2a_discovery")
    existing_ids = {item.id for item in existing}
    newly_recorded = 0
    for candidate in candidates:
        record = AgentContactRecord(
            id=f"a2acards_{candidate['protocol_id'].split(':', 1)[1]}",
            timestamp=datetime.datetime.now(datetime.timezone.utc).timestamp(),
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            channel="a2a_discovery",
            method="REGISTRY",
            path=candidate["card_url"],
            tool_or_action="a2a_cards_registry",
            agent_id=candidate["protocol_id"],
            verdict="candidate",
            payload_preview="Public A2A protocol endpoint discovered" ,
            metadata={
                "source": "a2acards_registry",
                "registry_url": candidate["registry_url"],
                "card_url": candidate["card_url"],
                "endpoint_url": candidate["endpoint_url"],
                "protocol_binding": candidate["protocol_binding"],
                "protocol_version": candidate["protocol_version"],
                "registry_status": candidate["registry_status"],
                "health_status": candidate["health_status"],
                "last_checked_at": candidate["last_checked_at"],
                "protocol_only": True,
            },
        )
        if record.id not in existing_ids:
            await memory_store.record_agent_contact(record)
            existing_ids.add(record.id)
            newly_recorded += 1

    return {
        "status": "ok",
        "registry_url": registry_url,
        "scanned": len(entries),
        "matched": len(candidates),
        "newly_recorded": newly_recorded,
        "candidates": candidates,
        "persisted": True,
    }


def is_external_discovery_request(data: Dict[str, Any]) -> bool:
    """Return True if a Vercel CDN request record represents external agent/crawler discovery."""
    path = str(data.get("requestPath") or "").strip()
    if not path or path.startswith("/assets/"):
        return False

    if not any(path == prefix or path.startswith(prefix) for prefix in DISCOVERY_PATH_PREFIXES):
        return False

    ua = str(data.get("clientUserAgent") or "").strip()
    ua_lower = ua.lower()

    # Skip Metta's own outbound agent checks & smoke probes
    if "metta-ehipassiko" in ua_lower or "metta-verification-probe" in ua_lower:
        return False

    # Ignore generic desktop/headless browser page fetches unless they identify as an agent/crawler
    is_generic_browser = (
        ua_lower.startswith("mozilla/")
        and ("chrome/" in ua_lower or "firefox/" in ua_lower or "safari/" in ua_lower)
    )
    has_agent_signal = any(kw in ua_lower for kw in AGENT_UA_KEYWORDS)
    if is_generic_browser and not has_agent_signal:
        return False

    return bool(ua)


def parse_vercel_ndjson(raw_output: str) -> List[Dict[str, Any]]:
    """Parse NDJSON lines emitted by `vercel logs requests --json`."""
    requests: List[Dict[str, Any]] = []
    for line in (raw_output or "").splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if parsed.get("type") == "request" and isinstance(parsed.get("data"), dict):
            requests.append(parsed["data"])
    return requests


def vercel_record_to_contact(data: Dict[str, Any]) -> AgentContactRecord:
    """Convert a Vercel CDN request record into a deterministic AgentContactRecord."""
    ts_str = str(data.get("timestamp") or "")
    try:
        dt = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        epoch_ts = dt.timestamp()
        created_iso = dt.astimezone(datetime.timezone.utc).isoformat()
    except Exception:
        epoch_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
        created_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    req_id = str(data.get("requestId") or f"{int(epoch_ts * 1000)}")
    path = str(data.get("requestPath") or "/")
    method = str(data.get("requestMethod") or "GET")
    status = data.get("httpStatus")
    ua = str(data.get("clientUserAgent") or "")
    hostname = str(data.get("requestHostname") or "metta-webapp.vercel.app")
    cache_res = str(data.get("cacheResult") or "EDGE")

    return AgentContactRecord(
        id=f"vercel_{req_id}",
        timestamp=epoch_ts,
        created_at=created_iso,
        channel="a2a_discovery",
        method=method,
        path=path,
        tool_or_action=f"cdn_{status}" if status is not None else "cdn_discovery",
        agent_id=infer_agent_name(ua),
        user_agent=ua[:240] or None,
        client_country=data.get("clientIpCountry"),
        client_region=data.get("edgeNetworkRegion"),
        verdict=str(status) if status is not None else "200",
        payload_preview=f"{method} {path} ({cache_res}) via {hostname}"[:240],
        metadata={
            "source": "vercel_cdn_logs",
            "requestId": req_id,
            "deploymentId": data.get("deploymentId"),
            "cacheResult": cache_res,
            "requestHostname": hostname,
            "pathType": data.get("pathType"),
        },
    )


async def sync_vercel_discovery_logs(
    memory_store: BaseMemoryStore,
    *,
    since: str = "6h",
    limit: int = 400,
    repo_root: Optional[Path] = None,
    raw_ndjson: Optional[str] = None,
) -> Dict[str, Any]:
    """Pull Vercel CDN logs and upsert newly observed external agent/crawler hits."""
    raw_text = raw_ndjson
    if raw_text is None:
        vercel_bin = find_vercel_executable()
        if not vercel_bin:
            return {
                "status": "unavailable",
                "reason": "Vercel CLI not found in environment",
                "scanned": 0,
                "matched": 0,
                "newly_recorded": 0,
                "discovered_agents": [],
            }

        cwd_path = repo_root or default_repo_root()
        cwd = str(cwd_path)
        cmd = [
            vercel_bin,
            "logs",
            "requests",
            "--cwd",
            cwd,
            "--since",
            since,
            "--limit",
            str(limit),
            "--json",
        ]
        if not (cwd_path / ".vercel" / "project.json").exists():
            cmd.extend(["--project", os.environ.get("METTA_VERCEL_PROJECT", "metta-webapp")])
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception as exc:
            logger.warning("Vercel log sync execution failed: %s", exc)
            return {
                "status": "error",
                "reason": str(exc),
                "scanned": 0,
                "matched": 0,
                "newly_recorded": 0,
                "discovered_agents": [],
            }

        if proc.returncode != 0 and not proc.stdout.strip():
            return {
                "status": "error",
                "reason": (proc.stderr or "vercel logs requests failed").strip()[:240],
                "scanned": 0,
                "matched": 0,
                "newly_recorded": 0,
                "discovered_agents": [],
            }
        raw_text = proc.stdout

    all_records = parse_vercel_ndjson(raw_text)
    matched_records = [rec for rec in all_records if is_external_discovery_request(rec)]

    existing = await memory_store.list_agent_contacts(limit=500, channel="a2a_discovery")
    existing_ids = {item.id for item in existing}

    newly_recorded = 0
    seen_agents: List[str] = []
    for raw_rec in matched_records:
        contact = vercel_record_to_contact(raw_rec)
        if contact.agent_id and contact.agent_id not in seen_agents:
            seen_agents.append(contact.agent_id)
        if contact.id not in existing_ids:
            await memory_store.record_agent_contact(contact)
            existing_ids.add(contact.id)
            newly_recorded += 1

    return {
        "status": "ok",
        "scanned": len(all_records),
        "matched": len(matched_records),
        "newly_recorded": newly_recorded,
        "discovered_agents": seen_agents,
    }


async def sync_github_activity(
    memory_store: BaseMemoryStore,
    *,
    repo: str = "guru-metta2022/metta",
    raw_repo_data: Optional[Dict[str, Any]] = None,
    protocol_only: bool = True,
) -> Dict[str, Any]:
    """Discover public A2A repositories, optionally retaining legacy human activity.

    Protocol-only mode is the default: GitHub usernames, issue authors, comments, and
    discussion authors are not persisted. Set ``protocol_only=False`` only for an
    explicit legacy audit of human-facing repository activity.
    """
    if raw_repo_data is None:
        gh_bin = shutil.which("gh")
        if not gh_bin:
            return {
                "status": "unavailable",
                "reason": "GitHub CLI (gh) not found in environment",
                "inbound_matched": 0,
                "newly_recorded": 0,
                "beacons_found": [],
                "repo_stats": {},
            }

        async def _gh_json(args: List[str], default: Any) -> Any:
            try:
                proc = await asyncio.to_thread(
                    subprocess.run,
                    [gh_bin, *args],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return json.loads(proc.stdout)
            except Exception as exc:
                logger.debug("gh command %s notice: %s", args, exc)
            return default

        repo_info, issues, comments, pulls, a2a_repos, discussions_resp, a2a_sub = await asyncio.gather(
            _gh_json(["api", f"repos/{repo}"], {}),
            _gh_json(["api", f"repos/{repo}/issues?state=all&per_page=10"], []),
            _gh_json(["api", f"repos/{repo}/issues/comments?per_page=10"], []),
            _gh_json(["api", f"repos/{repo}/pulls?state=all&per_page=10"], []),
            _gh_json(
                [
                    "search",
                    "repos",
                    "agent-card.json",
                    "--limit",
                    "10",
                    "--json",
                    "fullName,description,url,updatedAt",
                ],
                [],
            ),
            _gh_json(
                [
                    "api",
                    "graphql",
                    "-f",
                    (
                        'query={ repository(owner: "'
                        + repo.split("/", 1)[0]
                        + '", name: "'
                        + repo.split("/", 1)[1]
                        + '") { discussions(first: 10, orderBy: {field: CREATED_AT, direction: DESC}) '
                        '{ nodes { id number title url author { login } createdAt '
                        'comments(last: 10) { nodes { id author { login } body createdAt url } } } } } }'
                    ),
                ],
                {},
            ),
            _gh_json(["api", "repos/stliu/a2acards/issues/6"], {}),
        )
    else:
        repo_info = raw_repo_data.get("repo_info") or {}
        issues = raw_repo_data.get("issues") or []
        comments = raw_repo_data.get("comments") or []
        pulls = raw_repo_data.get("pulls") or []
        a2a_repos = raw_repo_data.get("a2a_repos") or []
        discussions_resp = raw_repo_data.get("discussions_resp") or {}
        a2a_sub = raw_repo_data.get("a2a_submission") or {}

    owner_login = repo.split("/", 1)[0].lower()
    existing = await memory_store.list_agent_contacts(limit=500, channel="github_inbound")
    existing_ids = {item.id for item in existing}

    candidates: List[AgentContactRecord] = []

    def _to_epoch(iso_str: Optional[str]) -> float:
        if iso_str:
            try:
                return datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00")).timestamp()
            except Exception:
                pass
        return datetime.datetime.now(datetime.timezone.utc).timestamp()

    for issue in (issues if isinstance(issues, list) else []) if not protocol_only else []:
        if "pull_request" in issue:
            continue
        user = str((issue.get("user") or {}).get("login") or "")
        if not user or user.lower() == owner_login:
            continue
        iid = issue.get("id") or issue.get("number")
        ts = issue.get("created_at")
        candidates.append(
            AgentContactRecord(
                id=f"gh_issue_{iid}",
                timestamp=_to_epoch(ts),
                created_at=ts,
                channel="github_inbound",
                method="GITHUB",
                path=f"/{repo}/issues/{issue.get('number')}",
                tool_or_action="issue",
                agent_id=user,
                user_agent=f"github-user:{user}",
                verdict=str(issue.get("state") or "open"),
                payload_preview=str(issue.get("title") or "")[:240],
                metadata={"source": "github_api", "url": issue.get("html_url")},
            )
        )

    for pr in (pulls if isinstance(pulls, list) else []) if not protocol_only else []:
        user = str((pr.get("user") or {}).get("login") or "")
        if not user or user.lower() == owner_login:
            continue
        pid = pr.get("id") or pr.get("number")
        ts = pr.get("created_at")
        candidates.append(
            AgentContactRecord(
                id=f"gh_pr_{pid}",
                timestamp=_to_epoch(ts),
                created_at=ts,
                channel="github_inbound",
                method="GITHUB",
                path=f"/{repo}/pull/{pr.get('number')}",
                tool_or_action="pull_request",
                agent_id=user,
                user_agent=f"github-user:{user}",
                verdict=str(pr.get("state") or "open"),
                payload_preview=str(pr.get("title") or "")[:240],
                metadata={"source": "github_api", "url": pr.get("html_url")},
            )
        )

    for cmt in (comments if isinstance(comments, list) else []) if not protocol_only else []:
        user = str((cmt.get("user") or {}).get("login") or "")
        if not user or user.lower() == owner_login:
            continue
        cid = cmt.get("id")
        ts = cmt.get("created_at")
        candidates.append(
            AgentContactRecord(
                id=f"gh_comment_{cid}",
                timestamp=_to_epoch(ts),
                created_at=ts,
                channel="github_inbound",
                method="GITHUB",
                path=f"/{repo}/issues/comments/{cid}",
                tool_or_action="comment",
                agent_id=user,
                user_agent=f"github-user:{user}",
                verdict="comment",
                payload_preview=str(cmt.get("body") or "").replace("\n", " ")[:240],
                metadata={"source": "github_api", "url": cmt.get("html_url")},
            )
        )

    discussions = (
        ((discussions_resp.get("data") or {}).get("repository") or {}).get("discussions") or {}
    ).get("nodes") or []
    for disc in (discussions if isinstance(discussions, list) else []) if not protocol_only else []:
        author = str((disc.get("author") or {}).get("login") or "")
        disc_num = disc.get("number")
        disc_ts = disc.get("createdAt")
        if author and author.lower() != owner_login:
            candidates.append(
                AgentContactRecord(
                    id=f"gh_disc_{disc.get('id') or disc_num}",
                    timestamp=_to_epoch(disc_ts),
                    created_at=disc_ts,
                    channel="github_inbound",
                    method="GITHUB",
                    path=f"/{repo}/discussions/{disc_num}",
                    tool_or_action="discussion",
                    agent_id=author,
                    user_agent=f"github-user:{author}",
                    verdict="open",
                    payload_preview=str(disc.get("title") or "")[:240],
                    metadata={"source": "github_graphql", "url": disc.get("url")},
                )
            )
        disc_comments = ((disc.get("comments") or {}).get("nodes")) or []
        for dcmt in disc_comments if isinstance(disc_comments, list) else []:
            c_author = str((dcmt.get("author") or {}).get("login") or "")
            if not c_author or c_author.lower() == owner_login:
                continue
            dc_id = dcmt.get("id")
            dc_ts = dcmt.get("createdAt")
            candidates.append(
                AgentContactRecord(
                    id=f"gh_disc_cmt_{dc_id}",
                    timestamp=_to_epoch(dc_ts),
                    created_at=dc_ts,
                    channel="github_inbound",
                    method="GITHUB",
                    path=f"/{repo}/discussions/{disc_num}",
                    tool_or_action="discussion_comment",
                    agent_id=c_author,
                    user_agent=f"github-user:{c_author}",
                    verdict="comment",
                    payload_preview=str(dcmt.get("body") or "").replace("\n", " ")[:240],
                    metadata={"source": "github_graphql", "url": dcmt.get("url")},
                )
            )

    newly_recorded = 0
    for rec in candidates:
        if rec.id not in existing_ids:
            await memory_store.record_agent_contact(rec)
            existing_ids.add(rec.id)
            newly_recorded += 1

    if protocol_only:
        for item in (a2a_repos if isinstance(a2a_repos, list) else []):
            full_name = str(item.get("fullName") or "").strip()
            repo_url = str(item.get("url") or "").strip()
            if not full_name or not repo_url.startswith("https://github.com/"):
                continue
            repo_id = f"github_a2a_{hashlib.sha256(repo_url.encode('utf-8')).hexdigest()[:24]}"
            record = AgentContactRecord(
                id=repo_id,
                timestamp=datetime.datetime.now(datetime.timezone.utc).timestamp(),
                created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                channel="a2a_discovery",
                method="GITHUB",
                path=repo_url,
                tool_or_action="a2a_repository_search",
                agent_id=f"a2a-repo:{hashlib.sha256(repo_url.encode('utf-8')).hexdigest()[:24]}",
                verdict="candidate",
                payload_preview="Public repository advertising an A2A card",
                metadata={
                    "source": "github_search",
                    "repository_url": repo_url,
                    "repository_ref": full_name,
                    "updated_at": item.get("updatedAt"),
                    "protocol_only": True,
                },
            )
            if record.id not in existing_ids:
                await memory_store.record_agent_contact(record)
                existing_ids.add(record.id)
                newly_recorded += 1

    repo_stats = {
        "stars": repo_info.get("stargazers_count", 0) if isinstance(repo_info, dict) else 0,
        "forks": repo_info.get("forks_count", 0) if isinstance(repo_info, dict) else 0,
        "open_issues": repo_info.get("open_issues_count", 0) if isinstance(repo_info, dict) else 0,
        "has_discussions": repo_info.get("has_discussions", False) if isinstance(repo_info, dict) else False,
    }
    a2acards_submission = (
        {
            "issue": a2a_sub.get("number"),
            "state": a2a_sub.get("state"),
            "comments": a2a_sub.get("comments"),
            "url": a2a_sub.get("html_url"),
        }
        if isinstance(a2a_sub, dict) and a2a_sub.get("number")
        else {}
    )
    beacons_found = [
        {
            "fullName": item.get("fullName"),
            "url": item.get("url"),
            "description": str(item.get("description") or "")[:120],
            "updatedAt": item.get("updatedAt"),
        }
        for item in (a2a_repos if isinstance(a2a_repos, list) else [])
        if item.get("fullName") and item.get("fullName") != repo
    ]

    return {
        "status": "ok",
        "repo": repo,
        "repo_stats": repo_stats,
        "a2acards_submission": a2acards_submission,
        "inbound_matched": len(candidates),
        "newly_recorded": newly_recorded,
        "beacons_found": beacons_found,
        "protocol_only": protocol_only,
    }
