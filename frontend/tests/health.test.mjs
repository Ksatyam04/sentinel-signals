import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { readHealth } from '../src/health.mjs';

const { paths } = JSON.parse(readFileSync(new URL('../../shared/COMMON_API.yaml', import.meta.url)));

test('requests the shared same-origin health routes and checks their responses', async (t) => {
  const signal = new AbortController().signal;
  const fetch = t.mock.method(globalThis, 'fetch', async (path, options) => {
    const operation = paths[path].get;
    assert.deepEqual(operation.security, []);
    assert.equal(options.cache, 'no-store');
    assert.equal(options.signal, signal);
    const [status] = operation.responses['200'].content['application/json'].schema.properties.status.enum;
    return Response.json({ status });
  });
  assert.equal(await readHealth('live', { signal }), 'ok');
  assert.equal(await readHealth('ready', { signal }), 'ok');
  assert.deepEqual(fetch.mock.calls.map(({ arguments: [url] }) => url), ['/health/live', '/health/ready']);
});

test('reports HTTP 503 as unavailable', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 503 }));
  assert.equal(await readHealth('ready'), 'unavailable');
});

test('rejects an unknown check, unexpected HTTP error and invalid status', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 404 }));
  await assert.rejects(readHealth('constructor'), /Unknown health check/);
  assert.equal(fetch.mock.callCount(), 0);
  await assert.rejects(readHealth('ready'), /Health request failed/);
  fetch.mock.mockImplementation(async () => Response.json({ status: 'running' }));
  await assert.rejects(readHealth('live'), /Unexpected health response/);
});
