import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { asset, model, password } = JSON.parse(Buffer.concat(chunks));
const origin = 'http://127.0.0.1:8103';
const registry = `${origin}/models?model=${model}&asset=${asset}`;
let browser;
let stage = 'opening Chromium';
try {
  const executablePath = process.env.SENTINEL_TEST_BROWSER;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });
  async function signIn(email, viewport) {
    const page = await browser.newPage({ viewport });
    page.setDefaultTimeout(9000);
    await page.goto(registry);
    await page.getByLabel('Email').fill(email);
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', { name: 'Sign in', exact: true }).click();
    await page.getByRole('heading', { name: 'Asset deployment history' }).waitFor();
    return page;
  }
  stage = 'promoting an exploratory evaluation at desktop width';
  const owner = await signIn('registry@s07.example.com', { width: 1440, height: 900 });
  const promotion = owner.locator('form').filter({ has: owner.getByRole('heading', { name: /^Promote to / }) });
  const reason = 'Activate the exploratory release from the browser.';
  await promotion.getByLabel('Reason').fill(reason);
  await promotion.getByRole('button', { name: 'Promote evaluated model' }).click();
  const active = page => page.locator('.registry-entry').filter({ has: page.getByText('Active', { exact: true }) });
  await active(owner).getByText(reason, { exact: true }).waitFor();
  await active(owner).getByText(/no fresh confirmatory evidence/).waitFor();
  assert.equal(await active(owner).count(), 1);
  await owner.reload();
  await active(owner).getByText(reason, { exact: true }).waitFor();
  assert(await owner.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await mkdir('logs', { recursive: true });
  await owner.screenshot({ path: 'logs/registry-desktop.png', fullPage: true, animations: 'disabled' });
  await owner.context().close();

  stage = 'reading persisted scope and permissions on mobile';
  const viewer = await signIn('viewer@s04.example.com', { width: 390, height: 844 });
  await active(viewer).getByText(reason, { exact: true }).waitFor();
  await viewer.getByRole('heading', { name: 'Exploratory', exact: true }).waitFor();
  assert.equal(await viewer.getByRole('button', { name: 'Promote evaluated model' }).count(), 0);
  assert.equal(await viewer.getByRole('button', { name: 'Roll back to this version' }).count(), 0);
  assert.equal(await viewer.getByRole('button', { name: 'Queue evaluation' }).count(), 0);
  await viewer.getByText('Class results and scoring resources', { exact: true }).click();
  await viewer.getByRole('table', { name: 'Confusion matrix' }).waitFor();
  assert(await viewer.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await viewer.evaluate(() => scrollTo(0, 0));
  await viewer.screenshot({ path: 'logs/registry-mobile.png', fullPage: true, animations: 'disabled' });
  console.log('S07 Chromium verified an owner promotion, refresh, a mobile viewer read and role-gated controls.');
} catch {
  console.error(`S07 Chromium failed while ${stage}.`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
