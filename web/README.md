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
- Build scripts [package.json:6-10]:
  - `pnpm dev` → `vite` (dev server on port 5173)
  - `pnpm build` → `tsc -b && vite build` (the CI web gate; no separate lint/test)
  - `pnpm preview` → `vite preview`
- Runtime dependencies [package.json:11-31]: React 19, react-router-dom 6,
  i18next / react-i18next, Tailwind v4 via `tailwindcss` + `@tailwindcss/vite`,
  `motion`, `@antv/g6` + `@antv/g6-extension-react` (graph views),
  `@tanstack/react-virtual`, `react-markdown` + `remark-gfm`, `mammoth`,
  `lucide-react`, `dayjs`, `clsx`, `tailwind-merge`.
- Dev dependencies [package.json:32-40]: TypeScript 5, Vite 5,
  `@vitejs/plugin-react`, `@types/react*`, Tailwind v4.
- Vite config [vite.config.ts:5-23]:
  - plugins: `react()`, `tailwindcss()`
  - alias `@` → `./src`
  - dev server port 5173 with proxies for `/api/v1`, `/am`, `/assets`,
    `/logo.png`, `/api`, `/webhooks` → `http://127.0.0.1:8180`
- TypeScript config [tsconfig.json:1-19]: ES2020 target, `moduleResolution:
  bundler`, `jsx: react-jsx`, `strict: true`, `noEmit`, path mapping
  `@/*` → `src/*`, includes `src` and `vite.config.ts`.
- Workspace file: `pnpm-workspace.yaml` only sets `allowBuilds: esbuild`
  [pnpm-workspace.yaml:1-2].
- Container build [Dockerfile:1-21]: build context is the repository root
  (`docker build -f web/Dockerfile .`); node:22-slim stage installs with
  `pnpm install --frozen-lockfile`, runs `pnpm build`, then copies `dist/` into
  nginx:1.27-alpine together with `deploy/nginx.conf`.
- Subdirectories:
  - `src/`: application source (pages, components, API clients, i18n, styles) —
    see [./src/README.md](./src/README.md).
  - `public/`: static assets copied verbatim into the build output.

## Invariants

- The `@` alias in `vite.config.ts` must stay in sync with the `@/*` path
  mapping in `tsconfig.json`; `tsc -b` will reject imports that only Vite
  resolves [vite.config.ts:8, tsconfig.json:16].
- `/api/v1` is proxied before `/api` in the dev proxy table; both point at the
  compose nginx on `127.0.0.1:8180`, never directly at vega-api `:8000`
  [vite.config.ts:13-20]. Production nginx must expose the same prefixes so the
  app remains same-origin (the `/am` comment explicitly requires this)
  [vite.config.ts:13].
- `pnpm build` is the only enforced check: there is no test or lint script and
  CI runs `tsc -b && vite build` [package.json:8].
- `tsconfig.json` sets `noEmit`, so `tsc -b` type-checks only; Vite owns the
  bundle [tsconfig.json:13].
- `VITE_QA_API_BASE` is baked in at build time and defaults to empty, which makes
  qa requests same-origin (they 404 unless that origin also proxies qa-api)
  [Dockerfile:6-8].

## Side Effects

- `pnpm dev` listens on TCP 5173 and forwards `/api/v1`, `/am`, `/assets`,
  `/logo.png`, `/api`, `/webhooks` to `127.0.0.1:8180`, mutating nothing on disk
  [vite.config.ts:10-21].
- `pnpm build` writes `dist/` and `tsconfig.tsbuildinfo`; the Docker image copies
  `dist/` into the nginx document root [package.json:8, Dockerfile:15,19].
- The app persists the auth token in `localStorage` under `vega_token` and sends
  it as `Authorization: Bearer`; a 401 redirects to the login page (implemented
  in the `src/` clients — see [./src/README.md](./src/README.md)).

## Verification

- Run: `cd web && pnpm install && pnpm build` (type-check + production build; no
  unit-test or lint target exists).
- Dev smoke check: `pnpm dev`, open `http://127.0.0.1:5173` with the compose
  stack (nginx on 8180) running.