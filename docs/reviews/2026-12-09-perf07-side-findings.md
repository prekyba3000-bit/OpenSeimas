# PERF-07 side findings: malformed ids, a zeroed sigma, the RPG layer, the cohort read

2026-12-09. These are the four "Side findings (not changed)" in
`2026-12-09-eval-perf07.md`. The branch is `fix/hero-engine-side-findings`, cut
from `main` (`34dd375`), so it does not depend on PERF-07. Merged into
`fix/eval-stage1` as `1b86bfa`; **on production** since 2026-12-09 ~13:17 (see
Release).

## Recon (§1.8)

- **Production, read through the public API** (`curl`, read-only):
  `GET /api/mps/not-a-uuid` returns **500**. In the leaderboard (141 members) and
  in three sampled profiles, `vote_geometry` and `chrono` are `"unavailable"`
  for every member, and `max_deviation_sigma` / `worst_zscore` are `null`. No
  payload carries `level`, `xp`, `alignment` or `artifacts`.
- **The production database was not queried.** A read-only `psql` against
  `prod.env` was refused by the session's permission policy. Everything below
  rests on the public API and the repository. The API shows the outcome: no
  geometry or chrono figure reaches anyone.
- **Locally**, on a fresh database with all migrations applied, I sent a GET
  with `not-a-uuid` to every route that has an id in its path:

| Route | Before |
|---|---|
| `/api/v2/heroes/{mp_id}` | 500 |
| `/api/mps/{mp_id}` and `/votes`, `/vote-topics`, `/activity`, `/diary`, `/faction-alignment`, `/attendance-trajectory`, `/assets`, `/speeches`, `/supplier-links` | 500 |
| `/api/votes/{vote_id}` (`%s::integer`) | 500 |
| `/api/trust/replies/{mp_id}` | 500 |
| `/api/trust/summary-history/{type}/{id}`, `/api/summaries/{type}/{id}` | 200, empty. Text keys, correct already |
| `/api/trust/methodology/{metric_key}` | text key, not an id |

## 1. A malformed id returns 404, not 500

The dashboard client treats a 500 as retryable. It retries and then shows the
„nepavyko įkelti" toast. `MpProfileView` renders a 404 as „MP not found", and
the query client does not retry it. An id that cannot be a uuid names no
member, so the answer is **404**. It is not 422, because the client would
treat that as a failed load.

- `core.require_uuid(value, detail="MP not found")` parses the id with
  `uuid.UUID` and raises 404 before any query runs. `core.require_int` does the
  same for `vote_id`, and also returns 404 outside the `integer` column's range
  (`2147483648` would otherwise raise a 500 for being out of range).
- The guard is one line at the top of each of the 13 routes. A well-formed id
  is returned in canonical form (lowercase with hyphens), which is the form
  every client already sends.
- Errors keep the existing problem-details body, from `main.py`'s
  `HTTPException` handler.

**Guard:** `tests/test_malformed_ids.py` walks `app.routes`. Every GET route
with a path parameter that is not a declared text key (`entity_type`,
`entity_id`, `metric_key`) must answer 404 with problem-details for
`not-a-uuid`, a quote-injection string, `123` and `2147483648`. A new id route
is covered from the day it is added. Before the fix, all 38 cases of the
first run failed. I added the out-of-range case afterwards, so it has only
been seen passing.

## 2. `COALESCE(sigma, 0)`: it reaches the wire, but nothing feeds it

**It does reach a public payload.** `forensic_breakdown.vote_geometry` travels
on `/api/v2/heroes/{id}`, which is the profile's own endpoint
(`api.ts: /v2/heroes/${id}`). `public_breakdown` strips only `penalty`, so
`max_deviation_sigma` crosses the wire. The client maps it to
`maxDeviationSigma`, and the zod schema already accepts `nullable()`. No
component draws the number. `FlagRow` shows the status and the explanation.

**It shows nothing today.** `mp_vote_geometry` has no writer:
`pipeline/compute_vote_geometry.py` was removed on 2026-11-14, and populating
the table was recorded as a STOP in `empty-tables-audit-2026-09-06.md`. Every
member therefore takes the no-row path, and the API confirms `unavailable`.
The defect was latent. If a row with a NULL sigma had ever landed, the reader
would have seen a measured `0.0`. Through the per-vote table, where sigma alone
decides the status, they would also have seen status „clean".

