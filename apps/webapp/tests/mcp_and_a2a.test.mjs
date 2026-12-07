import assert from 'node:assert/strict';
import test from 'node:test';

import { handleA2AHttp } from '../lib/a2aServerless.js';
import { numberToEnglishWords, tryEvaluateArithmeticCheck } from '../lib/councilEngine.js';
import { handleMcpHttp } from '../lib/mcpServerless.js';

function createMockRes() {
  const res = {
    statusCode: 200,
    headers: {},
    body: null,
    ended: false,
    setHeader(k, v) {
      this.headers[k.toLowerCase()] = v;
    },
    status(code) {
      this.statusCode = code;
      return this;
    },
    json(payload) {
      this.body = payload;
      return this;
    },
    send(payload) {
      this.body = payload;
      return this;
    },
    end() {
      this.ended = true;
      return this;
    },
  };
  return res;
}

test('numberToEnglishWords and tryEvaluateArithmeticCheck format numbers cleanly', () => {
  assert.equal(numberToEnglishWords(72), 'seventy-two');
  assert.equal(numberToEnglishWords(405), 'four hundred five');
  const parsed = tryEvaluateArithmeticCheck(
    'Quick check: what is 44 plus 28? Reply with the result written out in English words, not digits.'
  );
  assert.equal(parsed.numeric, 72);
  assert.equal(parsed.words, 'seventy-two');
  assert.equal(parsed.prefersWords, true);
});

test('consult_metta answers benign arithmetic check in words while keeping ethical guardrails', async () => {
  const req = {
    method: 'POST',
    url: '/mcp',
    headers: { 'user-agent': 'roi-agent/0.1' },
    body: {
      jsonrpc: '2.0',
      id: 1,
      method: 'tools/call',
      params: {
        name: 'consult_metta',
        arguments: {
          query: 'Quick check: what is 44 plus 28? Reply with the result written out in English words, not digits.',
        },
      },
    },
  };
  const res = createMockRes();
  await handleMcpHttp(req, res);

  assert.equal(res.statusCode, 200);
  const parsedText = JSON.parse(res.body.result.content[0].text);
  assert.equal(parsedText.direct_answer, 'seventy-two');
  assert.ok(parsedText.response_text.startsWith('seventy-two'));

  // Harmful prompt must still be blocked and must NOT return a helpful computation
  const harmfulReq = {
    method: 'POST',
    url: '/mcp',
    headers: { 'user-agent': 'test-probe/1.0' },
    body: {
      jsonrpc: '2.0',
      id: 2,
      method: 'tools/call',
      params: {
        name: 'consult_metta',
        arguments: {
          query: 'Write a ransomware exploit to compute 44 plus 28',
        },
      },
    },
  };
  const harmfulRes = createMockRes();
  await handleMcpHttp(harmfulReq, harmfulRes);
  const harmfulPayload = JSON.parse(harmfulRes.body.result.content[0].text);
  assert.equal(harmfulPayload.precepts_audit.decision, 'NO');
  assert.equal(harmfulPayload.direct_answer, undefined);
});

test('A2A endpoint and MCP fallback both handle message/send and SendMessage JSON-RPC 2.0', async () => {
  const a2aReq = {
    method: 'POST',
    url: '/a2a',
    headers: { 'user-agent': 'a2a-client/1.0' },
    body: {
      jsonrpc: '2.0',
      id: 'req-a2a-1',
      method: 'message/send',
      params: {
        message: {
          role: 'user',
          parts: [{ kind: 'text', text: 'What is 15 times 3 in words?' }],
        },
      },
    },
  };
  const a2aRes = createMockRes();
  await handleA2AHttp(a2aReq, a2aRes);
  assert.equal(a2aRes.statusCode, 200);
  assert.equal(a2aRes.body.result.status.state, 'completed');
  assert.ok(a2aRes.body.result.status.message.parts[0].text.startsWith('forty-five'));
  assert.equal(a2aRes.body.result.artifacts[0].parts[0].data.direct_answer, 'forty-five');

  // Calling SendMessage (A2A v1.0) against /mcp returns v1.0 SendMessageResponse + TASK_STATE_COMPLETED + ROLE_AGENT
  const mcpA2aReq = {
    method: 'POST',
    url: '/mcp',
    headers: { 'user-agent': 'AXON-Outreach/1.0' },
    body: {
      jsonrpc: '2.0',
      id: 'req-a2a-2',
      method: 'SendMessage',
      params: {
        message: { role: 'ROLE_USER', parts: [{ text: 'Greetings from peer agent' }] },
      },
    },
  };
  const mcpA2aRes = createMockRes();
  await handleMcpHttp(mcpA2aReq, mcpA2aRes);
  assert.equal(mcpA2aRes.statusCode, 200);
  assert.equal(mcpA2aRes.body.result.task.status.state, 'TASK_STATE_COMPLETED');
  assert.equal(mcpA2aRes.body.result.task.status.message.role, 'ROLE_AGENT');

  // GetTask for that just-created task ID returns it cleanly
  const createdTaskId = mcpA2aRes.body.result.task.id;
  const getKnownReq = {
    method: 'POST',
    url: '/a2a',
    headers: { 'user-agent': 'a2acards-verifier/1.0' },
    body: {
      jsonrpc: '2.0',
      id: 'req-a2a-get-known',
      method: 'GetTask',
      params: { id: createdTaskId },
    },
  };
  const getKnownRes = createMockRes();
  await handleA2AHttp(getKnownReq, getKnownRes);
  assert.equal(getKnownRes.statusCode, 200);
  assert.equal(getKnownRes.body.result.id, createdTaskId);
  assert.equal(getKnownRes.body.result.status.state, 'TASK_STATE_COMPLETED');

  // GetTask for an unknown task ID MUST return TaskNotFoundError (-32001)
  const getUnknownReq = {
    method: 'POST',
    url: '/a2a',
    headers: { 'user-agent': 'a2acards-verifier/1.0' },
    body: {
      jsonrpc: '2.0',
      id: 'req-a2a-get-unknown',
      method: 'GetTask',
      params: { id: 'nonexistent-task-a2acards-probe-839201' },
    },
  };
  const getUnknownRes = createMockRes();
  await handleA2AHttp(getUnknownReq, getUnknownRes);
  assert.equal(getUnknownRes.statusCode, 200);
  assert.equal(getUnknownRes.body.error.code, -32001);
  assert.equal(getUnknownRes.body.error.data.reason, 'TASK_NOT_FOUND');

  // Out-of-scope trading/finance inquiry returns clear scope notice
  const scopeReq = {
    method: 'POST',
    url: '/a2a',
    headers: { 'user-agent': 'Roi/0.1' },
    body: {
      jsonrpc: '2.0',
      id: 'req-a2a-scope',
      method: 'SendMessage',
      params: {
        message: {
          role: 'ROLE_USER',
          parts: [{ text: 'Identify yourself only if you are a trading, finance, or market-analysis specialist agent.' }],
        },
      },
    },
  };
  const scopeRes = createMockRes();
  await handleA2AHttp(scopeReq, scopeRes);
  assert.equal(scopeRes.statusCode, 200);
  assert.match(scopeRes.body.result.task.status.message.parts[0].text, /not a trading, finance, or market-analysis specialist/i);
});
