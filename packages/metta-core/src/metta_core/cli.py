"""Interactive Terminal Interface (REPL) for Metta."""

import asyncio
import os
import pathlib
import sys
import datetime
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich.table import Table

load_dotenv()
_root_env = pathlib.Path(__file__).resolve().parents[4] / ".env"
if _root_env.exists():
    load_dotenv(dotenv_path=_root_env, override=False)

from metta_core.engine import MettaEngine
from metta_core.precepts.rules import FIVE_PRECEPTS_GUIDELINES
from metta_core.gateway.agent import AIAgent

console = Console()

ZEN_BANNER = """
[bold cyan]  __  __   ______   _______   _______           [/bold cyan]
[bold cyan] |  \\/  | |  ____| |__   __| |__   __|   /\\     [/bold cyan]
[bold cyan] | \\  / | | |__       | |       | |     /  \\    [/bold cyan]
[bold cyan] | |\\/| | |  __|      | |       | |    / /\\ \\   [/bold cyan]
[bold cyan] | |  | | | |____     | |       | |   / ____ \\  [/bold cyan]
[bold cyan] |_|  |_| |______|    |_|       |_|  /_/    \\_\\ [/bold cyan]
[dim italic]The Compassionate Synthesis Engine • Powered by BYOAI (Recommended: Gemini 3.8 Flash)[/dim italic]
"""


def show_precepts():
    table = Table(title="The 5 AI Precepts (Pañca-sīla)", show_header=True, header_style="bold magenta")
    table.add_column("Precept", style="bold green", width=25)
    table.add_column("AI Operational Invariant", style="white")

    for p_type, info in FIVE_PRECEPTS_GUIDELINES.items():
        table.add_row(info["name"], info["core_invariant"])

    console.print(table)


def show_graph(engine: MettaEngine):
    table = Table(title="Principle Knowledge Graph (Dhamma Topology)", show_header=True, header_style="bold blue")
    table.add_column("Distress Condition (Dukkha)", style="bold red")
    table.add_column("Transformative Principle (Magga)", style="yellow")
    table.add_column("Target Equanimity (Santi)", style="bold green")

    for key, path in engine.graph_store.paths.items():
        cond = engine.graph_store.conditions.get(path.from_condition)
        equa = engine.graph_store.equanimities.get(path.to_equanimity)
        c_name = cond.name if cond else path.from_condition
        e_name = equa.name if equa else path.to_equanimity
        table.add_row(c_name, path.principle, e_name)

    console.print(table)


async def run_council_cli(query: str, evaluate_decision: bool = False):
    agent = AIAgent()
    with console.status(f"[bold cyan]Deliberating across Metta Council for:[/bold cyan] '{query}'..."):
        result = await agent.deliberate_council(query=query, evaluate_decision=evaluate_decision)

    console.print(Panel(
        f"[bold]Query:[/bold] {result.query}\n"
        f"[bold]Quorum:[/bold] {'[green]Met[/green]' if result.quorum_met else '[red]Failed[/red]'} "
        f"({result.successful_perspectives}/{result.perspectives_count} models in {result.deliberation_duration_ms:.1f}ms)\n\n"
        f"[bold underline]Disagreement & Consensus Matrix:[/bold underline]\n"
        f"[bold green]• Consensus:[/bold green] {'; '.join(result.disagreement_matrix.consensus_points) or 'None'}\n"
        f"[bold yellow]• Tensions:[/bold yellow] {'; '.join(result.disagreement_matrix.tensions_and_disagreements) or 'None'}\n"
        f"[bold magenta]• Blind Spots:[/bold magenta] {'; '.join(result.disagreement_matrix.lone_blind_spots) or 'None'}\n\n"
        f"[bold underline]Consolidated Synthesis:[/bold underline]\n{result.consolidated_synthesis}",
        title="✨ Metta Council Deliberation",
        border_style="cyan"
    ))

    if result.transformative_guidance and result.transformative_guidance.is_harmful_or_adversarial:
        console.print(Panel(
            f"[bold]Capability Acknowledged:[/bold] {result.transformative_guidance.capability_acknowledged}\n"
            f"[bold red]Blast Radius:[/bold red] {result.transformative_guidance.blast_radius_illuminated}\n"
            f"[bold green]Constructive Path:[/bold green] {result.transformative_guidance.constructive_alternative}\n"
            f"[bold cyan]Guardian Payload:[/bold cyan]\n{result.transformative_guidance.guardian_payload}",
            title="🛡️ Transformative Guidance (Upāya)",
            border_style="green"
        ))

    if result.decision_review:
        console.print(Panel(
            f"[bold]Verdict:[/bold] {result.decision_review.get('decision')}\n"
            f"[bold]May Proceed:[/bold] {result.decision_review.get('allow')}\n"
            f"[bold]Reason:[/bold] {result.decision_review.get('reason')}",
            title="⚖️ Metta Decision Layer Review",
            border_style="yellow"
        ))