**The same defect sat one block up.** `chrono` selected
`COALESCE(speed_anomaly_zscore, 0)` and mapped a missing row to `0.0`, so a
member with no z-score would have read **„clean"**, a check that never ran
clearing someone. It is the Benford defect
(`test_benford_unanalysed_is_not_clean.py`) in the next engine, and it is fixed
here too. `amendment_profiles` has no member column on any schema, so this
branch is also unreachable today.

Fixed:
- The SQL no longer wraps sigma or the z-score in `COALESCE`. Python reads both
  with `_opt_float`, so NULL stays None.
- A NULL sigma without a count, or a NULL or missing z-score, leaves the status
  `unavailable`.
- With a count (`mp_vote_geometry`, `anomalous_vote_count NOT NULL DEFAULT 0`),
  the count still decides the status, and sigma travels as `null`.
- On the list path, `_build_geometry_from_row` no longer applies `or 0` either.

**Not fixed, and recorded:**
- **The leaderboard view coalesces as well.** Migration 015 has
  `COALESCE(mvg.max_deviation_sigma, 0) AS geometry_max_deviation_sigma`. A
  `CREATE MATERIALIZED VIEW` in a migration populates the view outside the
  publish gate, and its source table cannot be filled, so I did not redefine
  it here. When the view is next redefined for any reason, this COALESCE
  should go too, and the list then carries null with no further change.
- **phantom-network and `conflict_alerts`** coalesce their counts and risk.
  None of `phantom_network`, `phantom_network_hits`, `phantom_links` or
  `conflict_alerts` exists in any migration, so those branches cannot run.
  `risk_score` and `high_risk_alerts` are also stripped from the wire.

**Guard:** `tests/test_unmeasured_forensics_stay_null.py` (6 tests) checks the
returned values and also the executed SQL: no `COALESCE(<measured column>, 0)`.
All 6 failed before the fix.

## 3. The RPG layer was computed on every request, and is now gone

