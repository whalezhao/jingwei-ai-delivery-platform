# vega-web (JINGWEI AI R&D Delivery Platform front-end SPA)

## Overview

Single-page front end for the JINGWEI AI R&D Delivery Platform (repo and service names
still say vega). Vite + React 19 + Tailwind v4, built as static assets and served
by nginx. The app talks to vega-api through same-origin paths; qa-api is reached
through `VITE_QA_API_BASE` (empty means same origin). All page, component, i18n
and API-client code lives under `src/`.

## Interface

- Entry document: `index.html` loads `/src/main.tsx`; the React tree is mounted
  at `#root` [index.html:12-13].
- Node.js `>=22.18` (`package.json` `engines`; Node 22 needed for `node --test` on
  TypeScript test files).
- Scripts [package.json]:
  - `pnpm dev` → `vite` (dev server on port 5173)
  - `pnpm build` → `tsc -b && vite build` (type-check + production build; also runs
    `noUnusedLocals` / `noUnusedParameters`)
  - `pnpm test` → `node --test tests/*.test.ts` (unit tests for pure `src/lib` logic and token parity)
  - `pnpm lint` → `eslint .` (core JS/TS + React hooks + `jsx-a11y` baseline)
  - `pnpm format:check` / `pnpm format` → Prettier check/write for `src/lib`, `tests`,
    `e2e` and `eslint.config.js` (legacy page components are not bulk-reformatted yet)
  - `pnpm preview` → `vite preview`
- Runtime dependencies [package.json]: React 19, react-router-dom 6,
  i18next / react-i18next, Tailwind v4 via `tailwindcss` + `@tailwindcss/vite`,
  `motion`, `@antv/g6` + `@antv/g6-extension-react` (graph views),
  `@tanstack/react-virtual`, `react-markdown` + `remark-gfm`, `docx-preview`,
  `lucide-react`, `dayjs`, `clsx`, `tailwind-merge`.
- Dev dependencies [package.json]: TypeScript 5, Vite 6,
  `@vitejs/plugin-react`, `@types/react*`, Tailwind v4, ESLint 9 +
  `typescript-eslint` + `eslint-plugin-jsx-a11y` + `eslint-plugin-react-hooks`,
  `eslint-config-prettier`, Prettier 3, Playwright (for `web/e2e` keyboard smokes).
- Vite config [vite.config.ts]: plugins `react()`, `tailwindcss()`; alias `@` → `./src`;
  dev server port 5173 with proxies for `/api/v1`, `/am`, `/assets`, `/logo.png`,
  `/api`, `/webhooks` → `VEGA_DEV_PROXY_TARGET` (default `http://127.0.0.1:8180`).
- TypeScript config [tsconfig.json]: ES2020 target, `moduleResolution: bundler`,
  `jsx: react-jsx`, `strict: true`, `noUnusedLocals: true`,
  `noUnusedParameters: true`, `noEmit`, path mapping `@/*` → `src/*`, includes
  `src` and `vite.config.ts`.
- Workspace file: `pnpm-workspace.yaml` only sets `allowBuilds: esbuild`.
- Container build [Dockerfile]: build context is the repository root
  (`docker build -f web/Dockerfile .`); node:22-slim stage installs with
  `pnpm install --frozen-lockfile`, runs `pnpm build`, then copies `dist/` into
  nginx:1.27-alpine together with `deploy/nginx.conf`.
- Subdirectories:
  - `src/`: application source (pages, components, API clients, i18n, styles) —
    see [./src/README.md](./src/README.md).
  - `tests/`: Node built-in test runner suites for pure modules.
  - `e2e/`: Playwright keyboard/a11y smoke scripts (mock APIs; `VEGA_E2E_MOCK=1`
    runs without credentials or backend; otherwise reads `VEGA_E2E_*` or repo `.env`).
  - `public/`: static assets copied verbatim into the build output.

## Invariants

- Node `>=22.18` is required for `pnpm test` (`node --test tests/*.test.ts`); CI uses
  `actions/setup-node` with `node-version: "22"`.
- The `@` alias in `vite.config.ts` must stay in sync with the `@/*` path
  mapping in `tsconfig.json`; `tsc -b` will reject imports that only Vite resolves.
- `/api/v1` is proxied before `/api` in the dev proxy table; both default to the
  compose nginx on `127.0.0.1:8180`, never directly at vega-api `:8000`.
  `VEGA_DEV_PROXY_TARGET` can point the dev server at another deployment (e.g. remote).
  Production nginx must expose the same prefixes so the app remains same-origin.
- CI web job enforces `pnpm build`, `pnpm test`, `pnpm lint`, `pnpm format:check` and
  the three keyboard smoke scripts in `e2e/` (with mock login/APIs and no backend).
- `eslint.config.js` deliberately keeps `@typescript-eslint/no-explicit-any` off and
  `jsx-a11y/no-autofocus` off (modal/login first-field autofocus is an explicit UX
  decision); `jsx-a11y` recommended rules are otherwise on. Inline disables carry
  rationale comments.
- `format:check` currently covers `src/lib`, `tests`, `e2e` and `eslint.config.js`;
  legacy page/component files remain unformatted to avoid a bulk noise diff (follow-up).
- `tsconfig.json` sets `noEmit`, so `tsc -b` type-checks only; Vite owns the
  bundle. `src/vite-env.d.ts` declares `window.VEGA_HASH_ROUTER` used by the router.
- Single-select controls use `src/ui/SearchSelect` (searchable combobox with keyboard
  support); multi-select controls use `src/components/motion/multi-select` (`MultiSelect`).
  Do not add native `<select>` elements to new UI; QA domain selects have been migrated.
- `VITE_QA_API_BASE` is baked in at build time and defaults to empty, which makes
  qa requests same-origin (they 404 unless that origin also proxies qa-api).
- `VITE_API_BASE_URL` (optional) overrides the API base shown in the node start
  command; when empty it derives from `window.location.origin`.
- Locale packs are dynamically imported by active language (`src/i18n/locales/{zh,en}.ts`);
  pluralized keys use i18next `_one`/`_other` suffixes and callers pass `count`.

## Side Effects

- `pnpm dev` listens on TCP 5173 and forwards `/api/v1`, `/am`, `/assets`,
  `/logo.png`, `/api`, `/webhooks` to `VEGA_DEV_PROXY_TARGET` (default
  `127.0.0.1:8180`), mutating nothing on disk.
- `pnpm build` writes `dist/` and `tsconfig.tsbuildinfo`; the Docker image copies
  `dist/` into the nginx document root.
- The app persists the auth token in `localStorage` under `vega_token` and sends
  it as `Authorization: Bearer`; a 401 redirects to the login page (implemented
  in the `src/` clients — see [./src/README.md](./src/README.md)).

## Verification

- Local gates: `cd web && pnpm install --frozen-lockfile && pnpm build && pnpm test && pnpm lint && pnpm format:check`.
- Keyboard smokes (CI mode, no backend/credentials): `VEGA_E2E_MOCK=1 VEGA_WEB_URL=http://127.0.0.1:5173 node e2e/keyboard-combobox.mjs` (and
  `keyboard-modal-escape.mjs`, `label-aria.mjs`) with `pnpm dev` running. In CI,
  `PLAYWRIGHT_CHANNEL` is unset so bundled Chromium is used; locally the scripts
  default to installed Chrome unless `PLAYWRIGHT_CHANNEL` is set.
- Dev smoke check: `pnpm dev`, open `http://127.0.0.1:5173` with the compose
  stack (nginx on 8180) running.
