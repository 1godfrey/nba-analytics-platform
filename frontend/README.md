# frontend

A static page that shows the NBA leaderboards. The browser fetches the public
JSON export (`v1/leaderboards.json` on CloudFront, written daily at about 09:46
America/Chicago by the Snowflake task `EXPORT_LEADERBOARDS`) and draws it. No
server, no API and no secrets.

```text
Snowflake ─► S3 (private) ─► CloudFront /v1/leaderboards.json ─► this site (Vercel)
```

Built with Vite, React, TypeScript and `d3-scale`. Each board is a ranked bar
chart (value at the bar tip), with a tooltip on hover and keyboard focus and a
**Table** view that also shows games played. Light ("maple court") and dark
("arena night") follow the system setting.

**Look and motion** (all in `src/styles.css`):
- Each statistic has its own accent color on every tab (validated categorical
  palette; points is always blue, rebounds always orange, ...). Accents color
  marks only (bars, badges, stripes, glows); text stays in the text colors.
- Cards rise in one after another, bars grow from the baseline while their
  numbers count up (`useCountUp`), a highlight sweeps each bar once, the
  leader's rank chip pops, the tab pill springs to the selected period, and a
  basketball bounces while loading.
- `prefers-reduced-motion: reduce` turns all of it off (final values at once).

## Run locally

Node 20.12 or newer (CI and Vercel use Node 22, see `.nvmrc`).

```bash
cd frontend
npm ci          # with Node 20.12 / npm 10.5 use: npx -y npm@10.9 ci  (npm 10.5 bug)
npm run dev     # http://localhost:5173
```

| Command | What it does |
|---|---|
| `npm run dev` | Dev server with hot reload, reading the live CloudFront JSON. |
| `npm test` | Unit and component tests (Vitest, jsdom). Runs through `scripts/vitest.mjs`, which fixes a Windows drive-letter case problem (a terminal starting in `c:\` made every suite fail). Prefer it over `npx vitest`. |
| `npm run lint` / `npm run typecheck` | ESLint / TypeScript. |
| `npm run build` | Production build to `dist/`. `npm run preview` serves it. |

`VITE_DATA_URL` overrides the JSON URL at build time (see `.env.example`). It
is public, not a secret. If you change its host, also change `connect-src` in
the Content-Security-Policy in `vercel.json`, or the browser will block the
request.

## Data contract

`src/data.ts` validates the document against `schema_version` `"1"` (types in
`src/types.ts`) and ignores fields it doesn't know, because v1 only ever gains
fields. Any other `schema_version`, or a malformed document, shows an error
with a **Try again** button instead of a broken page. Unknown periods or
stats still render, with readable labels.

## Deploy (Vercel, one-time setup by the owner)

Vercel builds from GitHub through its own integration. GitHub Actions only
runs checks (`.github/workflows/frontend.yml`) and holds no Vercel token.

1. Sign in at vercel.com with GitHub. Create a Hobby (free) account.
2. **Add New → Project →** import `nba-analytics-platform`. Grant the Vercel
   GitHub app access to **only this repository**.
3. Settings on the import screen:
   - **Root Directory:** `frontend`
   - **Framework Preset:** Vite (detected; `vercel.json` also sets it)
   - Build command, output directory and install command come from
     `vercel.json` (`npm run build`, `dist`, `npm ci`). Leave them as they are.
   - **Node.js version:** 22.x (Project Settings → Build and Deployment).
   - No environment variables are needed.
4. **Deploy.** Production deploys follow `main`; every pull request gets a
   preview URL.

`vercel.json` also:
- skips a build when nothing under `frontend/` changed since the last
  successful deployment (`ignoreCommand`, comparing with
  `VERCEL_GIT_PREVIOUS_SHA`). With no earlier deployment, or when that commit
  isn't in Vercel's shallow clone, it always builds. (Comparing only with
  `HEAD^` skipped the first deploy, because the newest commit on `main` was a
  release-please merge.)
- sets security headers (CSP allowing data only from the CloudFront host,
  `nosniff`, no framing) and long caching for the hashed files in `assets/`.

## Notes

- The JSON is cached by CloudFront for 5 minutes, so the page shows the new
  day's data a few minutes after the 09:46 export.
- Stat accents are the dataviz reference categorical slots 1-7 (light and
  dark steps). Both sets pass the palette validator; in light mode four slots
  are under 3:1 against white, which is allowed because every bar has a
  visible value label and the table view.
- The selected period is kept in the URL (`#period=season_per_game`), so a
  link opens the same tab.
