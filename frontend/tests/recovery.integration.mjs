import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { chromium } from 'playwright-core';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const data = JSON.parse(Buffer.concat(chunks));
const origin = data.origin ?? 'http://127.0.0.1:8103';
const base = `/api/v1/tenants/${data.tenant}`;
const folder = data.screenshotFolder;
const shots = [];
let stage = 'opening Chromium';
let browser;

const button = (page, name) => page.getByRole('button', { name, exact: true });
const heading = (page, name) => page.getByRole('heading', { name, exact: true });

async function signIn(role, path, viewport = { width: 1440, height: 900 }) {
  const page = await browser.newPage({ baseURL: origin, viewport });
  page.setDefaultTimeout(45000);
  await page.goto(path);
  await page.getByLabel('Email').fill(role === 'owner' ? 'owner@s11.example.com' : `${role}@s04.example.com`);
  await page.getByLabel('Password').fill(data.password);
  await button(page, 'Sign in').click();
  await button(page, 'Sign out').waitFor();
  return page;
}

async function shot(page, name) {
  const path = `${folder}/${name}.png`;
  await page.evaluate(() => window.scrollTo(0, 0));
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.screenshot({ path, fullPage: true, animations: 'disabled' });
  shots.push(path);
}

async function call(page, suffix) {
  const response = await page.request.get(base + suffix);
  assert.equal(response.status(), 200);
  return response.json();
}

async function clickSubmission(page, action, suffix, status) {
  const pending = page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname === base + suffix);
  await action.click();
  const response = await pending;
  assert.equal(response.status(), status);
  return response.json();
}

