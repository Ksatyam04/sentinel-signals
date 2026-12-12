import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { measured, unavailable, smallBatch, replayBatch, password } = JSON.parse(Buffer.concat(chunks));
const origin = 'http://127.0.0.1:8103';
let browser;
let stage = 'starting Chromium';
const reportTimeout = 60000;

async function queueReport(page) {
  const submitted = page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname.endsWith('/monitoring-runs'));
  await page.getByRole('button', { name: 'Run comparison' }).click();
  const response = await submitted;
  assert.equal(response.status(), 202);
  const receipt = await response.json();
  await page.waitForURL(url => url.searchParams.get('report') === receipt.resource_id);
}

try {
  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });

  async function signIn(role, path, viewport) {
    const page = await browser.newPage({ viewport });
    page.setDefaultTimeout(15000);
    await page.goto(origin + path);
    await page.getByLabel('Email').fill(`${role}@s04.example.com`);
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', { name: 'Sign in', exact: true }).click();
    await page.getByRole('heading', { name: 'Monitoring', exact: true }).waitFor();
    return page;
  }

  stage = 'running a measured comparison with a small batch';
  const editor = await signIn('editor', '/monitoring', { width: 1440, height: 900 });
  await editor.getByLabel('Completed batch').selectOption(smallBatch);
  assert.equal(await editor.getByLabel('Feature perturbation').count(), 0);
  await queueReport(editor);
  stage = 'waiting for the measured worker result to render';
  await editor.getByRole('heading', { name: 'Accepted-label accuracy' }).waitFor({ timeout: reportTimeout });
  await editor.getByText('2 of 4 predictions', { exact: true }).waitFor();
  await editor.getByText('Insufficient samples', { exact: true }).waitFor();
  await editor.getByRole('table', { name: 'Cycle count per bin' }).getByText('Range (bar)').waitFor();
  await editor.getByLabel('Feature', { exact: true }).selectOption('TS1__mean');
  await editor.getByRole('table', { name: 'Cycle count per bin' }).getByText('Range (°C)').waitFor();

  stage = 'running a separate replay comparison with a pressure offset';
  await editor.getByRole('link', { name: 'Simulation reports' }).click();
  await editor.getByText('Simulation only.', { exact: true }).waitFor();
  await editor.getByLabel('Completed batch').selectOption(replayBatch);
  await editor.getByLabel('Feature perturbation').selectOption('ps1_mean_offset_1_bar');
  await queueReport(editor);
  await editor.getByRole('heading', { name: 'Feature distribution' }).waitFor({ timeout: reportTimeout });
  await editor.getByText('Simulation offset · PS1 mean +1 bar', { exact: true }).waitFor();
  assert.equal(await editor.getByRole('heading', { name: 'Accepted-label accuracy' }).count(), 0);
  await editor.reload();
  await editor.getByRole('heading', { name: 'Simulation comparison' }).waitFor();
  await editor.getByText('Simulation offset · PS1 mean +1 bar', { exact: true }).waitFor();
  await editor.getByRole('link', { name: 'Measured monitoring' }).click();
  await editor.getByRole('heading', { name: 'Measured comparison' }).waitFor();
  assert.equal(await editor.getByText('Simulation offset · PS1 mean +1 bar', { exact: true }).count(), 0);

  stage = 'reading the persisted measured report as a viewer';
  const viewer = await signIn('viewer', `/monitoring?report=${measured}`, { width: 390, height: 844 });
  await viewer.getByRole('heading', { name: 'Accepted-label accuracy' }).waitFor();
  await viewer.getByText('2 of 4 predictions', { exact: true }).waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Run comparison' }).count(), 0);
  assert.equal(await viewer.getByLabel('Completed batch').count(), 0);

  stage = 'checking the incompatible simulation offset';
  await viewer.goto(`${origin}/monitoring?simulation=true&report=${unavailable}`);
  await viewer.getByText('PS1 mean offset unavailable for this reference schema.').waitFor();
  assert.equal(await viewer.getByText('Simulation offset · PS1 mean +1 bar', { exact: true }).count(), 0);
  await viewer.goto(`${origin}/monitoring?report=${measured}`);
  await viewer.getByText('2 of 4 predictions', { exact: true }).waitFor();

  stage = 'verifying the rendered report at four viewport widths';
  await mkdir('logs', { recursive: true });
  for (const [width, height] of [[390, 844], [768, 1024], [1440, 900], [1920, 1080]]) {
    await viewer.setViewportSize({ width, height });
    await viewer.evaluate(() => window.scrollTo(0, 0));
    assert(await viewer.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Overflow at ${width}px`);
    await viewer.screenshot({ path: `logs/monitoring-${width}.png`, fullPage: true, animations: 'disabled' });
  }
  console.log('S10 Chromium passed measured submission, insufficient samples, feature units, isolated simulation, refresh, viewer access and four viewport widths.');
} catch (error) {
  const source = error.stack?.match(/monitoring\.integration\.mjs:(\d+):\d+/)?.[1];
  console.error(`S10 Chromium failed while ${stage}${source ? ` (test line ${source})` : ''}.`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
