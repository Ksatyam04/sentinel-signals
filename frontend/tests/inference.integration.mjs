import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { asset, target, unknown, password } = JSON.parse(Buffer.concat(chunks));
const origin = 'http://127.0.0.1:8103';
let browser;
let opened;
let replayJobUrl;
let stage = 'starting Chromium';
try {
  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });
  async function signIn(email, path, width, height) {
    const page = await browser.newPage({ viewport: { width, height } });
    opened = page;
    page.setDefaultTimeout(12000);
    await page.goto(origin + path);
    await page.getByLabel('Email').fill(email);
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', { name: 'Sign in', exact: true }).click();
    await page.getByRole('heading', { name: 'Inference', exact: true }).waitFor();
    return page;
  }
  const editor = await signIn('editor@s04.example.com', '/inference', 1440, 900);
  const check = editor.getByRole('button', { name: 'Check compatibility' });
  const start = editor.getByRole('button', { name: 'Start inference' });
  stage = 'selecting the external rig';
  await editor.getByLabel('Asset', { exact: true }).selectOption(asset);
  stage = 'selecting the unknown-sensor archive';
  await editor.getByLabel('Dataset', { exact: true }).selectOption(unknown);
  stage = 'submitting the unknown-sensor preflight';
  await check.click();
  stage = 'reading the unknown-sensor finding';
  await editor.getByText('UNKNOWN_CHANNEL', { exact: true }).waitFor();
  assert.equal(await start.count(), 0);

  stage = 'starting a compatible external-domain replay';
  await editor.getByLabel('Dataset', { exact: true }).selectOption(target);
  await check.click();
  await editor.getByRole('heading', { name: 'Process compatible cycles' }).waitFor();
  await editor.getByLabel('Processing mode').selectOption('paced_replay');
  await editor.getByLabel('Minimum interval (ms)').fill('2500');
  await editor.getByRole('checkbox', { name: 'I acknowledge the physical scope warning.' }).check();
  const [submission] = await Promise.all([
    editor.waitForResponse(response => response.request().method() === 'POST' &&
      response.url().endsWith('/inference-batches') && response.status() === 202),
    start.click(),
  ]);
  const { job_id } = await submission.json();
  replayJobUrl = new URL(`jobs/${job_id}`, submission.url()).href;
  await editor.waitForURL(/\/inference\?batch=/);
  const replayPath = new URL(editor.url()).pathname + new URL(editor.url()).search;
  await editor.getByRole('heading', { name: 'Paced local replay' }).waitFor();
  await editor.getByText(/Source-key order has no verified operating chronology/).waitFor();

  stage = 'pausing display';
  await editor.getByRole('button', { name: 'Pause display' }).click();
  const resume = editor.getByRole('button', { name: 'Resume display' });
  await resume.waitFor();
  const visible = editor.locator('.inference-prediction');
  const pausedCount = await visible.count();
  stage = 'checking the pause preceded complete publication';
  assert(pausedCount < 4);
  stage = 'waiting for the replay job to succeed while display stays paused';
  await editor.getByText('Succeeded', { exact: true }).waitFor({ timeout: 40000 });
  stage = 'checking the paused page retained its prediction count';
  assert.equal(await visible.count(), pausedCount);
  stage = 'resuming display and reading four persisted predictions';
  await resume.click();
  await visible.nth(3).waitFor();
  assert.equal(await visible.count(), 4);
  stage = 'reloading a completed replay and opening its explanation';
  await editor.reload();
  await visible.nth(3).waitFor();
  const firstPrediction = visible.first();
  await firstPrediction.locator('summary').click();
  await firstPrediction.getByRole('heading', { name: 'Logistic score contributions' }).waitFor();
  stage = 'reading the publication time and replay provenance';
  const publication = firstPrediction.locator('time');
  await publication.waitFor();
  assert(Number.isFinite(Date.parse(await publication.getAttribute('datetime'))));
  const batchDetails = editor.locator('section').filter({
    has: editor.getByRole('heading', { name: 'Paced local replay', exact: true }),
  });
  await batchDetails.getByText('Simulation', { exact: true }).waitFor();
  await batchDetails.getByText(/External domain/).waitFor();
  await mkdir('logs', { recursive: true });
  for (const [width, height] of [[1440, 900], [1920, 1080], [768, 1024]]) {
    stage = `checking layout at ${width}px`;
    await editor.setViewportSize({ width, height });
    await editor.evaluate(() => window.scrollTo(0, 0));
    assert(await editor.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await editor.screenshot({ path: `logs/inference-${width}.png`, fullPage: true, animations: 'disabled' });
  }
  await editor.context().close();

  stage = 'reading an explanation as a mobile viewer';
  const viewer = await signIn('viewer@s04.example.com', replayPath, 390, 844);
  await viewer.locator('.inference-prediction > summary').first().click();
  await viewer.getByRole('heading', { name: 'Logistic score contributions' }).waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Check compatibility' }).count(), 0);
  await viewer.evaluate(() => window.scrollTo(0, 0));
  assert(await viewer.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await viewer.screenshot({ path: 'logs/inference-390.png', fullPage: true, animations: 'disabled' });
  console.log('S08 Chromium checked unknown-sensor rejection, external-domain replay, display pause/resume, refresh, and viewer access at four widths.');
} catch (error) {
  await opened?.screenshot({ path: 'logs/inference-browser-diagnostic.png', fullPage: true }).catch(() => {});
  const sourceLine = error.stack?.match(/inference\.integration\.mjs:(\d+):\d+/)?.[1];
  console.error(`S08 Chromium failed while ${stage}${sourceLine ? ` (test line ${sourceLine})` : ''}.`);
  if (stage === 'waiting for the replay job to succeed while display stays paused') {
    try {
      const status = await opened.request.get(replayJobUrl, { timeout: 3000 });
      if (status.ok()) {
        const { status: persisted, completed_items: completed, total_items: total } = await status.json();
        console.error(`S08 replay at timeout: server ${persisted}, ${completed} of ${total} cycles committed.`);
      } else {
        console.error(`S08 replay status read returned HTTP ${status.status()}.`);
      }
    } catch {
      console.error('S08 could not read the persisted replay status after the browser timeout.');
    }
  }
  process.exitCode = 1;
} finally {
  await browser?.close();
}
