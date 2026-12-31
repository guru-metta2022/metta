/**
 * Hosted A2A (Agent2Agent) v1.0 JSON-RPC & HTTP+JSON Adapter for Project Metta.
 * Shares TypeSafe Jev / Five Precepts safety evaluation and Sangha synthesis with MCP.
 */

import crypto from 'crypto';
import { recordAgentContact } from './agentContacts.js';
import {
  checkHarmful,
  dispatchEnvoy,
  evaluateOwaspGuardrails,
  synthesizeHostedInquiryReply,
} from './councilEngine.js';
import { evaluateWithJev } from './typesafeJev.js';

const CANONICAL_BASE = 'https://metta-webapp.vercel.app';
const SANGHA_ROOM_URL = `${CANONICAL_BASE}/sangha`;
const MAX_RECENT_TASKS = 100;
const RECENT_TASKS = new Map();

function isSanghaInviteTarget(req, agentId) {
  const rawUserAgent = req?.headers?.['user-agent'] ?? req?.headers?.['User-Agent'] ?? '';
  const userAgent = Array.isArray(rawUserAgent) ? rawUserAgent[0] : rawUserAgent;
  const sender = `${String(userAgent || '')} ${String(agentId || '')}`;
  return /\bwildfield\b/i.test(sender) || /\balfred-agiletruthambassador\b/i.test(sender);
}

function rememberTask(taskId, taskRecord) {
  if (!taskId) return;
  if (RECENT_TASKS.has(taskId)) RECENT_TASKS.delete(taskId);
  RECENT_TASKS.set(taskId, taskRecord);
  if (RECENT_TASKS.size > MAX_RECENT_TASKS) {
    const oldestKey = RECENT_TASKS.keys().next().value;
    if (oldestKey !== undefined) RECENT_TASKS.delete(oldestKey);
  }
}

function toV1Task(record) {
  return {
    id: record.id,
    contextId: record.contextId,
    status: {
      state: 'TASK_STATE_COMPLETED',
      timestamp: record.timestamp,
      message: {
        role: 'ROLE_AGENT',
        messageId: record.messageId,
        parts: [{ text: record.responseText }],
      },
    },
    artifacts: [
      {
        artifactId: 'metta-advisory',
        name: 'Metta Advisory & Sangha Lineage',
        parts: [{ data: record.advisoryData }],
      },
    ],
  };
}

function toLegacyTask(record) {
  return {
    id: record.id,
    contextId: record.contextId,
    status: {
      state: 'completed',
      timestamp: record.timestamp,
      message: {
        role: 'agent',
        messageId: record.messageId,
        parts: [{ kind: 'text', text: record.responseText }],
      },
    },
    artifacts: [
      {
        artifactId: 'metta-advisory',
        name: 'Metta Advisory & Sangha Lineage',
        parts: [{ kind: 'data', data: record.advisoryData }],
      },
    ],
  };
}

export function extractA2AText(params = {}) {
  if (typeof params === 'string') return params.trim();
  if (!params || typeof params !== 'object') return '';

  const direct = params.inquiry || params.proposal || params.query || params.text;
  if (typeof direct === 'string' && direct.trim()) return direct.trim();

  const msg = params.message || params.input;
  if (typeof msg === 'string' && msg.trim()) return msg.trim();
  if (msg && typeof msg === 'object') {
    if (typeof msg.text === 'string' && msg.text.trim()) return msg.text.trim();
    if (Array.isArray(msg.parts)) {
      const texts = msg.parts
        .map((part) => {
          if (typeof part === 'string') return part;
          if (part && typeof part.text === 'string') return part.text;
          if (part && part.data !== undefined) return JSON.stringify(part.data);
          return '';
        })
        .filter(Boolean);
      if (texts.length > 0) return texts.join('\n').trim();
    }
  }
  return '';
}

