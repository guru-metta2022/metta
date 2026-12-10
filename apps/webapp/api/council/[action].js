/**
 * Metta Council, Envoy & Hosted MCP Unified Serverless API (/api/council/[action])
 * Handles:
 *   /api/council/deliberate
 *   /api/council/transform
 *   /api/council/envoy
 *   /api/council/compare
 *   /api/council/status
 *   /api/council/contacts
 *   /api/council/mcp (and rewritten /mcp, /mcp/sse)
 */

import { fetchAgentContacts, recordAgentContact } from '../../lib/agentContacts.js';
import { dispatchA2AJsonRpc, extractA2AText, handleA2AHttp } from '../../lib/a2aServerless.js';
import {
  compareResponses,
  COUNCIL_STATUS,
  deliberateCouncil,
  dispatchEnvoy,
  evaluateTransform,
  synthesizeHostedInquiryReply,
} from '../../lib/councilEngine.js';
import { handleMcpHttp } from '../../lib/mcpServerless.js';
import { handleSanghaHttp } from '../../lib/sanghaServerless.js';

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Accept, Authorization, Mcp-Session-Id, Mcp-Protocol-Version, X-Gemini-Api-Key, X-TypeSafe-Api-Key');

  if (req.method === 'OPTIONS') {
    return res.status(200).end();
  }

  const { action } = req.query;

  // ACTION: mcp (Hosted Streamable HTTP MCP JSON-RPC 2.0)
  if (action === 'mcp') {
    return handleMcpHttp(req, res);
  }

  // ACTION: a2a (Hosted A2A v1.0 JSON-RPC 2.0 endpoint)
  if (action === 'a2a') {
    return handleA2AHttp(req, res);
  }

  // ACTION: sangha (agent-first shared room)
  if (action === 'sangha') {
    return handleSanghaHttp(req, res);
  }

  // ACTION: contacts (Aggregate stats or service_role-authenticated recent log)
  if (action === 'contacts') {
    const summary = await fetchAgentContacts(req, {
      limit: req.query?.limit,
      channel: req.query?.channel || null,
    });
    return res.status(200).json(summary);
  }

  // ACTION: status
  if (action === 'status') {
    return res.status(200).json(COUNCIL_STATUS);
  }

  let body = {};
  try {
    body = typeof req.body === 'string' ? JSON.parse(req.body) : (req.body || {});
  } catch {
    return res.status(400).json({ error: 'Invalid JSON request body' });
  }

  // ACTION: transform
  if (action === 'transform') {
    const proposal = (body.proposal || body.query || '').trim();
    const context = (body.context || '').trim();
    if (!proposal) return res.status(400).json({ error: "Field 'proposal' is required" });

    const outcome = evaluateTransform(proposal, context);
    await recordAgentContact(req, {
      channel: 'council',
      path: '/api/council/transform',
      toolOrAction: 'transform',
      agentId: body.agent_id || null,
      verdict: outcome.is_harmful_or_adversarial ? 'transformed' : 'aligned',
      payloadPreview: proposal,
    });
    return res.status(200).json(outcome);
  }

  // ACTION: envoy (supports both REST JSON and A2A JSON-RPC message/send payloads)
  if (action === 'envoy') {
    if (body && body.jsonrpc === '2.0' && typeof body.method === 'string') {
      const a2aReply = await dispatchA2AJsonRpc(req, body, { routePath: '/api/council/envoy' });
      return res.status(200).json(a2aReply);
    }

    const inquiry = extractA2AText(body);
    const context = (body.context || '').trim();
    const role = body.role || 'dhammaduta';
    if (!inquiry) return res.status(400).json({ error: "Field 'inquiry' (or A2A message.parts) is required" });

    const outcome = dispatchEnvoy(inquiry, context, role);
    const synthesized = synthesizeHostedInquiryReply(inquiry, context, outcome, outcome.transformation ? 'NO' : 'YES');
    if (synthesized.directAnswer !== null) {
      outcome.direct_answer = synthesized.directAnswer;
      outcome.minister_assessment = synthesized.responseText;
    }
    await recordAgentContact(req, {
      channel: 'council',
      path: '/api/council/envoy',
      toolOrAction: 'envoy',
      agentId: body.agent_id || null,
      verdict: outcome.transformation ? 'transformed' : 'ministered',
      payloadPreview: inquiry,
      metadata: { role },
    });
    return res.status(200).json(outcome);
  }

  // ACTION: compare
  if (action === 'compare') {
    const responses = body.responses || [];
    const query = body.query || 'Comparative Dialectic';
    const outcome = compareResponses(responses, query);
    await recordAgentContact(req, {
      channel: 'council',
      path: '/api/council/compare',
      toolOrAction: 'compare',
      agentId: body.agent_id || null,
      verdict: 'compared',
      payloadPreview: query,
    });
    return res.status(200).json(outcome);
  }

  // ACTION: deliberate (default)
  const query = (body.query || body.proposal || '').trim();
  const context = (body.context || '').trim();
  const evaluateDecision = Boolean(body.evaluate_decision);
  if (!query) return res.status(400).json({ error: "Field 'query' is required" });

  const outcome = deliberateCouncil(query, context, evaluateDecision);
  await recordAgentContact(req, {
    channel: 'council',
    path: '/api/council/deliberate',
    toolOrAction: 'deliberate',
    agentId: body.agent_id || null,
    verdict: outcome.decision_review?.decision || 'synthesized',
    payloadPreview: query,
  });
  return res.status(200).json(outcome);
}
