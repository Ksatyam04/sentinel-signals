import { copyFile, mkdir } from 'node:fs/promises';

const output = new URL('../dist/', import.meta.url);
await mkdir(output, { recursive: true });
await copyFile(new URL('./src/health.mjs', import.meta.url), new URL('health.mjs', output));
console.log('Built dist/health.mjs');
