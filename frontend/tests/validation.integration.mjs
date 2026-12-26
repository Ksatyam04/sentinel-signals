import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { chromium } from 'playwright-core';

const origin = 'http://127.0.0.1:8103';
const api = '/api/v1';
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { tenant, profile, otherTenant, otherProfile, folder, password } = JSON.parse(Buffer.concat(chunks));
const base = `${api}/tenants/${tenant}`;
const other = `${api}/tenants/${otherTenant}`;
const ids = {};
let stage = 'launch Chromium';
let browser;

async function csrf(request) {
  const response = await request.get(`${api}/auth/csrf`);
  assert.equal(response.status(), 200);
  return (await response.json()).csrf_token;
}

function headers(token, key = randomUUID()) {
  return { Origin: origin, 'X-CSRF-Token': token, 'Idempotency-Key': key };
}

async function auth(request, email) {
  const response = await request.post(`${api}/auth/login`, {
    data: { email, password }, headers: headers(await csrf(request)),
  });
  assert.equal(response.status(), 200);
  return csrf(request);
}

async function event(page, endpoint, cursor) {
  return page.evaluate(async ({ endpoint, cursor }) => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(endpoint, {
        headers: cursor === null ? {} : { 'Last-Event-ID': String(cursor) },
        signal: controller.signal,
      });
      if (!response.ok) return { status: response.status };
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) return null;
        buffer += decoder.decode(value, { stream: true });
        for (const frame of buffer.split('\n\n').slice(0, -1)) {
          const lines = frame.split('\n');
          const id = lines.find(line => line.startsWith('id: '))?.slice(4);
          if (id !== undefined) return {
            id: Number(id), type: lines.find(line => line.startsWith('event: ')).slice(7),
            data: JSON.parse(lines.find(line => line.startsWith('data: ')).slice(6)),
          };
        }
      }
    } finally {
      window.clearTimeout(timeout);
      controller.abort();
    }
  }, { endpoint, cursor });
}

async function uploadForm(page, name, fixture = name) {
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Datasets' }).click();
  await page.getByLabel('Dataset name').fill(name);
  await page.getByLabel('ZIP archive').setInputFiles(join(folder, `${fixture}.zip`));
  const response = page.waitForResponse(result => result.url().endsWith(`${base}/datasets`)
    && result.request().method() === 'POST');
  await page.getByRole('button', { name: 'Upload and validate' }).click();
  const submitted = await response;
  assert.equal(submitted.status(), 202);
  const receipt = await submitted.json();
  ids[name] = receipt.resource_id;
  await page.waitForURL(`**/datasets/${receipt.resource_id}`);
  return { receipt, key: (await submitted.request().allHeaders())['idempotency-key'] };
}

async function multipart(asset, name, fixture = name) {
  return { asset_id: asset, profile_id: profile, name, format: 'sentinel_long_csv_zip',
    archive: { name: fixture === 'provenance' ? 'uci447-reference.zip' : 'fixture.zip',
      mimeType: 'application/zip', buffer: await readFile(join(folder, `${fixture}.zip`)) } };
}

