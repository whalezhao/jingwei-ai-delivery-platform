import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

process.env.QA_FLOW_INPUTS = JSON.stringify({ USER_ID: '42', TOKEN: 'test-token' });
process.env.QA_BASE_URL = 'http://example.test';
const outputDir = mkdtempSync(join(tmpdir(), 'qa-api-node-'));
process.env.QA_FLOW_OUTPUT = join(outputDir, 'flow.json');

const { createApiNodes } = await import('./api-nodes.ts');
const node = createApiNodes()[0];

function apiContext() {
  const calls = [];
  return {
    calls,
    api: {
      async fetch(url, options) {
        calls.push({ url, options });
        return {
          status: () => 200,
          headers: () => ({ 'content-type': 'application/json' }),
          text: async () => JSON.stringify({ data: { id: 42, name: 'Ada' } }),
        };
      },
    },
  };
}

test('path/header bindings, assertions and capture', async () => {
  const ctx = apiContext();
  const result = await node.execute({
    input: {
      method: 'GET',
      url: '/api/users/{userId}',
      bindings: [
        { target: 'path.userId', source: 'USER_ID' },
        {
          target: 'header.Authorization',
          source: 'TOKEN',
          prefix: 'Bearer ',
        },
      ],
      expect: {
        status: 200,
        body: { 'data.name': 'Ada' },
        jsonpath: { '$.data.id': { equals: 42 } },
      },
      capture: { NAME: '$.data.name' },
    },
    context: ctx,
    signal: new AbortController().signal,
  });

  assert.match(ctx.calls[0].url, /\/api\/users\/42$/);
  assert.equal(ctx.calls[0].options.headers.Authorization, 'Bearer test-token');
  assert.equal(result.data.captures.NAME, 'Ada');
  assert.equal(result.data.request.headers.Authorization, '***');
  assert.equal(
    JSON.parse(readFileSync(process.env.QA_FLOW_OUTPUT, 'utf8')).NAME,
    'Ada',
  );
});

test('body field bindings', async () => {
  const ctx = apiContext();
  await node.execute({
    input: {
      method: 'POST',
      url: '/api/users',
      json: { name: 'Ada' },
      bindings: [{ target: 'body.userId', source: 'USER_ID' }],
      expect: { status: 200 },
    },
    context: ctx,
    signal: new AbortController().signal,
  });
  assert.equal(ctx.calls[0].options.data.userId, '42');
  assert.equal(ctx.calls[0].options.data.name, 'Ada');
});

test('missing binding variable fails loudly', async () => {
  const ctx = apiContext();
  await assert.rejects(
    () =>
      node.execute({
        input: {
          method: 'GET',
          url: '/api/users',
          bindings: [{ target: 'header.X', source: 'MISSING' }],
        },
        context: ctx,
        signal: new AbortController().signal,
      }),
    /MISSING/,
  );
});
