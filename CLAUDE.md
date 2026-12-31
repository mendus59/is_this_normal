# IsThisNormal

- Pipeline: Python package `itn` in `pipeline/`; run tests with `cd pipeline && pytest`.
- Site: Astro in `web/`; `npm run build` must pass.
- Artifact IDs follow `pipeline/itn/ids.py`; never invent another format.
- Anything that calls a model API belongs behind the `analyze` command and the `paid`
  GitHub environment. Scheduled workflows must never receive `ANTHROPIC_API_KEY`. The one
  automatic paid run is Analyze after each Ingest: `analyze --unscored --profile economy`
  on Haiku, capped by `vars.AUTO_SCORE_BUDGET` (default $1), off when `vars.AUTO_SCORE` is
  `false` (Patrick's choice, 2026-11-20). Since 2026-12-31 (his ask) the same run also
  checks new citations (`--citations --unchecked`) and writes notes on stretch or improper
  ones (`--cite-notes --unscored`), each capped by `vars.AUTO_CITE_BUDGET` (default $0.25).
  Widen it only with his go-ahead.
- Analysis inputs must be filtered to material dated before the artifact's `as_of` date in
  the data layer, not only by prompt instructions.

## Site summary

`README.md` has a section between `<!-- site-summary:start -->` and `<!-- site-summary:end -->`. A daily job copies it onto this project's card on https://patmendus.com, so it is the public description of the project.

Whenever a change adds, removes or noticeably changes something a user can see or do (a feature, the platforms it runs on, how to get or install it, the main tech), update that section in the same change:

- First line: one sentence saying what the project is, at most 160 characters.
- Then 1 to 6 bullets, one short sentence each, on what it does for the person using it. Lead with the most important.
- Plain text. Links and bold are stripped on the site, and nothing may follow the bullets inside the markers.
- Describe what is on `main` now, not plans.

The `Site summary` workflow checks the section's format on every pull request (`node sync-summaries.mjs --check README.md`, from the site repo's `scripts/`).

## Screenshot

`docs/screenshot.jpg` is retaken from the live app by the `Screenshot` workflow after each deploy and release, and shown in the README and on this project's card on https://patmendus.com. Don't edit it by hand; run the workflow from the Actions tab to refresh it.
