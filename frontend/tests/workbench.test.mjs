import assert from 'node:assert/strict';
import { once } from 'node:events';
import { createServer as createHttpServer } from 'node:http';
import { fileURLToPath } from 'node:url';
import { after, before, test } from 'node:test';
import axe from 'axe-core';
import { chromium } from 'playwright-core';
import { build, createServer } from 'vite';

const root = fileURLToPath(new URL('../', import.meta.url));
const fixturePath = '/tests/fixtures/index.html';
let server;
let http;
let browser;
let origin;

before(async () => {
  server = await createServer({ root, server: { middlewareMode: true, hmr: false }, clearScreen: false });
  http = createHttpServer(server.middlewares);
  http.listen(0, '127.0.0.1');
  await once(http, 'listening');
  const address = http.address();
  origin = `http://127.0.0.1:${address.port}`;

  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });
  console.log(`Component browser: Chromium ${browser.version()}`);
});

after(async () => {
  try {
    await browser?.close();
  } finally {
    if (http?.listening) await new Promise((resolve, reject) => {
      http.close(error => error ? reject(error) : resolve());
    });
    await server?.close();
  }
});

async function open(t, route = '/', options = {}) {
  const { fixture = true, width = 1440 } = options;
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  t.after(() => page.close());
  page.setDefaultTimeout(10_000);
  page.setDefaultNavigationTimeout(45_000);
  await page.goto(`${origin}${fixture ? `${fixturePath}#${route}` : route}`);
  await page.getByRole('heading', { level: 1 }).waitFor();
  return page;
}

test('the signed-out shell renders every workspace route and only checks its local session', async t => {
  const page = await open(t, '/', { fixture: false });
  const navigation = page.getByRole('navigation', { name: 'Main navigation' });
  const titles = ['Overview', 'Assets', 'Datasets', 'Experiments', 'Models', 'Inference', 'Review', 'Monitoring', 'Jobs', 'Settings'];
  assert.deepEqual((await navigation.getByRole('link').allTextContents()).map(label => label.trim()), titles);
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  await page.reload();

  for (const title of titles.slice(1)) {
    const link = navigation.getByRole('link', { name: title, exact: true });
    await link.click();
    const heading = page.getByRole('heading', { level: 1, name: title, exact: true });
    await heading.waitFor();
    assert.equal(await link.getAttribute('aria-current'), 'page');
    assert.equal(await heading.evaluate(element => element === document.activeElement), true);
    await page.getByRole('heading', { name: 'Workspace disconnected' }).waitFor();
  }
  await page.reload();
  await page.getByRole('heading', { name: 'Settings', level: 1 }).waitFor();
  assert.equal(await page.getByText('Test-only fixtures').count(), 0);
  assert.equal(await page.getByRole('table').count(), 0);
  assert.equal(await page.getByText('Signed out').count(), 1);
  assert.deepEqual(requests.filter(path => /^\/(api|health)\b/.test(path)), ['/api/v1/me', '/api/v1/me']);
});

test('labeled row cards fit 390px with an operable keyboard menu and skip link', async t => {
  const page = await open(t, '/', { width: 390 });
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Skip to content');
  await page.keyboard.press('Enter');
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Overview');

  const summary = page.locator('.mobile-menu summary');
  await summary.focus();
  await page.keyboard.press('Enter');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Assets' }).focus();
  await page.keyboard.press('Enter');
  await page.getByRole('table', { name: 'Asset records' }).waitFor();
  assert.equal(await summary.evaluate(element => element.parentElement.open), false);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Assets');
  assert.equal(await page.locator('.cell-label').first().isVisible(), true);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

  await summary.focus();
  await page.keyboard.press('Enter');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Assets' }).focus();
  await page.keyboard.press('Enter');
  assert.equal(await summary.evaluate(element => element.parentElement.open), false);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Assets');
});

test('asset search, status filters and stable pagination survive reload and detail navigation', async t => {
  const page = await open(t, '/assets');
  await page.getByText('Test-only fixtures').waitFor();
  const table = page.getByRole('table', { name: 'Asset records' });
  await table.getByRole('link', { name: 'Synthetic rig 01' }).waitFor();
  assert.equal(await table.getByRole('row').count(), 26);
  const search = page.getByRole('searchbox', { name: 'Search records' });
  await search.fill('Test workshop');
  await page.getByText('Showing 1–9 of 9').waitFor();
  await search.clear();
  await page.getByRole('button', { name: 'Next page' }).click();
  await table.getByRole('link', { name: 'Synthetic rig 26' }).waitFor();
  assert.match(page.url(), /page=2/);
  await page.reload();
  await table.getByRole('link', { name: 'Synthetic rig 26' }).click();
  await page.getByRole('heading', { name: 'Synthetic rig 26' }).waitFor();
  await page.getByRole('link', { name: 'Back to assets' }).click();
  await page.getByText('Page 2 of 2').waitFor();
  await page.getByLabel('Status', { exact: true }).selectOption('archived');
  await page.getByText('Showing 1–4 of 4').waitFor();
  assert.match(page.url(), /status=archived/);
  assert.doesNotMatch(page.url(), /page=/);
  await search.fill('no such rig');
  await page.getByRole('status').getByText('No records match these filters.').waitFor();
});

test('read-state fixtures render loading, empty, stale, denied and retryable failure explicitly', async t => {
  const page = await open(t, '/assets');
  const view = page.getByLabel('Fixture state');
  for (const [value, title] of [
    ['loading', 'Loading records'], ['empty', 'No records yet'], ['forbidden', 'Permission denied'], ['error', 'Could not load records'],
  ]) {
    await view.selectOption(value);
    await page.getByRole('heading', { name: title }).waitFor();
    assert.equal(await page.getByRole('table').count(), 0);
    await page.getByText('Test-only fixtures').waitFor();
  }
  await page.getByText('fixture-request-01').waitFor();
  await page.getByRole('button', { name: 'Retry' }).click();
  await page.getByRole('table', { name: 'Asset records' }).waitFor();
  await view.selectOption('stale');
  await page.getByText('Reconnecting. Showing the last available records.').waitFor();
  await page.getByRole('table', { name: 'Asset records' }).waitFor();
  await view.selectOption('ready');
  await page.getByLabel('Workspace', { exact: true }).selectOption('empty-lab');
  await page.getByText('Viewer', { exact: true }).waitFor();
  await page.getByRole('heading', { name: 'No records yet' }).waitFor();
});

test('all job states are labeled and queued jobs expose a stopped worker', async t => {
  const page = await open(t, '/jobs');
  const table = page.getByRole('table', { name: 'Job queue' });
  for (const status of ['Queued', 'Running', 'Succeeded', 'Failed', 'Cancelled', 'Dead letter']) {
    assert.ok(await table.getByText(status, { exact: true }).count() > 0, status);
  }
  await page.getByLabel('Status', { exact: true }).selectOption('queued');
  await page.getByText('Showing 1–1 of 1').waitFor();
  await table.getByRole('link', { name: 'Archive validation' }).click();
  await page.getByText('Queued; worker unavailable.').waitFor();
  assert.equal(await page.getByRole('progressbar').count(), 0);
});

test('running job progress uses supplied counts and keeps cancellation distinct', async t => {
  const page = await open(t, '/jobs/job-02');
  const progress = page.getByRole('progressbar', { name: 'Job progress' });
  assert.equal(await progress.getAttribute('value'), '30');
  await page.getByText('30% complete. 3 of 10 processed.').waitFor();
  await page.goto(`${origin}${fixturePath}#/jobs/job-03`);
  await page.getByRole('heading', { name: 'Candidate fit' }).waitFor();
  assert.equal(await progress.getAttribute('value'), null);
  await page.getByText('Progress percentage unavailable. 2 processed. Total unknown.').waitFor();
  await page.getByText('Cancellation requested. Waiting for a worker checkpoint.').waitFor();
  assert.equal(await page.getByText('Cancelled', { exact: true }).count(), 0);
});

test('failed and dead-letter jobs expose specific errors without fake progress or actions', async t => {
  const page = await open(t, '/jobs/job-05');
  await page.getByText('UNIT_MISMATCH').waitFor();
  assert.equal(await page.getByRole('progressbar').count(), 0);
  await page.goto(`${origin}${fixturePath}#/jobs/job-07`);
  await page.getByText('RETRIES_EXHAUSTED').waitFor();
  assert.equal(await page.getByRole('progressbar').count(), 0);
  assert.equal(await page.getByRole('button', { name: /retry|cancel/i }).count(), 0);
});

test('cycle plots preserve native metadata, timed samples, display sampling and missingness', async t => {
  const page = await open(t, '/datasets');
  await page.getByRole('link', { name: 'Inspect Native-rate display fixture cycle' }).click();
  const chart = page.getByRole('img', { name: 'PS1 signal in bar over 60 seconds within the cycle' });
  await chart.waitFor();
  await page.getByText('100 Hz native rate').waitFor();
  await page.getByText('6,000 native samples').waitFor();
  await page.getByText('Every 25th sample · 240 displayed samples').waitFor();
  assert.equal(await chart.locator('circle').count(), 240);
  assert.equal(await chart.locator('[data-signal-line]').count(), 0);
  await page.getByText('Sample values', { exact: true }).click();
  const values = page.getByRole('table', { name: 'PS1 displayed samples' });
  assert.deepEqual(await values.getByRole('row').nth(2).getByRole('cell').allTextContents(), ['0.25', '127.017']);
  await page.getByRole('button', { name: 'Next samples' }).click();
  assert.equal(await values.getByRole('row').nth(1).getByRole('cell').first().textContent(), '6.25');

  const channel = page.getByLabel('Channel');
  await channel.selectOption('TS1');
  await page.getByText('1 Hz native rate').waitFor();
  await page.getByText('56 native samples').waitFor();
  await page.getByRole('img', { name: 'TS1 signal in °C over 60 seconds within the cycle' }).waitFor();
  assert.deepEqual(await page.locator('.axis-ticks span').allTextContents(), ['0', '15', '30', '45', '60']);
  const line = page.locator('[data-signal-line]');
  assert.equal((await line.getAttribute('d')).match(/M/g).length, 2);
  assert.equal(await page.getByText('Display downsample').count(), 0);
  await page.getByText('Sample values', { exact: true }).click();
  const nativeValues = page.getByRole('table', { name: 'TS1 displayed samples' });
  const times = await nativeValues.locator('tbody td:first-child').allTextContents();
  assert.deepEqual(times.slice(10, 14), ['10', '11', '14', '15']);
  await page.getByRole('button', { name: 'Next samples' }).click();
  await page.getByRole('button', { name: 'Next samples' }).click();
  assert.equal(await nativeValues.locator('tbody td:first-child').last().textContent(), '57');

  await channel.selectOption('EPS1');
  await page.getByText('No samples available for this channel.').waitFor();
  assert.equal(await page.getByRole('img').count(), 0);
  assert.equal(await page.getByRole('table').count(), 0);
});

test('the test-only banner stays visible on every fixture route without API or worker requests', async t => {
  const page = await open(t);
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  await page.reload();
  const navigation = page.getByRole('navigation', { name: 'Main navigation' });
  const links = await navigation.getByRole('link').all();
  assert.equal(links.length, 10);
  for (const link of links) {
    await link.click();
    assert.equal(await link.getAttribute('aria-current'), 'page');
    await page.getByText('Test-only fixtures', { exact: true }).waitFor();
  }
  for (const route of ['/assets/asset-01', '/datasets/cycles/fixture-cycle-01', '/jobs/job-02', '/unavailable']) {
    await page.goto(`${origin}${fixturePath}#${route}`);
    await page.getByText('Test-only fixtures', { exact: true }).waitFor();
  }
  assert.deepEqual(requests.filter(path => /^\/(api|health)\b/.test(path)), []);
});

test('the workbench reflows on a 1440-pixel display at 2x scale', async t => {
  const page = await browser.newPage({ viewport: { width: 720, height: 450 }, deviceScaleFactor: 2 });
  t.after(() => page.close());
  await page.goto(`${origin}${fixturePath}#/datasets/cycles/fixture-cycle-01`);
  await page.getByRole('img', { name: /PS1 signal/ }).waitFor();
  assert.deepEqual(await page.evaluate(() => ({
    scale: devicePixelRatio,
    fits: document.documentElement.scrollWidth <= innerWidth,
  })), { scale: 2, fits: true });
  assert.equal(await page.locator('.mobile-menu summary').isVisible(), true);
});

test('axe and horizontal reflow checks cover a fixture table at 390, 768 and 1440px', async t => {
  const page = await open(t, '/assets');
  await page.addScriptTag({ content: axe.source });
  for (const width of [390, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${width}px`);
    const violations = await page.evaluate(async () => (await window.axe.run({
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
    })).violations.map(({ id, nodes }) => ({ id, targets: nodes.map(node => node.target) })));
    assert.deepEqual(violations, [], `${width}px`);
  }
});

test('the production build excludes the fixture entry point and synthetic records', async () => {
  const result = await build({ root, logLevel: 'error', build: { write: false } });
  assert.deepEqual(result.output.filter(file => file.fileName.endsWith('.html')).map(file => file.fileName), ['index.html']);
  const code = result.output.filter(file => file.type === 'chunk').map(file => file.code).join('\n');
  assert.doesNotMatch(code, /fixture-request-01|fixture-cycle-01|Synthetic rig|tests\/fixtures/);
});
