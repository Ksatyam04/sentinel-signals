import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { prediction, password } = JSON.parse(Buffer.concat(chunks));
const origin = 'http://127.0.0.1:8103';
const detail = `/review?prediction=${prediction}`;
let browser;
let stage = 'starting Chromium';

try {
  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });

  async function signIn(role, path, width, height) {
    const page = await browser.newPage({ viewport: { width, height } });
    page.setDefaultTimeout(15000);
    await page.goto(origin + path);
    await page.getByLabel('Email').fill(`s01-${role}@example.com`);
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', { name: 'Sign in', exact: true }).click();
    await page.getByRole('heading', { name: 'Review', exact: true }).waitFor();
    return page;
  }

  stage = 'opening an unread prediction and its model evidence';
  const editor = await signIn(2, '/review', 1440, 900);
  await editor.getByLabel('Acknowledgement status').selectOption('false');
  const cycle = editor.getByRole('link', { name: 'Cycle Browser review', exact: true });
  await cycle.waitFor();
  assert.equal(await cycle.getAttribute('href'), detail);
  await cycle.click();
  await editor.getByText('Prediction evidence', { exact: true }).click();
  await editor.getByRole('heading', { name: 'Majority-class baseline' }).waitFor();
  await editor.getByRole('link', { name: 'Open inference batch' }).waitFor();

  stage = 'recording acknowledgement without an accepted label';
  await editor.getByLabel('Acknowledgement note').fill('Seen in the generated browser fixture.');
  await editor.getByRole('button', { name: 'Acknowledge prediction' }).click();
  await editor.getByText('Seen in the generated browser fixture.', { exact: true }).waitFor();
  await editor.getByText('No accepted label', { exact: true }).waitFor();
  await editor.reload();
  await editor.getByText('Seen in the generated browser fixture.', { exact: true }).waitFor();
  await editor.getByText('No accepted label', { exact: true }).waitFor();

  stage = 'requesting and submitting a source-backed annotation';
  await editor.getByLabel('Question and requested evidence').fill('What did the generated inspection sheet record?');
  await editor.getByRole('button', { name: 'Create label request' }).click();
  await editor.getByLabel('Pump leakage class').selectOption('2');
  await editor.getByLabel('Evidence source').fill('Generated inspection sheet');
  await editor.getByLabel('Annotation notes').fill('Synthetic observation entered during verification.');
  await editor.getByRole('button', { name: 'Submit annotation' }).click();
  await editor.getByRole('heading', { name: 'Submitted · 2 · Severe', exact: true }).waitFor();
  await editor.getByText('No accepted label', { exact: true }).waitFor();

  stage = 'checking a viewer boundary and accepting from a separate owner session';
  const viewer = await signIn(3, detail, 390, 844);
  await viewer.getByRole('heading', { name: 'Submitted · 2 · Severe', exact: true }).waitFor();
  await viewer.getByText('No accepted label', { exact: true }).waitFor();
  for (const name of ['Acknowledge prediction', 'Create label request', 'Submit annotation', 'Record review decision']) {
    assert.equal(await viewer.getByRole('button', { name, exact: true }).count(), 0);
  }
  const owner = await signIn(1, detail, 1440, 900);
  await owner.getByLabel('Review decision').selectOption('accepted');
  await owner.getByLabel('Review reason').fill('Compared with the generated inspection evidence.');
  await owner.getByRole('button', { name: 'Record review decision' }).click();
  await owner.getByRole('heading', { name: 'Accepted · 2 · Severe', exact: true }).waitFor();

  stage = 'observing the persisted acceptance and provenance';
  await viewer.getByRole('heading', { name: 'Accepted · 2 · Severe', exact: true }).waitFor();
  await viewer.reload();
  await viewer.getByRole('heading', { name: 'Accepted · 2 · Severe', exact: true }).waitFor();
  const accepted = viewer.locator('.review-annotation');
  await accepted.getByText('Generated inspection sheet', { exact: true }).waitFor();
  await accepted.getByText('Compared with the generated inspection evidence.', { exact: true }).waitFor();
  const actors = await accepted.locator('code').allTextContents();
  assert.equal(actors.length, 2);
  assert.notEqual(actors[0], actors[1]);
  const times = await accepted.locator('time').evaluateAll(nodes => nodes.map(node => Date.parse(node.dateTime)));
  assert.equal(times.length, 2);
  assert(times.every(Number.isFinite) && times[0] <= times[1]);
  assert.equal(await viewer.getByLabel('Review decision').count(), 0);

  stage = 'capturing the review at four viewport widths';
  await mkdir('logs', { recursive: true });
  for (const [width, height] of [[390, 844], [768, 1024], [1440, 900], [1920, 1080]]) {
    await viewer.setViewportSize({ width, height });
    await viewer.evaluate(() => window.scrollTo(0, 0));
    assert(await viewer.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Overflow at ${width}px`);
    await viewer.screenshot({ path: `logs/review-${width}.png`, fullPage: true, animations: 'disabled' });
  }
  console.log('S09 Chromium passed acknowledgement, label request, submission, separate acceptance, viewer access, refresh and four viewport widths.');
} catch (error) {
  const sourceLine = error.stack?.match(/review\.integration\.mjs:(\d+):\d+/)?.[1];
  console.error(`S09 Chromium failed while ${stage}${sourceLine ? ` (test line ${sourceLine})` : ''}.`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