try {
  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });
  const context = await browser.newContext({ baseURL: origin });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  stage = 'sign in and register the asset in Chromium';
  await page.goto('/assets');
  await page.getByRole('heading', { name: 'Sign in to your workspace' }).waitFor();
  stage = 'submit the synthetic browser sign-in';
  await page.getByLabel('Email').fill('editor@s04.example.com');
  await page.getByLabel('Password').fill(password);
  const signIn = page.waitForResponse(response => response.url().endsWith('/api/v1/auth/login')
    && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  stage = 'receive the synthetic browser sign-in';
  const signedIn = await signIn;
  stage = 'verify the successful browser sign-in (HTTP ' + signedIn.status() + ')';
  assert.equal(signedIn.status(), 200);
  stage = 'register the asset in Chromium';

  await page.getByLabel('Asset identifier').fill('S04-pump');
  await page.getByLabel('Asset name').fill('Synthetic pump');
  await page.getByLabel('Provenance').selectOption('synthetic_demo');
  await page.getByRole('button', { name: 'Create asset' }).click();
  await page.getByRole('heading', { name: 'Synthetic pump' }).waitFor();
  const asset = new URL(page.url()).pathname.split('/').at(-1);
  await page.reload();
  await page.getByRole('heading', { name: 'Synthetic pump' }).waitFor();
  const browserAsset = await (await context.request.get(`${base}/assets/${asset}`)).json();
  assert.equal(browserAsset.profile_id, profile);
  assert.equal(browserAsset.provenance, 'synthetic_demo');

  stage = 'reject client-assigned official reference provenance';
  const claimedReference = await context.request.post(`${base}/assets`, {
    headers: headers(await csrf(context.request)), data: {
      identifier: 's04-reference-claim', name: 'Claimed UCI 447 reference', profile_id: profile,
      provenance: 'reference_uci447',
    },
  });
  assert.equal(claimedReference.status(), 422);
  assert.equal((await claimedReference.json()).code, 'INVALID_INPUT');

  stage = 'authorize uploads before inspecting the request body';
  const token = await csrf(context.request);
  for (const [requestHeaders, status] of [
    [{ Origin: origin, 'Idempotency-Key': 's04-missing-csrf' }, 403],
    [headers('x'.repeat(43), 's04-invalid-csrf'), 403],
    [{ Origin: origin, 'X-CSRF-Token': token }, 400],
  ]) {
    const response = await context.request.post(`${base}/datasets`, {
      headers: requestHeaders, data: 'ordinary non-multipart input',
    });
    assert.equal(response.status(), status);
  }

  stage = 'upload the valid original and restore the queued job on refresh';
  const { receipt, key } = await uploadForm(page, 'valid');
  await page.getByText('Awaiting validation', { exact: true }).waitFor();
  await page.reload();
  await page.getByText('Awaiting validation', { exact: true }).waitFor();
  await page.getByText('API · Streaming', { exact: true }).waitFor();
  const repeated = await context.request.post(`${base}/datasets`, {
    headers: headers(token, key), multipart: await multipart(asset, 'valid'),
  });
  assert.equal(repeated.status(), 202);
  assert.deepEqual(await repeated.json(), receipt);
  const conflict = await context.request.post(`${base}/datasets`, {
    headers: headers(token, key), multipart: await multipart(asset, 'changed', 'valid'),
  });
  assert.equal(conflict.status(), 409);
  const noCsrf = await context.request.post(`${base}/datasets`, {
    headers: { Origin: origin, 'Idempotency-Key': key }, multipart: await multipart(asset, 'valid'),
  });
  assert.equal(noCsrf.status(), 403);
  const invalidCsrf = await context.request.post(`${base}/datasets`, {
    headers: headers('x'.repeat(43), key), multipart: await multipart(asset, 'valid'),
  });
  assert.equal(invalidCsrf.status(), 403);

  stage = 'submit rejected inputs and cancel a separate queued job';
  await uploadForm(page, 'sample');
  for (const name of ['unit', 'rate', 'channel', 'traversal', 'expanded', 'provenance']) {
    const response = await context.request.post(`${base}/datasets`, {
      headers: headers(token), multipart: await multipart(asset, name),
    });
    assert.equal(response.status(), 202);
    ids[name] = (await response.json()).resource_id;
  }
  const cancelled = (await uploadForm(page, 'cancel', 'valid')).receipt;
  await page.getByRole('link', { name: 'Open validation job' }).click();
  await page.getByLabel('Reason').fill('Synthetic cancellation check');
  await page.getByRole('button', { name: 'Request cancellation' }).click();
  await page.getByText('Cancellation requested. Waiting for a worker checkpoint.').waitFor();

  stage = 'enforce viewer and cross-tenant authorization';
  const viewer = await browser.newContext({ baseURL: origin });
  const viewerToken = await auth(viewer.request, 'viewer@s04.example.com');
  assert.equal((await viewer.request.get(`${base}/datasets/${receipt.resource_id}`)).status(), 200);
  assert.equal((await viewer.request.post(`${base}/datasets`, {
    headers: headers(viewerToken, key), multipart: await multipart(asset, 'valid'),
  })).status(), 403);
  await viewer.close();
  const outsider = await browser.newContext({ baseURL: origin });
  const otherToken = await auth(outsider.request, 'owner@s04.example.com');
  const otherAsset = await outsider.request.post(`${other}/assets`, { headers: headers(otherToken), data: {
    identifier: 'other', name: 'Other workspace asset', profile_id: otherProfile,
    provenance: 'synthetic_demo', domain_notes: '',
  } });
  assert.equal(otherAsset.status(), 201);
  for (const suffix of ['/assets', `/assets/${asset}`, '/datasets', `/datasets/${receipt.resource_id}`,
    `/datasets/${receipt.resource_id}/cycles`, `/jobs/${receipt.job_id}`, '/events']) {
    assert.equal((await outsider.request.get(`${base}${suffix}`)).status(), 403);
  }
  assert.deepEqual((await (await outsider.request.get(`${other}/datasets`)).json()).items, []);
  assert.equal((await outsider.request.get(`${other}/datasets/${receipt.resource_id}`)).status(), 404);
  assert.equal((await outsider.request.post(`${other}/datasets`, {
    headers: headers(otherToken), multipart: { ...(await multipart(asset, 'valid')), profile_id: otherProfile },
  })).status(), 404);
  await outsider.close();

  stage = 'disconnect Chromium while the real worker publishes';
  await page.goto(`/datasets/${receipt.resource_id}`);
  await page.getByText('Awaiting validation', { exact: true }).waitFor();
  const pollContext = await browser.newContext({ baseURL: origin, storageState: await context.storageState() });
  await pollContext.route('**/events', route => route.abort());
  const pollPage = await pollContext.newPage();
  await pollPage.goto(`/datasets/${ids.sample}`);
  await pollPage.getByText('API · Polling', { exact: true }).waitFor();
  await pollPage.getByText('Awaiting validation', { exact: true }).waitFor();
  const cursor = await event(page, `${base}/events`, null);
  assert.equal(cursor.type, 'resync_required');
  await writeFile(join(folder, 'observe-reconnect'), '');
  await writeFile(join(folder, 'interrupt-sse'), '');
  await page.getByText('API · Polling', { exact: true }).waitFor();
  await writeFile(join(folder, 'start-worker'), '');
  const workerDeadline = Date.now() + 35000;
  while (!existsSync(join(folder, 'worker-done')) && Date.now() < workerDeadline) await setTimeout(100);
  assert(existsSync(join(folder, 'worker-done')));
  await unlink(join(folder, 'interrupt-sse'));
  await page.getByText('API · Streaming', { exact: true }).waitFor();
  assert.equal(await readFile(join(folder, 'reconnected-cursor'), 'ascii'), String(cursor.id));
  await unlink(join(folder, 'observe-reconnect'));
  await page.getByRole('heading', { name: 'Validation findings' }).waitFor();
  await page.getByText('SYNTHETIC_DATA', { exact: true }).waitFor();
  const labeledDataset = await context.request.get(`${base}/datasets/${receipt.resource_id}`);
  assert.equal(labeledDataset.status(), 200);
  assert.equal((await labeledDataset.json()).archive_file_id, null);
  await page.getByRole('link', { name: 'Download validated archive', exact: true }).waitFor({ state: 'hidden' });
  await page.getByText('Validated native channels (5)').click();
  const channels = page.getByRole('table', { name: 'Validated native channels' });
  assert.deepEqual(await channels.locator('tbody tr').allTextContents(), [
    'PS1bar1006000', 'PS3bar1006000', 'EPS1W1006000', 'FS1l/min10600', 'TS1°C160',
  ]);
  await page.getByText('Cycle records (1)').click();
  await page.getByText('synthetic-1', { exact: true }).waitFor();
  const replayed = await event(page, `${base}/events`, cursor.id);
  assert(replayed.id > cursor.id);
  assert.equal(replayed.type, 'job.updated');
  assert.equal(replayed.data.dataset_id, receipt.resource_id);
  const resync = await event(page, `${base}/events`, 2000000000);
  assert.equal(resync.type, 'resync_required');
  assert.equal(resync.data.reason, 'cursor_unavailable');

  stage = 'restore rejected and cancelled state with streaming blocked';
  await pollPage.getByText('INVALID_SAMPLE_VALUE', { exact: true }).first().waitFor();
  await pollPage.getByText('Quarantined', { exact: true }).waitFor();
  assert.equal(await pollPage.getByText('Validated native channels', { exact: false }).count(), 0);
  await pollPage.getByText('Cycle records (1)').click();
  await pollPage.getByText('synthetic-1', { exact: true }).last().waitFor();
  await pollPage.reload();
  await pollPage.getByText('Quarantined', { exact: true }).waitFor();
  await pollPage.getByRole('heading', { name: 'Validation findings' }).waitFor();
  await pollPage.getByText('INVALID_SAMPLE_VALUE', { exact: true }).first().waitFor();
  stage = 'show the persisted reference provenance rejection';
  await pollPage.goto(`/datasets/${ids.provenance}`);
  await pollPage.getByText('INVALID_PROVENANCE', { exact: true }).first().waitFor();
  assert.equal(await pollPage.getByRole('link', { name: 'Download validated archive', exact: true }).count(), 0);
  stage = 'inspect the persisted validation report across desktop, tablet and mobile';
  await page.reload();
  await page.getByText('SYNTHETIC_DATA', { exact: true }).waitFor();
  await page.getByText('Validated native channels (5)').click();
  await mkdir('logs', { recursive: true });
  const screenshots = await mkdtemp(join('logs', 's04-browser-'));
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024], [390, 844]]) {
    await page.setViewportSize({ width, height });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await page.screenshot({ path: join(screenshots, `valid-${width}x${height}.png`), fullPage: true });
  }
  await pollPage.setViewportSize({ width: 390, height: 844 });
  assert(await pollPage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  await pollPage.screenshot({ path: join(screenshots, 'reference-claim-rejected-390x844.png'), fullPage: true });
  await pollPage.goto(`/datasets/${ids.sample}`);
  await pollPage.getByText('INVALID_SAMPLE_VALUE', { exact: true }).first().waitFor();
  await pollPage.screenshot({ path: join(screenshots, 'quarantined-390x844.png'), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 720 });
  await pollContext.close();
  stage = 'verify cancellation and revoke the browser session';
  await page.goto(`/jobs/${cancelled.job_id}`);
  await page.getByText('Validation cancelled', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await page.getByRole('heading', { name: 'Sign in to your workspace' }).waitFor();
  await writeFile(join(folder, 'results.json'), JSON.stringify(ids));
  console.log(`S04 Chromium ${browser.version()} verified asset creation, ZIP upload, queued refresh, automatic SSE replay, fallback reads and quarantine.`);
} catch (error) {
  // Never print Playwright's call log, request contents or session details.
  console.error(`S04 browser failed at ${stage} (${error.constructor.name}).`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