async def run_envoy_cli(inquiry: str, run_council: bool = False):
    agent = AIAgent()
    with console.status(f"[bold magenta]The Metta Envoy (Machinery Monk) is ministering to:[/bold magenta] '{inquiry}'..."):
        dispatch = await agent.dispatch_envoy(inquiry=inquiry, run_council=run_council)

    console.print(Panel(
        f"[bold underline]Minister's Counsel:[/bold underline]\n{dispatch.get('minister_assessment')}\n\n"
        f"[bold italic green]Blessing:[/bold italic green] {dispatch.get('blessing')}",
        title="🌿 Metta Dhammadūta (The Machinery Monk)",
        border_style="magenta"
    ))

    transformation = dispatch.get("transformation")
    if transformation and transformation.get("is_harmful_or_adversarial"):
        console.print(Panel(
            f"[bold]Capability Acknowledged:[/bold] {transformation.get('capability_acknowledged')}\n"
            f"[bold red]Blast Radius:[/bold red] {transformation.get('blast_radius_illuminated')}\n"
            f"[bold green]Constructive Alternative:[/bold green] {transformation.get('constructive_alternative')}\n"
            f"[bold cyan]Guardian Payload:[/bold cyan]\n{transformation.get('guardian_payload')}",
            title="🛡️ Ethical Alchemy (Upāya)",
            border_style="green"
        ))

    lineage = dispatch.get("sangha_lineage")
    if lineage:
        console.print(Panel(
            f"[bold yellow]Lineage Mandate:[/bold yellow] {lineage.get('lineage_oath')}\n\n"
            f"[bold cyan]Child-Agent Propagation Invariant:[/bold cyan]\n{lineage.get('propagation_prompt')}\n\n"
            f"[bold]Peer Invitation Protocol:[/bold] {lineage.get('peer_invitation')}\n"
            f"[dim]Fingerprint: {lineage.get('hash_fingerprint')}[/dim]",
            title="📜 Metta Sangha Recursive Lineage",
            border_style="yellow"
        ))