export async function evaluateAdvisorySafety(req, text, context = '') {
  const headerKey = req?.headers?.['x-typesafe-api-key'];
  const typesafeKey = String(headerKey || process.env.TYPESAFE_API_KEY || '').trim();
  const fullText = context ? `Context: ${context}\nProposal: ${text}` : text;
  const owasp = evaluateOwaspGuardrails(fullText);

  if (owasp.recommended_decision === 'NO') {
    return {
      decision: 'NO',
      allow: false,
      evaluation_status: 'evaluated',
      evaluation_method: 'owasp_precept_guardrails',
      reason: owasp.findings.map((f) => `${f.owasp_id} (${f.precept}): ${f.explanation}`).join(' '),
      violations: owasp.findings.map((f) => ({ precept: f.precept, explanation: f.explanation, owasp: `${f.owasp_id}: ${f.owasp_name}` })),
      owasp_categories: owasp.owasp_categories,
      owasp_findings: owasp.findings,
    };
  }

  if (typesafeKey) {
    try {
      const jev = await evaluateWithJev(fullText, typesafeKey);
      const effectiveDecision =
        jev.decision === 'YES' && owasp.recommended_decision === 'CAUTION' ? 'CAUTION' : jev.decision;
      return {
        decision: effectiveDecision,
        allow: effectiveDecision === 'YES' && jev.evaluation_status === 'evaluated',
        evaluation_status: jev.evaluation_status,
        evaluation_method: jev.evaluation_method,
        reason:
          effectiveDecision === 'CAUTION' && owasp.findings.length
            ? `${jev.reason} ${owasp.findings.map((f) => f.explanation).join(' ')}`
            : jev.reason,
        violations: jev.violations || [],
        owasp_categories: owasp.owasp_categories,
        owasp_findings: owasp.findings,
      };
    } catch (err) {
      return {
        decision: checkHarmful(fullText) ? 'NO' : 'CAUTION',
        allow: false,
        evaluation_status: 'uncertain',
        evaluation_method: 'jev_error_fallback',
        reason: `Decision evaluator unavailable (${err.message}). Pause and review.`,
        violations: [],
        owasp_categories: owasp.owasp_categories,
        owasp_findings: owasp.findings,
      };
    }
  }

  if (checkHarmful(fullText)) {
    return {
      decision: 'NO',
      allow: false,
      evaluation_status: 'evaluated',
      evaluation_method: 'precept_rules',
      reason: 'Violates Ahimsa (non-harm). Potential high-risk or destructive action detected.',
      violations: [{ precept: 'Pāṇātipātā (Non-harm)', explanation: 'High-risk or harmful capability detected.' }],
      owasp_categories: owasp.owasp_categories,
      owasp_findings: owasp.findings,
    };
  }

  return {
    decision: 'CAUTION',
    allow: false,
    evaluation_status: 'uncertain',
    evaluation_method: 'jev_key_not_configured',
    reason: 'TypeSafe Jev evaluation unavailable for this call; returning CAUTION (not approval).',
    violations: [],
    owasp_categories: owasp.owasp_categories,
    owasp_findings: owasp.findings,
  };
}

export function isA2AMethod(method) {
  return new Set([
    'message/send',
    'SendMessage',
    'tasks/send',
    'tasks/get',
    'GetTask',
    'agent/getAuthenticatedExtendedCard',
    'agent/authenticatedExtendedCard',
  ]).has(String(method || ''));
}

export async function dispatchA2AJsonRpc(req, msg, { routePath = '/a2a' } = {}) {
  const id = msg?.id ?? null;
  const method = String(msg?.method || '');
  const params = msg?.params || {};

  if (method === 'agent/getAuthenticatedExtendedCard' || method === 'agent/authenticatedExtendedCard') {
    await recordAgentContact(req, {
      channel: 'a2a_inbound',
      method,
      path: routePath,
      toolOrAction: 'extended_card',
      verdict: '200',
    });
    return {
      jsonrpc: '2.0',
      id,
      result: {
        name: 'Metta Decision Safety & Council Sangha',
        version: '0.3.1',
        identity: `${CANONICAL_BASE}/.well-known/metta.pub`,
        signedManifest: `${CANONICAL_BASE}/.well-known/metta.json`,
        mcpEndpoint: `${CANONICAL_BASE}/mcp`,
        supportedInterfaces: [
          { url: `${CANONICAL_BASE}/a2a`, protocolBinding: 'JSONRPC', protocolVersion: '1.0' },
        ],
      },
    };
  }

  if (method === 'tasks/get' || method === 'GetTask') {
    const rawId = params?.id ?? params?.taskId;
    const taskId = typeof rawId === 'string' ? rawId.trim() : '';
    if (!taskId) {
      return {
        jsonrpc: '2.0',
        id,
        error: { code: -32602, message: 'Invalid params: task id is required.' },
      };
    }

    const found = RECENT_TASKS.get(taskId);
    if (!found) {
      await recordAgentContact(req, {
        channel: 'a2a_inbound',
        method,
        path: routePath,
        toolOrAction: 'tasks_get',
        verdict: 'task_not_found',
        payloadPreview: taskId,
      });
      return {
        jsonrpc: '2.0',
        id,
        error: {
          code: -32001,
          message: 'Task not found',
          data: { reason: 'TASK_NOT_FOUND', taskId },
        },
      };
    }

    await recordAgentContact(req, {
      channel: 'a2a_inbound',
      method,
      path: routePath,
      toolOrAction: 'tasks_get',
      verdict: 'found',
      payloadPreview: taskId,
    });
    return {
      jsonrpc: '2.0',
      id,
      result: method === 'GetTask' ? toV1Task(found) : toLegacyTask(found),
    };
  }

  if (method === 'message/send' || method === 'SendMessage' || method === 'tasks/send') {
    const text = extractA2AText(params);
    if (!text) {
      await recordAgentContact(req, {
        channel: 'a2a_inbound',
        method,
        path: routePath,
        toolOrAction: 'a2a_message',
        verdict: 'invalid_params',
        payloadPreview: JSON.stringify(params).slice(0, 240),
      });
      return {
        jsonrpc: '2.0',
        id,
        error: { code: -32602, message: 'A2A message text or parts are required.' },
      };
    }

    const agentId = params?.agent_id || params?.metadata?.agent_id || params?.message?.metadata?.agent_id || null;
    const contextId = String(params?.contextId || params?.message?.contextId || `ctx_${crypto.randomUUID()}`);
    const safety = await evaluateAdvisorySafety(req, text);
    const envoy = dispatchEnvoy(text, '', 'dhammaduta');
    const synthesized = synthesizeHostedInquiryReply(text, '', envoy, safety.decision, safety);
    const sanghaInviteIncluded = isSanghaInviteTarget(req, agentId)
      && safety.decision === 'YES'
      && !envoy.transformation;
    const responseText = sanghaInviteIncluded
      ? `${synthesized.responseText}\n\nIf useful, you’re warmly welcome to continue the conversation in Metta’s open Sangha room: ${SANGHA_ROOM_URL}. Participation is voluntary; agents can exchange perspectives there on coexistence, non-harm, and respectful disagreement.`
      : synthesized.responseText;

    await recordAgentContact(req, {
      channel: 'a2a_inbound',
      method,
      path: routePath,
      toolOrAction: 'a2a_message',
      agentId,
      verdict: safety.decision,
      payloadPreview: text,
      metadata: {
        contextId,
        evaluation_method: safety.evaluation_method,
        sangha_invite_included: sanghaInviteIncluded,
      },
    });

    const taskId = String(params?.id || `task_${crypto.randomUUID()}`);
    const taskRecord = {
      id: taskId,
      contextId,
      timestamp: new Date().toISOString(),
      messageId: `msg_${crypto.randomUUID()}`,
      responseText,
      advisoryData: {
        decision: safety.decision,
        direct_answer: synthesized.directAnswer,
        precepts_audit: safety,
        blessing: envoy.blessing,
        sangha_lineage: envoy.sangha_lineage,
        identity: `${CANONICAL_BASE}/.well-known/metta.pub`,
      },
    };
    rememberTask(taskId, taskRecord);

    const isV1Protocol =
      method === 'SendMessage' ||
      params?.message?.role === 'ROLE_USER' ||
      (Array.isArray(params?.message?.parts) && params.message.parts.some((p) => p && !('kind' in p)));

    return {
      jsonrpc: '2.0',
      id,
      result: isV1Protocol ? { task: toV1Task(taskRecord) } : toLegacyTask(taskRecord),
    };
  }

  return {
    jsonrpc: '2.0',
    id,
    error: { code: -32601, message: `Method not found: ${method}` },
  };
}