async function finished(page, receipt) {
  let last;
  for (let attempt = 0; attempt < 200; attempt += 1) {
    last = await call(page, `/jobs/${receipt.job_id}`);
    if (['succeeded', 'failed', 'cancelled', 'dead_letter'].includes(last.status)) break;
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  assert.equal(last?.status, 'succeeded');
  return last;
}

async function upload(page, asset, name, format, file) {
  await page.goto('/datasets');
  const form = page.locator('form').filter({ has: heading(page, 'Upload sensor archive') });
  await form.locator('select[name="asset_id"]').selectOption({ value: asset });
  await page.getByLabel('Dataset name').fill(name);
  await page.getByLabel('Archive format').selectOption(format);
  await page.getByLabel('ZIP archive').setInputFiles(file);
  const receipt = await clickSubmission(page, button(page, 'Upload and validate'), '/datasets', 202);
  await page.waitForURL(`**/datasets/${receipt.resource_id}`);
  await finished(page, receipt);
  await heading(page, 'Validation findings').waitFor();
  return receipt.resource_id;
}

async function verifyArchiveDownload(page, dataset) {
  const record = await call(page, '/datasets/' + dataset);
  assert.equal(record.status, 'valid');
  assert.match(record.archive_file_id, /^[0-9a-f-]{36}$/);
  const download = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Download validated archive', exact: true }).click();
  const archive = await download;
  assert.equal(archive.suggestedFilename(), record.archive_file_id + '.zip');
  assert.deepEqual(await readFile(await archive.path()), await readFile(data.testInput));
}

async function verifyPredictionDownload(page, batch) {
  const pending = page.waitForEvent('download');
  await page.getByRole('link', { name: 'Download saved predictions (CSV)', exact: true }).click();
  const file = await pending;
  assert.equal(file.suggestedFilename(), `predictions-${batch}.csv`);
  const csv = await readFile(await file.path(), 'utf8');
  assert.match(csv, /^batch_id,prediction_id,cycle_id,source_cycle_key,/);
  assert.equal(csv.trimEnd().split('\r\n').length, 5);
}

async function activate(owner, asset, model, split, reason) {
  await owner.goto(`/models?asset=${asset}&model=${model}`);
  const frozen = await clickSubmission(owner, button(owner, 'Freeze fitted version'), `/models/${model}/freeze`, 200);
  await owner.getByLabel('Split protocol').selectOption(split);
  await owner.getByLabel('External outcome exposure').selectOption('known');
  await owner.getByLabel('Exposure notes').fill('The fixture author generated the source labels.');
  await owner.getByLabel('Exploratory rationale').fill('Generated hydraulic cycles for a local workflow verification.');
  const evaluation = await clickSubmission(owner, button(owner, 'Queue evaluation'), `/models/${model}/evaluations`, 202);
  await finished(owner, evaluation);
  const promote = owner.locator('form').filter({ has: button(owner, 'Promote evaluated model') });
  await promote.getByLabel('Reason').fill(reason);
  const deployment = await clickSubmission(owner, button(owner, 'Promote evaluated model'), `/assets/${asset}/deployments`, 201);
  await owner.getByText(reason, { exact: true }).waitFor();
  const result = await call(owner, `/evaluations/${evaluation.resource_id}`);
  assert.equal(result.scope, 'exploratory');
  return { deployment: deployment.id, frozen, evaluation: result };
}

try {
  browser = await chromium.launch(process.env.SENTINEL_TEST_BROWSER
    ? { executablePath: process.env.SENTINEL_TEST_BROWSER } : { channel: 'chrome' });
  await mkdir(folder, { recursive: true });
  if (process.argv[2] === 'restored') {
    stage = 'reading the same accepted-label report after restore';
    const viewer = await signIn('viewer', `/monitoring?report=${data.report}`, { width: 390, height: 844 });
    await heading(viewer, 'Accepted-label accuracy').waitFor();
    await viewer.getByText('1 of 4 predictions', { exact: true }).waitFor();
    assert.equal(await button(viewer, 'Run comparison').count(), 0);
    await shot(viewer, 'restored-mobile');
    await viewer.goto('/datasets/' + data.dataset);
    await verifyArchiveDownload(viewer, data.dataset);
    await shot(viewer, 'restored-archive-mobile');
    stage = 'downloading predictions as a viewer after restore';
    await viewer.goto('/inference?batch=' + data.batch);
    await verifyPredictionDownload(viewer, data.batch);
    stage = 'viewing the batch queued before backup and scored after restore';
    await viewer.goto('/inference?batch=' + data.recoveredBatch);
    await viewer.getByText('Succeeded', { exact: true }).waitFor();
    await viewer.getByRole('link', { name: 'Download saved predictions (CSV)', exact: true }).waitFor();
    assert.equal((await call(viewer, '/inference-batches/' + data.recoveredBatch)).prediction_count, 4);
    await shot(viewer, 'restored-queued-batch-mobile');
    stage = 'opening the replay resumed after worker loss and restore';
    await viewer.goto('/inference?batch=' + data.resumedReplay);
    await viewer.getByText('Succeeded', { exact: true }).waitFor();
    const resumed = await call(viewer, '/inference-batches/' + data.resumedReplay);
    assert.equal(resumed.mode, 'paced_replay');
    assert.equal(resumed.prediction_count, 4);
    await verifyPredictionDownload(viewer, data.resumedReplay);
    await shot(viewer, 'restored-interrupted-replay-mobile');
    console.log(JSON.stringify({ screenshots: shots }));
  } else {
    stage = 'registering the generated external-domain fixture';
    const editor = await signIn('editor', '/assets');
    const owner = await signIn('owner', '/models');
    await editor.getByLabel('Asset identifier').fill('s11-fixture');
    await editor.getByLabel('Asset name').fill('Fixture hydraulic rig');
    const { id: asset } = await clickSubmission(editor, button(editor, 'Create asset'), '/assets', 201);
    await editor.waitForURL(`**/assets/${asset}`);
    await heading(editor, 'Fixture hydraulic rig').waitFor();

    stage = 'uploading and asynchronously validating the training and inference cycles';
    const training = await upload(editor, asset, 'Generated development fixture', 'uci447_zip', data.training);
    const dataset = await upload(editor, asset, 'Generated inference fixture', 'sentinel_long_csv_zip', data.testInput);
    await editor.getByText('Validated native channels (5)').click();
    await editor.getByRole('table', { name: 'Validated native channels' }).getByText('bar', { exact: true }).first().waitFor();
    await verifyArchiveDownload(editor, dataset);
    await shot(editor, 'validated-upload');

    stage = 'inspecting a validated cycle at its native sample times';
    await editor.getByText('Cycle records (4)', { exact: true }).click();
    await editor.getByRole('link', { name: 'Inspect cycle fixture-cycle-1', exact: true }).click();
    await editor.getByRole('img', { name: 'PS1 signal in bar over 60 seconds within the cycle' }).waitFor();
    await editor.getByText('100 Hz native rate', { exact: true }).waitFor();
    await editor.getByText('6,000 native samples', { exact: true }).waitFor();
    await editor.getByText('Display downsample', { exact: true }).waitFor();
    await shot(editor, 'native-signal-1440');
    await editor.getByLabel('Channel', { exact: true }).selectOption('TS1');
    await editor.getByRole('img', { name: 'TS1 signal in °C over 60 seconds within the cycle' }).waitFor();
    await editor.getByText('1 Hz native rate', { exact: true }).waitFor();
    assert.equal(await editor.getByText('Display downsample', { exact: true }).count(), 0);
    await editor.setViewportSize({ width: 390, height: 844 });
    await shot(editor, 'native-signal-390');
    await editor.setViewportSize({ width: 1440, height: 900 });
    await editor.getByRole('link', { name: 'Back to validation findings' }).click();
    await editor.waitForURL(url => url.pathname === `/datasets/${dataset}`);
    await heading(editor, 'Validation findings').waitFor();

    stage = 'running native features, a sealed split and bounded development fitting';
    await editor.goto(`/experiments?dataset=${training}`);
    const features = await clickSubmission(editor, button(editor, 'Extract native features'), `/datasets/${training}/features`, 202);
    await finished(editor, features);
    await editor.reload();
    await editor.getByText('API · Streaming', { exact: true }).waitFor();
    await editor.getByText('No cycle split is saved for this dataset.', { exact: true }).waitFor();
    stage = 'displaying the saved split before the periodic refresh';
    const split = await clickSubmission(editor, button(editor, 'Seal cycle split'), '/split-protocols', 201);
    assert.equal(split.holdout_state, 'sealed');
    assert.equal(split.feature_set_id, features.resource_id);
    await editor.getByLabel('Cycle split').waitFor({ timeout: 6000 });
    assert.equal(await editor.getByLabel('Cycle split').inputValue(), split.id);
    stage = 'running bounded development fitting';
    const trainingJob = await clickSubmission(editor, button(editor, 'Run development experiment'), '/experiments', 202);
    await finished(editor, trainingJob);
    await heading(editor, 'Development results').waitFor();
    await editor.getByText('Succeeded', { exact: true }).waitFor();
    await shot(editor, 'development-experiment');
    await editor.setViewportSize({ width: 390, height: 844 });
    await editor.reload();
    await heading(editor, 'Development results').waitFor();
    const logisticRow = editor.getByRole('row').filter({ has: editor.getByRole('rowheader', { name: 'Standardized logistic regression' }) });
    await logisticRow.getByRole('link', { name: 'Standardized logistic regression', exact: true }).waitFor();
    await logisticRow.getByText('Balanced accuracy', { exact: true }).waitFor();
    await shot(editor, 'development-experiment-390');
    await editor.setViewportSize({ width: 1440, height: 900 });
    const experiment = await call(editor, `/experiments/${trainingJob.resource_id}`);
    const [firstModel, secondModel] = experiment.candidate_model_ids;
    assert.equal(experiment.candidate_model_ids.length, 3);

    stage = 'freezing, evaluating and promoting two immutable exploratory releases';
    const first = await activate(owner, asset, firstModel, split.id, 'Activate the first generated release.');
    const second = await activate(owner, asset, secondModel, split.id, 'Activate the second generated release.');
    assert.notEqual(first.frozen.configuration_sha256, second.frozen.configuration_sha256);

    stage = 'running a real compatibility-checked inference batch';
    await editor.goto('/inference');
    await editor.getByLabel('Asset', { exact: true }).selectOption(asset);
    await editor.getByLabel('Dataset', { exact: true }).selectOption(dataset);
    await button(editor, 'Check compatibility').click();
    await editor.getByRole('checkbox', { name: 'I acknowledge the physical scope warning.' }).check();
    const inferred = await clickSubmission(editor, button(editor, 'Start inference'), '/inference-batches', 202);
    await finished(editor, inferred);
    const batch = inferred.resource_id;
    const { items } = await call(editor, `/predictions?batch_id=${batch}`);
    assert.equal(items.length, 4);
    assert(items.every(row => row.model_id === secondModel));
    const prediction = items[0].id;
    stage = 'downloading the committed prediction batch';
    await verifyPredictionDownload(editor, batch);

    stage = 'acknowledging, submitting and separately accepting one fixture annotation';
    await editor.goto(`/review?prediction=${prediction}`);
    await editor.getByLabel('Acknowledgement note').fill('Seen in this synthetic verification.');
    await button(editor, 'Acknowledge prediction').click();
    await editor.getByText('Seen in this synthetic verification.', { exact: true }).waitFor();
    await editor.getByText('No accepted label', { exact: true }).waitFor();
    await editor.getByLabel('Question and requested evidence').fill('Check the generated inspection record.');
    await button(editor, 'Create label request').click();
    await editor.getByLabel('Pump leakage class').selectOption('2');
    await editor.getByLabel('Evidence source').fill('Generated inspection record');
    await editor.getByLabel('Annotation notes').fill('Synthetic workflow verification.');
    await button(editor, 'Submit annotation').click();
    await heading(editor, 'Submitted · 2 · Severe').waitFor();
    await editor.getByText('No accepted label', { exact: true }).waitFor();
    await owner.goto(`/review?prediction=${prediction}`);
    await owner.getByLabel('Review decision').selectOption('accepted');
    await owner.getByLabel('Review reason').fill('Checked against the generated inspection record.');
    await button(owner, 'Record review decision').click();
    await heading(owner, 'Accepted · 2 · Severe').waitFor();
    await shot(owner, 'prediction-review');

    stage = 'generating a measured report and checking label and sample support';
    await editor.goto('/monitoring');
    await editor.getByLabel('Completed batch').selectOption(batch);
    await editor.getByLabel('Reference model').selectOption(secondModel);
    const monitored = await clickSubmission(editor, button(editor, 'Run comparison'), '/monitoring-runs', 202);
    await finished(editor, monitored);
    await editor.getByText('1 of 4 predictions', { exact: true }).waitFor();
    await editor.getByText('Insufficient samples', { exact: true }).waitFor();
    const report = monitored.resource_id;
    for (const [width, height] of [[390, 844], [768, 1024], [1440, 900], [1920, 1080]]) {
      await editor.setViewportSize({ width, height });
      await shot(editor, `monitoring-${width}`);
    }

    stage = 'rolling back to the first release and checking the activation history';
    await owner.goto(`/models?asset=${asset}&model=${secondModel}`);
    const prior = owner.locator('.registry-entry').filter({ hasText: 'Activate the first generated release.' });
    await prior.getByLabel('Reason').fill('Restore the first validated fixture release.');
    await clickSubmission(owner, button(prior, 'Roll back to this version'), `/assets/${asset}/rollback`, 201);
    const history = (await call(owner, `/assets/${asset}/deployments`)).items;
    const active = history.filter(entry => entry.retired_at === null);
    assert.equal(active.length, 1);
    assert.equal(active[0].model_id, firstModel);
    assert.equal(active[0].rollback_target_id, first.deployment);
    await owner.getByText('Restore the first validated fixture release.', { exact: true }).waitFor();
    await shot(owner, 'model-rollback');

    console.log(JSON.stringify({
      asset, dataset, training, model: firstModel, experiment: experiment.id, prediction, report, batch,
      evidence: {
        chromium: browser.version(), screenshots: shots, deployment_activations: history.length, accepted_fixture_labels: 1,
        split_sha256: split.assignment_sha256, feature_set_sha256: experiment.development_report.lineage.feature_sha256,
        frozen_models: [first, second].map(entry => ({
          artifact_sha256: entry.frozen.artifact_sha256, configuration_sha256: entry.frozen.configuration_sha256,
          evaluation: entry.evaluation.scope,
        })),
        development_budget: experiment.resource_budget,
        development_usage: experiment.development_report.usage,
        development_metrics: experiment.development_report.candidates.map(({ configuration, metrics }) => ({
          configuration, macro_f1: metrics.macro_f1, balanced_accuracy: metrics.balanced_accuracy,
          class_support: metrics.class_metrics.map(item => item.support),
          latency_ms_p95: metrics.latency_ms_p95,
        })),
      },
    }));
  }
} catch (error) {
  const line = error.stack?.match(/recovery\.integration\.mjs:(\d+):\d+/)?.[1];
  console.error(`S11 Chromium failed while ${stage}${line ? ` (test line ${line})` : ''}.`);
  process.exitCode = 1;
} finally {
  await browser?.close();
}
