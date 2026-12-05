# S03 frontend shell

The signed-in product now uses the S04 API for workspace records. This page preserves the S03 shell and fixture verification. [Live validation workbench](validation-workbench.md)

The normal React Router entry point displays the disconnected workspace and all nine navigation destinations from the interface specification. The keyboard skip link and route changes focus the page heading. At narrower widths, the desktop sidebar becomes an expandable menu and table rows become labeled cards. Selecting a destination closes the mobile menu and focuses the heading, including when the destination is already open. [Interface specification](../UI_SPEC.md)

## Workflow components

- `ReadState<T>` is a strict TypeScript union for disconnected, loading, empty, populated, stale, permission-denied and failure states. Stale data remains visible with a reconnecting message. A retry appears only when the caller provides an action.
- The shared table slices an ordered list into pages of 25. Search, status and page are URL parameters. A detail link and its return link carry the list's filters. The fixtures exercise in-memory pagination. An API integration will use authorized, stable server cursors.
- The job view renders all six persisted status names. A queued job can report worker unavailability. A running job displays progress supplied by the caller when it has a known total and percentage. Cancellation requested is shown separately from a cancelled outcome. Failed and dead-letter jobs display their error code.
- The lazy signal panel consumes time/value points and channel metadata modeled on the domain signal response. The view model also takes the schema profile's cycle duration. This keeps the chart's time axis fixed when the recorded samples end early. The chart labels native rates and units, breaks native traces at gaps, and shows downsampled points without interpolation. The paginated sample table exposes displayed values at their original times.

## Fixture boundary

`frontend/index.html` builds the standalone shell. `frontend/tests/fixtures/index.html` is an explicit Vite development entry with its own hash router. It passes original synthetic records and selected states into the shared components. Its workspace choices and retry action change only fixture state. The persistent **Test-only fixtures** banner identifies the scope on every fixture route.

The production bundle contains the standalone entry and lazy signal component. The development and preview proxy sends `/health/` requests to the API while the built `/health.mjs` module is served as a static asset. The fixture suite provides frontend component evidence. API authentication, PostgreSQL persistence, real worker progress, SSE resynchronization, reviewed labels and one-time holdout evaluation have their own acceptance gates.

## Verification

Install the project-local frontend lock with `npm.cmd --prefix frontend ci`. Run `npm.cmd test` and `npm.cmd run build` from the repository root. For browser tests, Google Chrome is the default. Set `SENTINEL_TEST_BROWSER` to an existing Chromium executable to select a different browser. The browser suite starts a loopback Vite server on an ephemeral port and tears it down after testing. No database or API is required.

On Windows build 26300 with eight logical CPUs, Node 24.18.0 and Chromium 158.0.8127.37, `npm.cmd test` passed 15 checks, including the three S00 health-client checks. The component tests exercised all nine navigation routes, keyboard and mobile focus, URL-backed filters and pagination, read states, all six job statuses and native/downsampled signal handling. Axe reported zero violations for the asset table at 390, 768 and 1440 CSS pixels under the enabled WCAG 2.0/2.1 A and AA rules. A separate 720 CSS-pixel check at 2× scale verified signal-panel reflow. `npm.cmd run build` passed TypeScript and Vite compilation and produced the standalone shell, lazy signal chunk and static health module.

On port 5103, Chromium rendered both development entries and confirmed the test-only asset table. The built preview rendered the `/jobs` deep link and served `/health.mjs` with HTTP 200. The fixture URL fell through to the shell’s “Page unavailable” route and a request for the synthetic source returned HTTP 404.

The native suite also passed via `C:\Python312\python.exe -m scripts.project verify`. It ran 25 backend unit tests, the frontend tests and build, a read-only database smoke probe and the separate S01 tenant authorization suite on PostgreSQL 17.12. The authorization suite used a disposable schema and read-only checks against the installed `public` schema.

Verification inputs by SHA-256, tested from base commit `90f3b9e` with the S03 working-tree changes.

| Input | Hash |
| --- | --- |
| [Frontend dependency lock](../frontend/package-lock.json) | `c1796378be5703ad59637a94c726f8178dd94924edfd865cc2487ccd27cb23c2` |
| [Synthetic data](../frontend/tests/fixtures/data.ts) | `ee68a93c36adbdeff1dd7cb3b712f01cb518e17b8ccec76115388fa8c0db95f8` |
| [Browser test source](../frontend/tests/workbench.test.mjs) | `e1559fa558d0652627c058b6f148af3bf568547c0362152fd7a9a22946d7452e` |
