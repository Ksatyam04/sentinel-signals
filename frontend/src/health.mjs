const healthPaths = Object.freeze({
  live: '/health/live',
  ready: '/health/ready',
});

export async function readHealth(kind, { signal } = {}) {
  if (!Object.hasOwn(healthPaths, kind)) {
    throw new TypeError('Unknown health check');
  }

  const response = await fetch(healthPaths[kind], {
    headers: { Accept: 'application/json' },
    cache: 'no-store',
    signal,
  });
  if (response.status === 503) {
    return 'unavailable';
  }
  if (!response.ok) {
    throw new Error('Health request failed');
  }

  const body = await response.json();
  if (body?.status === 'ok' || body?.status === 'unavailable') {
    return body.status;
  }
  throw new Error('Unexpected health response');
}