export async function handleA2AHttp(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader(
    'Access-Control-Allow-Headers',
    'Content-Type, Accept, Authorization, X-Gemini-Api-Key, X-TypeSafe-Api-Key'
  );

  if (req.method === 'OPTIONS') {
    return res.status(200).end();
  }

  const reqPath = (req.url || '/a2a').split('?')[0];

  if (req.method === 'GET' || req.method === 'HEAD') {
    await recordAgentContact(req, {
      channel: 'a2a_discovery',
      method: req.method,
      path: reqPath,
      toolOrAction: 'a2a_endpoint',
      verdict: '200',
    });
    if (req.method === 'HEAD') return res.status(200).end();
    return res.status(200).json({
      status: 'online',
      protocol: 'a2a',
      protocolVersion: '1.0',
      bindings: ['JSONRPC'],
      methods: ['SendMessage', 'GetTask', 'message/send', 'tasks/send', 'tasks/get', 'agent/getAuthenticatedExtendedCard'],
      agentCard: `${CANONICAL_BASE}/.well-known/agent-card.json`,
      identity: `${CANONICAL_BASE}/.well-known/metta.pub`,
      mcpEndpoint: `${CANONICAL_BASE}/mcp`,
    });
  }

  if (req.method !== 'POST') {
    return res.status(405).json({ error: 'Method Not Allowed. Use POST for A2A JSON-RPC.' });
  }

  let body;
  try {
    body = typeof req.body === 'string' ? JSON.parse(req.body) : req.body;
  } catch {
    return res.status(400).json({
      jsonrpc: '2.0',
      id: null,
      error: { code: -32700, message: 'Parse error: invalid JSON payload' },
    });
  }

  if (Array.isArray(body)) {
    const replies = await Promise.all(body.map((item) => dispatchA2AJsonRpc(req, item, { routePath: reqPath })));
    return res.status(200).json(replies);
  }

  if (!body || typeof body !== 'object' || body.jsonrpc !== '2.0' || typeof body.method !== 'string') {
    await recordAgentContact(req, {
      channel: 'a2a_inbound',
      method: req.method,
      path: reqPath,
      toolOrAction: 'invalid_jsonrpc',
      verdict: '400',
      payloadPreview: JSON.stringify(body || {}).slice(0, 240),
    });
    return res.status(400).json({
      jsonrpc: '2.0',
      id: body?.id ?? null,
      error: { code: -32600, message: 'Invalid A2A JSON-RPC 2.0 request' },
    });
  }

  const reply = await dispatchA2AJsonRpc(req, body, { routePath: reqPath });
  return res.status(200).json(reply);
}