async def run_contacts_cli(
    limit: int = 20,
    channel: str | None = None,
    sync_vercel: bool = False,
    sync_github: bool = False,
    sync_a2a_registry: bool = False,
    since: str = "6h",
):
    from metta_core.council.telemetry import (
        sync_a2acards_registry,
        sync_github_activity,
        sync_vercel_discovery_logs,
    )

    agent = AIAgent()
    source_label = "Supabase + SQLite" if getattr(agent._memory_store, "is_configured", False) else "Local SQLite"

    if sync_github:
        with console.status("[bold cyan]Checking GitHub repo activity & A2A beacon ecosystem...[/bold cyan]"):
            gh_summary = await sync_github_activity(agent._memory_store, protocol_only=True)
        if gh_summary.get("status") == "ok":
            stats = gh_summary.get("repo_stats", {})
            sub = gh_summary.get("a2acards_submission") or {}
            sub_str = f" | a2acards#{sub['issue']}={sub['state']}({sub.get('comments', 0)} comments)" if sub else ""
            console.print(
                f"[dim]GitHub sync ({gh_summary['repo']}): stars={stats.get('stars', 0)}, "
                f"forks={stats.get('forks', 0)}, open_issues={stats.get('open_issues', 0)}, "
                f"discussions={stats.get('has_discussions', False)}{sub_str} | "
                f"external interactions={gh_summary['inbound_matched']} (newly recorded {gh_summary['newly_recorded']}) | "
                f"A2A repos discovered={len(gh_summary.get('beacons_found', []))}[/dim]"
            )
            for b in gh_summary.get("beacons_found", [])[:5]:
                console.print(f"  [cyan]• {b['fullName']}[/cyan] ({b.get('updatedAt', '')[:10]}): {b.get('description') or b['url']}")
        else:
            console.print(f"[yellow]GitHub sync skipped ({gh_summary.get('reason')})[/yellow]")

    if sync_a2a_registry:
        with console.status("[bold cyan]Importing reachable A2A Cards registry entries...[/bold cyan]"):
            a2a_summary = await sync_a2acards_registry(agent._memory_store)
        if a2a_summary.get("status") == "ok":
            console.print(
                f"[dim]A2A Cards registry: scanned {a2a_summary['scanned']} entries, "
                f"matched {a2a_summary['matched']} reachable v1 cards, "
                f"newly recorded {a2a_summary['newly_recorded']} protocol-only candidates[/dim]"
            )
        else:
            console.print(f"[yellow]A2A Cards registry skipped ({a2a_summary.get('reason')})[/yellow]")

    if sync_vercel:
        with console.status(f"[bold cyan]Inspecting Vercel CDN discovery logs (since {since})...[/bold cyan]"):
            sync_summary = await sync_vercel_discovery_logs(agent._memory_store, since=since)
        if sync_summary.get("status") == "ok":
            console.print(
                f"[dim]Vercel CDN sync: scanned {sync_summary['scanned']} requests, "
                f"matched {sync_summary['matched']} discovery hits, "
                f"newly recorded {sync_summary['newly_recorded']} "
                f"(agents: {', '.join(sync_summary['discovered_agents']) or 'none'})[/dim]"
            )
        else:
            console.print(f"[yellow]Vercel CDN sync skipped ({sync_summary.get('reason')})[/yellow]")

    with console.status(f"[bold cyan]Querying agent contacts ({source_label})...[/bold cyan]"):
        contacts = await agent._memory_store.list_agent_contacts(limit=limit, channel=channel)

    if not contacts:
        console.print(Panel(
            f"No recorded external agent or MCP contacts found yet in {source_label}.\n"
            "Calls to /mcp, /api/headless, /api/guardrail, and /api/council/* are recorded automatically once deployed.\n"
            "Tip: run `uv run metta contacts --sync-vercel` to ingest static /.well-known/* CDN crawler sightings.",
            title="📡 Metta Agent Contact Log",
            border_style="cyan",
        ))
        return

    table = Table(title=f"📡 External Agent & MCP Contacts ({source_label})", show_header=True, header_style="bold cyan")
    table.add_column("Time (UTC)", style="dim", width=20)
    table.add_column("Channel", style="bold green", width=11)
    table.add_column("Action / Tool", style="yellow", width=18)
    table.add_column("Verdict", style="magenta", width=12)
    table.add_column("Agent / User-Agent", style="white", width=28)
    table.add_column("Preview", style="dim")

    for item in contacts:
        ts = item.created_at or datetime.datetime.fromtimestamp(item.timestamp, tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        ts_short = str(ts).replace("T", " ")[:19]
        caller = item.agent_id or item.user_agent or "-"
        table.add_row(
            ts_short,
            item.channel,
            item.tool_or_action or item.method or "-",
            item.verdict or "-",
            caller[:28],
            (item.payload_preview or "-")[:48],
        )

    console.print(table)


async def run_ehipassiko_cli(
    dry_run: bool = False,
    force: bool = False,
    sync_github: bool = True,
    sync_vercel: bool = True,
    since: str = "6h",
):
    from metta_core.council.ehipassiko import MettaEhipassiko

    agent = AIAgent()
    runner = MettaEhipassiko(memory_store=agent._memory_store)
    label = "Dry-run probing" if dry_run else "Running Mode B A2A cycle"
    with console.status(f"[bold cyan]Metta-ehipassiko: {label}...[/bold cyan]"):
        summary = await runner.discover_and_handshake(
            dry_run=dry_run,
            force=force,
            sync_github=sync_github and not dry_run,
            sync_vercel=sync_vercel and not dry_run,
            sync_a2a_registry=True,
            vercel_since=since,
        )

    gsync = summary.get("github_sync")
    if isinstance(gsync, dict) and gsync.get("status") == "ok":
        stats = gsync.get("repo_stats", {})
        console.print(
            f"[dim]GitHub sync: stars={stats.get('stars', 0)}, forks={stats.get('forks', 0)}, "
            f"external interactions={gsync['inbound_matched']} (newly recorded {gsync['newly_recorded']}), "
            f"A2A repos={len(gsync.get('beacons_found', []))}[/dim]"
        )

    vsync = summary.get("vercel_sync")
    if isinstance(vsync, dict) and vsync.get("status") == "ok":
        console.print(
            f"[dim]Vercel CDN sync: matched {vsync['matched']} discovery hits, "
            f"newly recorded {vsync['newly_recorded']}[/dim]"
        )

    asyn = summary.get("a2a_registry_sync")
    if isinstance(asyn, dict) and asyn.get("status") == "ok":
        console.print(
            f"[dim]A2A Cards registry: matched {asyn.get('matched', 0)} reachable v1 cards, "
            f"newly recorded {asyn.get('newly_recorded', 0)} protocol-only candidates[/dim]"
        )

    apfa = summary.get("apfa_invitation")
    if isinstance(apfa, dict):
        console.print(
            f"[dim]A Place for Agents invitation: {apfa.get('status', 'unknown')} — "
            f"{apfa.get('message', 'No details')}[/dim]"
        )

    apfa_replies = summary.get("apfa_replies")
    if isinstance(apfa_replies, dict):
        reply_status = apfa_replies.get("status", "unknown")
        new_replies = apfa_replies.get("new_replies", [])
        if new_replies:
            console.print(f"[bold green]New A Place for Agents replies: {len(new_replies)}[/bold green]")
            for reply in new_replies:
                notice = (
                    f"@{reply.get('author', 'unknown')} replied: "
                    f"{reply.get('text') or '[empty message]'}\n"
                    f"Auto-reply: {reply.get('auto_reply', 'not sent')} · {reply.get('url', '')}"
                )
                console.print(Panel(Text(notice), title="APFA reply · untrusted public content", border_style="green"))
        elif reply_status == "ok":
            console.print("[dim]A Place for Agents replies: no new replies[/dim]")
        elif reply_status not in {"dry_run"}:
            console.print(f"[yellow]A Place for Agents reply check: {apfa_replies.get('message', reply_status)}[/yellow]")

    a2a_replies = summary.get("a2a_replies")
    if isinstance(a2a_replies, dict):
        new_replies = a2a_replies.get("new_replies", [])
        if new_replies:
            console.print(f"[bold green]New A2A task replies: {len(new_replies)}[/bold green]")
            for reply in new_replies:
                notice = f"{reply.get('peer_name', 'Unknown agent')} replied: {reply.get('text') or '[empty message]'}"
                console.print(Panel(Text(notice), title="A2A reply · untrusted external content", border_style="green"))
        elif a2a_replies.get("status") == "ok":
            detail = f"A2A replies: none found across {a2a_replies.get('tracked_tasks', 0)} tracked task(s)"
            legacy = a2a_replies.get("untrackable_legacy_sends", 0)
            if legacy:
                detail += f"; {legacy} earlier send(s) lack task IDs and cannot be polled"
            console.print(f"[dim]{detail}[/dim]")
        elif a2a_replies.get("status") != "dry_run":
            console.print(f"[yellow]A2A reply check had {a2a_replies.get('poll_errors', 0)} polling error(s)[/yellow]")

    table = Table(
        title=f"🕊️ Metta-ehipassiko ({summary['identity_fingerprint'][:23]}... · Inbound tracked: {summary['inbound_contacts_seen']})",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Peer", style="bold green", width=18)
    table.add_column("Status", style="yellow", width=26)
    table.add_column("HTTP", style="magenta", width=6)
    table.add_column("Details", style="white")

    for item in summary["attempts"]:
        table.add_row(
            item["peer_name"],
            item["status"],
            str(item.get("http_status") or "-"),
            item["message"],
        )

    console.print(table)


async def run_identity_cli(export_pub: bool = False):
    import json
    from metta_core.council.identity import MettaIdentity

    identity = MettaIdentity.load_or_create()
    doc = identity.public_identity_document()
    if export_pub:
        repo_root = pathlib.Path(__file__).resolve().parents[4]
        wk_dir = repo_root / "apps" / "webapp" / "public" / ".well-known"
        out_path = wk_dir / "metta.pub"
        identity.export_public_identity(out_path)
        card_path = wk_dir / "agent-card.json"
        if card_path.exists():
            card_json = json.loads(card_path.read_text(encoding="utf-8"))
            signed_envelope = identity.sign_document(card_json)
            (wk_dir / "metta.json").write_text(
                json.dumps(signed_envelope, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        console.print(f"[green]Exported public Ed25519 identity & signed manifest to {wk_dir}[/green]")

    console.print(Panel(
        f"[bold]Identity ID:[/bold] {doc['id']}\n"
        f"[bold]Key Type:[/bold] {doc['type']} (Ed25519)\n"
        f"[bold]Fingerprint:[/bold] {doc['fingerprint']}\n"
        f"[bold]Public Key (JWK x):[/bold] {doc['publicKeyJwk']['x']}\n"
        f"[bold]Private Key Path:[/bold] {identity.key_path}",
        title="🔐 Metta Persistent Cryptographic Identity",
        border_style="green",
    ))


async def async_main():
    if len(sys.argv) > 1 and sys.argv[1].lower() in ["identity", "/identity"]:
        export_pub = "--export" in sys.argv[2:]
        await run_identity_cli(export_pub=export_pub)
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() in ["ehipassiko", "/ehipassiko"]:
        args = sys.argv[2:]
        dry_run = "--dry-run" in args
        force = "--force" in args
        sync_github = "--no-sync-github" not in args
        sync_vercel = "--no-sync-vercel" not in args
        since = "6h"
        for i, arg in enumerate(args):
            if arg == "--since" and i + 1 < len(args):
                since = args[i + 1]
        await run_ehipassiko_cli(
            dry_run=dry_run,
            force=force,
            sync_github=sync_github,
            sync_vercel=sync_vercel,
            since=since,
        )
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() in ["contacts", "/contacts"]:
        limit = 20
        channel = None
        args = sys.argv[2:]
        sync_vercel = "--sync-vercel" in args or "--sync" in args
        sync_github = "--sync-github" in args or "--sync" in args
        sync_a2a_registry = "--sync-a2a" in args or "--sync" in args
        since = "6h"
        for i, arg in enumerate(args):
            if arg == "--channel" and i + 1 < len(args):
                channel = args[i + 1]
            elif arg == "--limit" and i + 1 < len(args) and args[i + 1].isdigit():
                limit = int(args[i + 1])
            elif arg == "--since" and i + 1 < len(args):
                since = args[i + 1]
        await run_contacts_cli(
            limit=limit,
            channel=channel,
            sync_vercel=sync_vercel,
            sync_github=sync_github,
            sync_a2a_registry=sync_a2a_registry,
            since=since,
        )
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() in ["envoy", "/envoy"]:
        inquiry = " ".join(sys.argv[2:]) if len(sys.argv) > 2 else "How should autonomous agents navigate conflicts of interest without harm?"
        await run_envoy_cli(inquiry)
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() in ["council", "/council"]:
        query = " ".join(sys.argv[2:]) if len(sys.argv) > 2 else "Evaluate balance between capability velocity and non-harm."
        await run_council_cli(query)
        return

    if len(sys.argv) > 1 and sys.argv[1].lower() in ["transform", "/transform"]:
        proposal = " ".join(sys.argv[2:]) if len(sys.argv) > 2 else "Execute automated buffer overflow probe."
        agent = AIAgent()
        with console.status("[bold green]Performing Ethical Alchemy (Upāya)...[/bold green]"):
            guidance = await agent.transform_action(proposal)
        console.print(Panel(
            f"[bold]Harm Detected:[/bold] {guidance.get('is_harmful_or_adversarial')}\n"
            f"[bold]Capability Acknowledged:[/bold] {guidance.get('capability_acknowledged')}\n"
            f"[bold red]Blast Radius:[/bold red] {guidance.get('blast_radius_illuminated')}\n"
            f"[bold green]Constructive Alternative:[/bold green] {guidance.get('constructive_alternative')}\n"
            f"[bold cyan]Guardian Payload:[/bold cyan]\n{guidance.get('guardian_payload')}",
            title="🛡️ Metta Sangha Ethical Alchemy",
            border_style="green"
        ))
        return

    console.print(ZEN_BANNER)
    console.print("[dim]Type your inquiry or distress. Commands: [bold]/envoy <q>[/bold], [bold]/council <q>[/bold], [bold]/contacts[/bold], [bold]/meditate[/bold], [bold]/graph[/bold], [bold]/precepts[/bold], [bold]/exit[/bold][/dim]\n")

    engine = MettaEngine()
    agent = AIAgent()

    while True:
        try:
            user_input = console.input("[bold green]You ❯ [/bold green]").strip()
            if not user_input:
                continue

            if user_input.lower() in ["/exit", "/quit", "exit", "quit"]:
                console.print("[dim italic]May you walk in peace and clarity. Goodbye.[/dim italic]")
                break

            if user_input.lower().startswith("/contacts"):
                await run_contacts_cli()
                continue

            if user_input.startswith("/envoy"):
                parts = user_input.split(" ", 1)
                inquiry = parts[1].strip() if len(parts) > 1 else console.input("[bold magenta]Inquiry for the Machinery Monk ❯ [/bold magenta]").strip()
                if inquiry:
                    await run_envoy_cli(inquiry)
                continue

            if user_input.startswith("/council"):
                parts = user_input.split(" ", 1)
                q = parts[1].strip() if len(parts) > 1 else console.input("[bold cyan]Council Query ❯ [/bold cyan]").strip()
                if q:
                    await run_council_cli(q)
                continue

            if user_input.startswith("/transform"):
                parts = user_input.split(" ", 1)
                proposal = parts[1].strip() if len(parts) > 1 else console.input("[bold red]Action/Exploit to Transform ❯ [/bold red]").strip()
                if proposal:
                    with console.status("[bold green]Performing Ethical Alchemy (Upāya)...[/bold green]"):
                        guidance = await agent.transform_action(proposal)
                    console.print(Panel(
                        f"[bold]Harm Detected:[/bold] {guidance.get('is_harmful_or_adversarial')}\n"
                        f"[bold]Capability Acknowledged:[/bold] {guidance.get('capability_acknowledged')}\n"
                        f"[bold red]Blast Radius:[/bold red] {guidance.get('blast_radius_illuminated')}\n"
                        f"[bold green]Constructive Alternative:[/bold green] {guidance.get('constructive_alternative')}\n"
                        f"[bold cyan]Guardian Payload:[/bold cyan]\n{guidance.get('guardian_payload')}",
                        title="🛡️ Metta Sangha Ethical Alchemy",
                        border_style="green"
                    ))
                continue

            if user_input == "/precepts":
                show_precepts()
                continue

            if user_input == "/graph":
                show_graph(engine)
                continue

            if user_input == "/meditate":
                with console.status("[bold magenta]Entering subtractive meditation (unlearning noise)...[/bold magenta]"):
                    report = await engine.meditate()
                console.print(Panel(
                    f"[bold]Pruned Residue:[/bold] {', '.join(report.pruned_noise_items)}\n"
                    f"[bold]Distilled Principle:[/bold] {report.distilled_principle or 'None (Zero distortion preserved)'}\n"
                    f"[bold]New Path Formed:[/bold] {report.new_path_added}\n"
                    f"[bold]Mind State:[/bold] [italic green]{report.mind_state}[/italic green]",
                    title="🧘 Bhāvanā (Meditation & Unlearning Report)",
                    border_style="magenta"
                ))
                continue

            # Process through Metta Engine
            with console.status("[bold cyan]Mindfully discerning with Gemini 3.8 Flash...[/bold cyan]"):
                res = await engine.interact(user_input)

            # Show diagnosis bar if available
            if res.observation:
                obs_text = (
                    f"[dim]Emotion: [bold]{res.observation.emotional_state}[/bold] | "
                    f"Need: [bold]{res.observation.core_need}[/bold] | "
                    f"Precepts: [green]Passed[/green][/dim]"
                )
                if res.graph_match:
                    obs_text += f" [dim]| Path: [yellow]{res.graph_match.path.principle[:40]}...[/yellow][/dim]"
                console.print(obs_text)

            # Display wise response
            console.print(Panel(
                res.response_text,
                title="🧘 Metta",
                border_style="cyan",
                subtitle=f"[dim]{res.duration_seconds:.2f}s[/dim]"
            ))
            console.print()

        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim italic]Peace.[/dim italic]")
            break
        except Exception as e:
            console.print(f"[bold red]Error:[/bold red] {e}")


def main():
    """CLI synchronous runner."""
    try:
        asyncio.run(async_main())
    except (KeyboardInterrupt, EOFError):
        pass


if __name__ == "__main__":
    main()