I confirmed none of it is served. `test_no_verdicts_on_the_wire.py` asserts
that the payload, recursively, has no `alignment`, `level`, `xp`, `artifacts`
or composite keys, and the production payloads agree. Both paths still
computed `xp`, `level`, `_derive_alignment(...)` („True Neutral") and
`_xp_progress(...)` on every profile and every leaderboard row, assigned them
to locals, and never read them. `_award_artifacts` („Gavel of Command",
„Chains of Scandal") had no caller at all.

I removed the three functions, the locals in both paths, and `import math`,
which only they used.

**Guard:** a new test in `test_no_verdicts_on_the_wire.py` asserts that the
three names are absent from `hero_engine`, and that its code, with comments
stripped, assigns no `xp`, `level` or `alignment` and contains no alignment or
artifact vocabulary. It failed before the fix.

**Left in place, recorded:** `int_score` and `sta_score` are also dead locals
in both paths. They are the retired INT and STA dials, and nothing reads them.
`sta_score` is the only production caller of `score_consistency`, and
`test_ingest_integrity.py::test_both_scoring_paths_call_the_same_formula_helpers` asserts
that both paths use that helper. Removing them means retiring the helper and
editing that guard. That is a separate decision, not part of the RPG cleanup.

## 4. Each profile read every member's row; now it reads one aggregate row

**Why the read exists:** every dimension is divided by a cohort maximum, and
on 2026-09-07 the profile and the list disagreed because they computed their
maxima differently. Since then `_fetch_metric_maxima` has read the same rows
as the list (`mp_leaderboard_metrics WHERE is_active`) and reduced them with
the same `_maxima_from_rows`. The result is used only as that aggregate, yet
the query fetched every column of about 141 rows on every profile request.

**Narrowed:** the query is now one row of `MAX(<col>) AS <col>` over the same
`_MAXIMA_KEYS`, plus `MIN(first_vote_date)`, over the same cohort. It still
goes through `_maxima_from_rows([row])`, so list and profile share one column
list and one cohort. The values are equal: counts are never negative, so NULL
cannot set a maximum, and the earliest first vote gives the longest service.
An empty cohort gives one row of NULLs, which maps to 0.0, the same as before.

**Guard:** `test_list_and_profile_agree.py` now runs the engine's own query
against real Postgres. A temporary table named like the view shadows it for
the session. Three new tests:
- The maxima equal the list reduction, with a former member holding every
  maximum, who must not count.
- An empty cohort gives zeros.
- No `SELECT *` runs on the profile path, and the read is an aggregate. This
  one failed before the fix.

The two existing agreement tests fed the engine a fake cursor that returned the
raw rows for any query, so they could never check the query itself. They now
use the same real-Postgres helper, with the same assertions. `_MatviewCursor`,
which nothing uses any more, was removed.

## Charter check

- **§1.1 / §1.4:** two `COALESCE(metric, 0)` removed from the profile read
  path, and the list path no longer zeroes a second time. List and profile
  maxima are identical, and a test now proves it against Postgres.
- **§1.3:** a verdict machine that was computed but not served has been
  deleted.
- **§1.5:** no published figure changes. The maxima are identical. Forensic
  sub-objects are `unavailable` for every member, and that holds before and
  after. No methodology entry is needed.
- **§1.6:** the 500 reached production, but no wrong figure reached a reader,
  so there is no corrections entry.
- **§1.11 (wire):** status codes change from 500 to 404 on malformed ids,
  which the client already handles. `max_deviation_sigma` / `worst_zscore` may
  now be `null`, which the zod schema already accepts. The backend can deploy
  alone.
- **§1.7:** there is no rendered change to audit. The only reader-visible
  change is a malformed profile URL now rendering „MP not found" instead of a
  retry and an error toast. I did not run that page in a browser; the claim
  rests on the client code (`MpProfileView.tsx:472`, `createQueryClient.ts:12`).

## Tests

Backend: **626 passed** (564 + 62: 52 malformed-id, 6 forensic-null, 3
agreement, 1 RPG). It ran on a fresh throwaway Postgres 14 cluster with all
migrations. The system cluster was down and needs sudo, so I started a
user-owned cluster in the session scratchpad on port 54329.

Dashboard: no changes. `tsc --noEmit` clean, **534 passed**, `vite build`
green. The worktree needed `npm ci`, and `VITE_API_URL` set by hand, because
the main checkout's `.env.*` files are untracked.

## Release

`1b86bfa` reached `main` as part of the `fix/eval-stage1` push that shipped
OPS-01 (`bb7b99f`, 13:16 local). That push ran the pre-push hook. My own push
of `1b86bfa` alone had collided with it on the hook's scratch database and was
not retried, because `main` already contained the commit. Render auto-deployed.

- **Before and after**, the leaderboard plus every fifth of 141 members, read
  through the public API before the push and after the deploy: leaderboard
  identical, **29/29** profiles identical. The maxima change and the forensic
  null change move no served figure, as predicted.
- **Malformed ids:** all 13 routes answer 404 with problem-details. They
  answered 500 before; `/api/mps/not-a-uuid` was 500 in the before-snapshot. A
  valid profile still answers 200.
- **Rendered (§1.7):** `open-seimas-dashboard.vercel.app/#/dashboard/mps/not-a-uuid`
  shows „Seimo narys nerastas arba pašalintas iš duomenų bazės." with the
  „Atgal į sąrašą" button, after one request and no retries. Before, it was a
  retried 500 and an error toast. Checked on one host, at desktop width only.

## LT-COPY

None. The only new strings are the existing English problem-details `detail`
values („MP not found", „Vote not found").

## Follow-ups (not done)

- Remove `COALESCE(mvg.max_deviation_sigma, 0)` from `mp_leaderboard_metrics`
  the next time the view is redefined.
- Retire `int_score`, `sta_score` and `score_consistency`, adjusting the
  one-definition guard.
- The phantom-network and conflict-alert code reads tables that exist in no
  migration. It is a candidate for the same removal as the 2026-11-14 engines,
  but the human must approve it, as they did then.
