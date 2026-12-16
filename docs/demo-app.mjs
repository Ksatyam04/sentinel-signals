import { get, on, rows, set } from './demo-common.mjs';
const dataset = [[1.9,53],[2.0,54],[2.2,55],[1.8,54],[2.5,57],[3.0,59],
  [3.6,64],[4.7,67],[5.6,71],[5.1,74],[3.9,73],[2.9,68]];
const limit = { vibration: 4.5, temperature: 72 };
let accepted = false;
let paused = false;
let timer = null;
let cursor = 0;
const samples = [];

function reason([vibration, temperature]) {
  const flags = [];
  if (vibration >= limit.vibration) flags.push('Vibration limit');
  if (temperature >= limit.temperature) flags.push('Temperature limit');
  return flags.join(' + ') || 'Within demo limits';
}
function draw() {
  const canvas = get('chart');
  const width = Math.max(1, canvas.clientWidth);
  const height = Math.max(1, canvas.clientHeight);
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext('2d');
  ctx.scale(scale, scale);
  const left = 35, right = width - 15, top = 20, bottom = height - 28;
  const x = index => left + (right - left) * index / (dataset.length - 1);
  const y = value => bottom - (bottom - top) * value / 6;
  ctx.font = '12px system-ui';
  ctx.fillStyle = '#adbacd';
  ctx.strokeStyle = '#344458';
  for (const value of [0, 2, 4, 6]) {
    ctx.fillText(String(value), 15, y(value) + 4);
    ctx.beginPath(); ctx.moveTo(left, y(value)); ctx.lineTo(right, y(value)); ctx.stroke();
  }
  ctx.strokeStyle = '#f6bc76';
  ctx.setLineDash([5, 4]);
  ctx.beginPath(); ctx.moveTo(left, y(limit.vibration)); ctx.lineTo(right, y(limit.vibration)); ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = '#93caff'; ctx.strokeStyle = '#93caff'; ctx.lineWidth = 2;
  ctx.beginPath();
  for (const [i, [value]] of samples.entries()) {
    if (i) ctx.lineTo(x(i), y(value));
    else ctx.moveTo(x(i), y(value));
  }
  ctx.stroke();
  for (const [i, [value]] of samples.entries()) {
    ctx.beginPath(); ctx.arc(x(i), y(value), 3, 0, Math.PI * 2); ctx.fill();
  }
  ctx.fillStyle = '#adbacd'; ctx.fillText('1', left, height - 10); ctx.fillText('12', right - 10, height - 10);
}
function render() {
  set('cycle', cursor + ' / ' + dataset.length);
  set('vibration', cursor ? samples.at(-1)[0].toFixed(1) + ' mm/s' : '—');
  set('flagged', samples.filter(sample => reason(sample) !== 'Within demo limits').length);
  rows('observations', samples.map((sample, i) => [i + 1, sample[0].toFixed(1) + ' mm/s', sample[1] + ' °C', reason(sample)]).reverse());
  get('replay').disabled = !accepted || Boolean(timer) || cursor >= dataset.length;
  set('replay', paused ? 'Resume replay' : 'Start replay');
  get('pause').disabled = !timer;
  draw();
}
function stop() {
  if (timer) clearInterval(timer);
  timer = null;
}
function clear() {
  stop();
  paused = false;
  cursor = 0;
  samples.length = 0;
  render();
}
function step() {
  samples.push(dataset[cursor++]);
  if (cursor === dataset.length) {
    stop();
    set('status', 'Replay complete. Inspect the flagged cycles in the observations table.');
  }
  render();
}
on('fixture', () => { accepted = false; clear(); set('status', 'Validate the selected fixture.'); }, 'change');
on('validate', () => {
  accepted = get('fixture').value === 'pump';
  clear();
  set('status', accepted ? 'Both required channels are present. Replay is ready.' : 'Missing channel: vibration. Replay was blocked.');
});
on('replay', () => {
  if (!accepted || timer || cursor >= dataset.length) return;
  paused = false;
  timer = setInterval(step, 450);
  set('status', 'Replaying recorded synthetic cycles.');
  step();
});
on('pause', () => {
  stop(); paused = true; set('status', 'Replay paused at cycle ' + cursor + '.'); render();
});
on('reset', () => { clear(); set('status', 'Replay reset.'); });
new ResizeObserver(draw).observe(get('chart'));
render();
