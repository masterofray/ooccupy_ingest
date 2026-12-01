# Source registry operations

The source registry is the source-control plane for discovery. Avoid hard-coding a one-off URL in Python when an endpoint can be represented declaratively.

## Commands

```bash
# List all entries without contacting providers.
uv run python -m ooccupy_engine.source_admin list

# Validate the registry, credential requirements and source metadata.
uv run python -m ooccupy_engine.source_admin validate

# Perform one bounded diagnostic request to a specific ready API/RSS source.
uv run python -m ooccupy_engine.source_admin probe --only remoteok

# Inspect a gated connector without making a network request.
uv run python -m ooccupy_engine.source_admin list --only careerjet
```

`probe` contacts the selected remote service. Use it deliberately, observe the source's documented limits, and do not probe all 43 records as a routine health check. Disabled, unapproved, or credential-incomplete sources are skipped even when `--include-disabled` is passed. Error messages redact configured secret values and source URLs.

## Add an API or RSS source

1. Read the provider's official API/RSS documentation and terms. Record the exact documentation URL in `policy_url`. Do not treat community endpoint lists as provider permission.
2. Create a unique lowercase `name`. Set `type` to `json` or `rss`, and provide the official endpoint URL.
3. Set `source_group` to a stable portal/provider identifier. All alternate connectors for the same portal (for example API + RSS) should use the same group.
4. Prefer a named adapter already supported by `src/ooccupy_engine/scrapers/rss_json.py`. For a new provider schema, add a small parser branch and a fixture-based unit test. A simple JSON/RSS shape can use `field_map`/`response_path` without a bespoke parser.
5. Add sensible `poll_interval_sec`, `rate_limit_sec`, `max_requests_per_day`, and bounded `pagination.max_pages`. The per-run quota guard reserves capacity for the entire configured page window.
6. Add attribution fields and structured remote scope/country metadata. Preserve both the canonical job page URL and the provider's true application URL when they differ.
7. Keep `enabled: false` and `policy_status: review_required` until a maintainer verifies the actual API contract, terms, attribution, quotas, and output. Only then move to `verified` and deliberately enable it.
8. Add secrets to local `.env` or GitHub Actions secrets. Never commit tokens or key-bearing URLs.
9. Run `source_admin validate`, focused adapter tests, and a single `source_admin probe --only <name>` before enabling the scheduled workflow.

## Important registry fields

| Field | Purpose |
|---|---|
| `name` | Stable identifier used for source health, metrics, and debug logs. Do not rename casually. |
| `type` | `rss`, `json`, or `selenium`. |
| `adapter` | Provider-specific JSON parser. Omit for RSS or use generic `field_map`. |
| `source_group` | Portal identity used to select one collection method and suppress duplicate Selenium fallbacks. |
| `enabled` | Operator switch; setting true does not bypass policy/credential gates. |
| `policy_status` | `verified`, `review_required`, `blocked`, or `unknown`. Only `verified` sources are request-ready. |
| `attribution_*` | Provenance for every digest item and outbound link. |
| `usage_scope` / `redistribution_allowed` | Records the approved use boundary. All current sources default to personal digest and redistribution false. |
| `poll_interval_sec` | Minimum time between scheduled fetches for this source. |
| `max_requests_per_day` | Provider budget tracked by UTC day in `source_health`. |
| `pagination` | Cursor/page/offset parameters and a strict max-page bound. |
| `url_env` / `requires_env` / `requires_env_all` | Environment-backed endpoint and credential requirements. Only variable names appear in diagnostics. |
| `field_map` / `response_path` | Generic JSON payload mapping. Use a provider adapter where nesting or semantics are more involved. |

## API/RSS-first rule

When an API or RSS connector declares a `source_group`, an enabled Selenium connector with the same group is suppressed. The check uses the **whole registry**, not only sources that happen to be pollable in the current run. Therefore, temporary quota exhaustion, circuit-breaker state, or a disabled alternate RSS connector will not trigger browser scraping for that portal. Selenium remains available for genuinely browser-only portals that have no API/RSS connector group.

Do not make source_group depend on hostnames automatically: some portals expose different hostnames for their API and career page. Explicit stable group IDs are easier to audit and debug.

## Debugging and persisted source state

The Neon `source_health` row for each source stores:

- last attempt/success/failure timestamps and HTTP status;
- consecutive failures and circuit-open deadline;
- ETag and Last-Modified validators for conditional requests;
- cursor state, pages fetched, request count, last latency, and last item count;
- UTC calendar-day request count for provider quotas.

The pipeline passes this state back into the scraper. A `304 Not Modified` response is treated as a successful no-change fetch. A cursor is only resumed when that source explicitly sets `pagination.resume_cursor: true`; for feeds that should start from the latest head every run, keep it false.

Useful debugging sequence:

```bash
uv run python -m ooccupy_engine.source_admin list --only himalayas
uv run python -m ooccupy_engine.source_admin validate --only himalayas
uv run python -m ooccupy_engine.source_admin probe --only himalayas
uv run python -m ooccupy_engine.source_admin quality --only himalayas --limit 30
uv run python -m ooccupy_engine.pipeline --dry-run --trigger local
```

Inspect structured source metrics in the Actions log, the `source_health` row in Neon, `artifacts/dry_run_jobs.json`, and the uploaded `artifacts/` bundle. Never enable verbose HTTP wire logging with production credentials.

## Employer ATS targets

Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, Teamtailor, and Workday entries are templates only. Duplicate the appropriate entry, replace every placeholder with an employer-specific board token/tenant/site, use the employer career URL for attribution, set a source_group unique to the employer (for example `acme-greenhouse`), and validate that the posting endpoint returns public jobs. Do not perform tenant discovery by brute force.


## Historical quality and schema drift

Use `uv run python -m ooccupy_engine.source_admin quality` to inspect the last quality runs across all sources, or add `--only <source> --limit 50`. The public operator endpoint is `GET /source-quality?source=<name>&limit=30` and requires the ingestion Bearer key. The private assistant equivalent is `GET /assistant/source-quality` and requires `X-Applier-Key`.

Quality run rows include assessed, valid and rejected counts; average quality score; issue counts; source-payload schema signature; and drift state. `unknown` means no prior signature was available, `stable` means the observed set of payload keys did not change, `changed` means it did, and `degraded` marks a changed signature together with a low average quality score. Investigate changed/degraded sources before changing parser code or re-enabling a quarantined source.
