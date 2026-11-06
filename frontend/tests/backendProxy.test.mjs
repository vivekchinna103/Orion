import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import handler from '../api/backend.js';

const originalFetch = globalThis.fetch;
const originalToken = process.env.CHAT_LOCAL_TOKEN;
afterEach(() => {
  globalThis.fetch = originalFetch;
  if (originalToken === undefined) delete process.env.CHAT_LOCAL_TOKEN;
  else process.env.CHAT_LOCAL_TOKEN = originalToken;
});
function reply() {
  return {
    headers: {}, code: null, body: null,
    setHeader(key, value) { this.headers[key] = value; },
    status(code) { this.code = code; return this; },
    json(body) { this.body = body; return this; },
    send(body) { this.body = body; return this; },
  };
}
test('forwards payload, pagination, private-repo header and server token to Render', async () => {
  process.env.CHAT_LOCAL_TOKEN = 'test-token-with-at-least-32-characters';
  globalThis.fetch = async (url, options) => {
    assert.equal(url.pathname, '/api/v1/chats/example/messages');
    assert.equal(url.searchParams.get('limit'), '20');
    assert.equal(url.searchParams.has('route'), false);
    assert.equal(options.headers['X-Local-Chat-Token'], process.env.CHAT_LOCAL_TOKEN);
    assert.equal(options.headers['X-GitHub-Token'], 'private-token');
    assert.equal(options.body, '{"question":"hello"}');
    return new Response('{"ok":true}', { headers: { 'x-request-id': 'trace-id' } });
  };
  const response = reply();
  await handler({
    url: '/api/backend?route=/api/v1/chats/example/messages&limit=20',
    method: 'POST', headers: { 'x-github-token': 'private-token' }, body: { question: 'hello' },
  }, response);
  assert.equal(response.code, 200);
  assert.equal(response.headers['Cache-Control'], 'no-store');
  assert.equal(response.headers['X-Request-ID'], 'trace-id');
});
test('rejects routes outside chat API before contacting upstream', async () => {
  process.env.CHAT_LOCAL_TOKEN = 'test-token-with-at-least-32-characters';
  globalThis.fetch = () => assert.fail('unexpected upstream call');
  const response = reply();
  await handler({ url: '/api/backend?route=https://example.com', method: 'GET', headers: {} }, response);
  assert.equal(response.code, 404);
});
test('preserves upstream errors and returns a safe connection error', async () => {
  process.env.CHAT_LOCAL_TOKEN = 'test-token-with-at-least-32-characters';
  const request = { url: '/api/backend?route=/api/v1/chats', method: 'GET', headers: {} };
  globalThis.fetch = async () => new Response('{"detail":"Invalid local chat token."}', { status: 401 });
  const rejected = reply();
  await handler(request, rejected);
  assert.equal(rejected.code, 401);
  globalThis.fetch = async () => { throw new Error('internal connection details'); };
  const failed = reply();
  await handler(request, failed);
  assert.equal(failed.code, 502);
  assert.equal(JSON.stringify(failed.body).includes('internal connection details'), false);
});
