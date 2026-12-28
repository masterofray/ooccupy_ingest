# OOCCupy source catalog and operating notes

This file explains the active and intentionally gated sources in `config/sources.yaml`. A configured source is not automatically a guaranteed source: check `artifacts/source_diagnostics.json` after each run. Never infer successful ingestion from a green workflow badge alone.

## Source failure health and Jooble 403

Before deploying the updated Neon Functions, apply `sql/migrations/009_source_health_failure_classes.sql` once to the existing database (Neon SQL Editor or `psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f sql/migrations/009_source_health_failure_classes.sql`). The migration adds `last_failure_class` and `circuit_cooldown_sec`, which are read by `/source-health` and written by `/ingest`. The GitHub ingestion workflow does not silently run database migrations.


| Source | Readiness | Query / region behavior | Notes |
|---|---|---|---|
| Remote OK | Public JSON API | Full remote feed | Retain original listing URL and required source attribution. |
| Remotive | Public JSON API | Full remote feed | Its feed can be curated/rate-limited; keep the original link and attribution. |
| Himalayas | Free public JSON API; no key required | Search by profile keyword and `country=ID`, up to two pages per query | Read country/timezone restrictions. Use `applicationLink` unchanged for Apply and credit Himalayas in the private app. Do not syndicate its records to another job aggregator. [Official API docs](https://himalayas.app/api). |
| We Work Remotely | Public RSS | All remote postings | The official RSS page explicitly permits feed use with attribution. Preserve the WWR listing link and route Apply through WWR. Its API terms also contain restrictions on copying/storing data, so keep the use private and check the current policy before using a persistent or public mirror. [RSS feed](https://weworkremotely.com/remote-job-rss-feed) · [API terms](https://weworkremotely.com/api-terms-and-guidelines). |
| Jobicy | Public JSON API; no key required | `geo=apac,anywhere`, profile-derived tag alternatives, cursor pagination | Up to 100 jobs/page, but the public feed has a 7-day window and a publication delay. Location text is normalized into country/region metadata where possible. Keep Jobicy attribution and apply URLs. [Official API](https://github.com/Jobicy/remote-jobs-api). |
| RemoteYeah | Public RSS; no key required | All remote engineering jobs | Added as owner-approved personal RSS consumption. Preserve source attribution and original URLs. Feed is documented by RemoteYeah as free and public; re-check terms if changing from personal digest to redistribution. [Official feeds](https://remoteyeah.com/rss-feeds). |
| Dev Remotely | Public RSS; no key required | Worldwide technical feed, skills include AI/ML, data and Python | A focused worldwide remote feed; preserve source and original links. [Official feeds](https://devremotely.com/feeds). |
| Arbeitnow | Public JSON API; no token | Full feed, up to 300/page | Europe-focused, so results may be low for an Indonesia-based search. `ARBEITNOW_API` is an optional URL override, not a required secret. If it is absent from a GitHub Actions job, the collector and registry validator use the static URL from `config/sources.yaml`; the validation workflow passes the repository Variable when present. [API docs](https://www.arbeitnow.com/blog/job-board-api). |
| Adzuna | Requires `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | Profile-derived keywords; currently `gb` region | UK endpoint; it does not provide local Indonesia coverage through this configuration. Response is parsed from `results`. [API docs](https://developer.adzuna.com/docs/search). |
| Findwork | Requires `FINDWORK_API_KEY` | Up to four profile-derived `search` queries | Uses `Authorization: Token ...`; `FINDWORK_LINK` is an optional endpoint override. Verify account quota/current terms. `owner_approved` means owner-approved private-digest use, not provider endorsement. [Developer docs](https://findwork.dev/developers/). |
| Reed | Requires `REED_API_KEY` | Up to four profile-derived `keywords` queries; UK only | Basic auth uses key as username and empty password. The API response is a top-level JSON list. [API docs](https://www.reed.co.uk/developers/jobseeker). |
| Jooble | Requires `JOOBLE_API_URL` Secret | Indonesia regional API, profile-derived `remote ...` query, two pages/query | Free tier is 100 requests/day per country-specific key and resets at midnight UTC. Current config polls every 6 hours, up to four queries × two pages per run (max 8 requests/run). Set the Secret to the complete regional URL, e.g. `https://id.jooble.org/api/<KEY>`. Never print it. [Official API docs](https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation). |

### Enabled versus intentionally gated legacy sources

The following records remain in `config/sources.yaml` as explicit connectors; they are not deleted. A disabled flag or policy gate is not a judgement that the portal is useless. It means the endpoint, current reuse permission, location semantics or account requirements need confirmation before an automated collector starts making requests.

| Source | Current status | Reason / next step |
|---|---|---|
| Working Nomads | `enabled: false`, `review_required` | The old `/api/exposed_jobs/` endpoint is not backed by a current official developer contract in this repo. Working Nomads' free seeker access is not the same as an API licence. Do not treat a discovered backend endpoint as permission. Use its free job board and alerts manually until the API terms are confirmed. [FAQ](https://www.workingnomads.com/faq). |
| NoDesk | `enabled: false`, `review_required` | The older RSS path in the repo is not yet verified. NoDesk has free editorial/newsletter content, but that alone does not establish a supported scrape endpoint. |
| Jobspresso | Not integrated | Its worldwide and Asia-Pacific pages are useful for manual searches. Its Terms grant only temporary personal, non-commercial viewing and prohibit copying/transferring materials; therefore this app must not ingest the listings using Playwright or an undocumented feed. [Worldwide jobs](https://jobspresso.co/remote-jobs-worldwide/) · [Asia-Pacific jobs](https://jobspresso.co/remote-jobs-asia-pacific/) · [Terms](https://jobspresso.co/terms-and-conditions/). |

## Free remote-job search options for an Indonesia-based candidate

These are useful starting points, not guarantees that every listing accepts applicants residing in Indonesia. “Remote” can still mean remote only within a country, tax jurisdiction, or time zone. Check the job's country eligibility, employment type, overlap hours, and right-to-work requirements before investing time in an application.

- **Integrated public feeds/APIs:** [Himalayas](https://himalayas.app/jobs), [Jobicy](https://jobicy.com/jobs), [Remote OK](https://remoteok.com/), [Remotive](https://remotive.com/remote-jobs), [We Work Remotely](https://weworkremotely.com/), [RemoteYeah](https://remoteyeah.com/), and [Dev Remotely](https://devremotely.com/). These are free to browse; the repository uses the documented public API/RSS paths where available and preserves source/application links.
- **Jooble:** [Indonesia job search](https://id.jooble.org/) plus the regional API when `JOOBLE_API_URL` is configured. The free API quota is 100 requests/day per country-specific key; this project reserves no more than eight requests per run.
- **Manual worldwide/APAC searches:** [Jobspresso Worldwide](https://jobspresso.co/remote-jobs-worldwide/) and [Jobspresso Asia-Pacific](https://jobspresso.co/remote-jobs-asia-pacific/). Do not import/copy those pages into the app because its current terms restrict copying and transferring listing content.
- **Manual additional board:** [Working Nomads](https://www.workingnomads.com/jobs) remains a free job-seeker search/alert option, but its old undocumented `/api/exposed_jobs/` endpoint is not enabled as an automated collector.

Do not assume “worldwide” includes Indonesia without reading the employer's actual eligibility statement. A role labelled APAC may still exclude Indonesia, and a “remote” role may require residence in the US, UK, EU, or another country.
| Remote.co | `blocked` | Its current terms prohibit aggregation/copying without express consent. |
| Remote Jobs Library, RemoteOnly, SeoulStart, AI Dev Jobs, Jobspr​esso legacy RSS | `review_required` or legacy | Kept in the registry but not polled until their current official feeds, reuse permissions and regional coverage are verified. |
| Careerjet | `enabled: false`, `review_required` | Requires API key, valid user IP, user agent and referer. Configure `CAREERJET_API_KEY`, `CAREERJET_USER_IP`, and `CAREERJET_REFERER`; confirm publisher account and personal-digest permission. |
| JobsPipe | Disabled / metered | Not a free public feed. Do not enable unless its request credits/billing are understood. |

## Playwright browser collector is retained and active in the pipeline

Playwright is an optional dependency installed by the GitHub Actions ingestion workflow (`uv sync --extra browser` plus Chromium installation). `pipeline.py` invokes the Playwright collector for every ready source with `type: playwright`; it is separate from the Selenium collector and is not removed or disabled.

The backend is intended for public company career pages or job-board pages where the site owner permits automated retrieval and no official API/RSS exists. It supports:

- schema.org `JobPosting` JSON-LD plus optional CSS card selectors;
- bounded pagination (maximum five same-host pages), bounded scrolling, request pacing and deduplication;
- explicit hostname allowlists, so redirect or next-page links cannot send the browser to arbitrary sites;
- CAPTCHA, login, access-denied and rate-limit detection; a screenshot and failure diagnostic are produced, and the collector stops rather than bypassing the block.

No general-purpose `type: playwright` target is enabled by default because the already active remote boards have official API/RSS feeds, and some portals explicitly prohibit copying/scraping. Do not use Playwright as a way to evade a site's terms or technical protections. For an employer career site, add a source entry only after confirming its rules permit it. A ready-to-copy example lives in `config/playwright_source.example.yaml`.

## Why LinkedIn, Indeed and Monster are not scraped

They are not configured as general-purpose public job-search API sources. Do not add browser scraping or anti-bot bypass for them. LinkedIn's API terms restrict storing/transferring content obtained by scraping/crawling outside its APIs ([LinkedIn API terms](https://developer.linkedin.com/legal)). Indeed prohibits automated bot/scraper/agent access without express written permission ([Indeed terms](https://www.indeed.com/legal?hl=en)). Monster's terms prohibit data mining, robots, spiders and similar extraction ([Monster terms](https://www.monster.com/inside/terms-of-use)). Use approved partner integrations or employer ATS career pages/APIs where permitted.

## Candidate profile queries

The pipeline loads `CANDIDATE_PROFILE_FILE` (default `config/candidate_profile.yaml`). `target_titles` feeds deterministic matching. The root-level `search_terms` list also drives source query parameters. To limit API calls, `candidate_search_terms()` chooses up to four representative terms spanning data science, machine learning, AI/LLM and data engineering. Findwork, Reed, Adzuna and Careerjet accept these terms through their configured query parameter. Arbeitnow and other full-feed sources are downloaded and then scored locally.

## Diagnostics

Every run writes `artifacts/source_diagnostics.json`. Inspect each source's `status`, `reason`, `missing_environment`, `http_status`, `item_count`, `request_count`, `pages_fetched` and `query_count`. Expected states include `success`, `empty_results`, `failed`, `missing_environment`, `policy_review_required`, `disabled_in_registry`, `skipped_poll_interval`, `skipped_daily_quota` and `skipped_circuit`.

A valid HTTP response with an empty array at the documented response path is a successful empty feed, distinct from malformed JSON/XML or a response whose documented item container disappeared. Schema drift is recorded as `response_shape` and opens a cooldown; access-denial HTML is `access_denied`. Inspect `artifacts/source_diagnostics.json` for source status, HTTP status, failure class, cooldown, request count, parsed response count, and sanitized reason.

A partial source failure remains visible as `DEGRADED_PARTIAL_SOURCE_FAILURE` in diagnostics and the Actions summary. It does **not** fail the workflow when successful coverage meets `[source_health] min_successful_coverage` (default `0.50`); the default minimum can be overridden with `MIN_SUCCESSFUL_SOURCE_COVERAGE`. It exits 3 when coverage is below the threshold. A human-review browser wall uses the same coverage rule, while retaining `needs_human` and screenshot diagnostics. The pipeline still fails when there are no ready sources, all attempted sources fail, no source was polled, the result is empty under the existing empty-results policy, or Neon ingestion itself fails. Valid empty and 304/not-modified responses count as successful source checks, but do not add jobs.

HTTP retry policy is bounded: only transport failures, 408, 425, 429 and transient 5xx are retried; 400/401/403/404/410/422 are permanent and are not retried. Retry-After is honored up to the in-run wait cap; longer delays defer the source through the persisted circuit cooldown. Browser collectors stop on login/CAPTCHA/access walls and never bypass them. There is no Jooble browser fallback: the registry has no separately configured, policy-approved alternative for the same Jooble coverage, so the engine continues with independent feeds instead. Check `skipped_poll_interval` and `skipped_daily_quota` before interpreting a source as broken. Jooble is capped at 100 requests/day per country-specific key; the repository reserves up to eight initial requests/run for its four queries × two pages and reserves retry headroom in the scheduler.

**Jooble regional host mismatch (`jooble.org` vs `id.jooble.org`):** For the configured Indonesia source (`country_codes: [ID]`), `JOOBLE_API_URL` must use the exact format `JOOBLE_API_URL=https://id.jooble.org/api/<your-key>`. Generic `https://jooble.org/api/<key>` (US) or other country hosts (e.g., `uk.jooble.org`) are intentionally rejected to preserve regional API-key isolation. If diagnostics report `issue: wrong_country_host`, update the `JOOBLE_API_URL` GitHub repository secret with your Indonesia regional endpoint and key—do not change `country_codes` or weaken host validation.

**Jooble HTTP 403:** Jooble's official API documentation defines 403 as an invalid or missing API key and requires a country-specific key for the corresponding regional domain. For the configured Indonesia source, `JOOBLE_API_URL` must be a complete HTTPS URL of the form `https://id.jooble.org/api/<KEY>`. The registry validates URL structure and regional host without logging the key. A structurally valid URL cannot prove that the key is active; if the request still receives 403, check that the GitHub Secret contains the current active Indonesia key, has no extra whitespace, and has not been revoked. After correcting the secret, the six-hour source circuit will expire naturally. To intentionally clear only the Jooble cooldown after verifying the corrected secret, run this SQL in Neon:

```sql
UPDATE source_health
SET consecutive_failures = 0,
    circuit_open_until = NULL,
    circuit_cooldown_sec = 0,
    last_failure_class = NULL,
    last_error = NULL
WHERE source = 'jooble';
```

Do not run it to force repeated requests against a still-failing key. Do not retry, rotate identity, or scrape around the denial. [Official Jooble REST API docs](https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation).

## AI provider path for ingestion and job application

The agent uses the authenticated vLLM notebook gateway as its primary inference path when configured. If it is not configured, the agent runs cloud-only; if it becomes unavailable during a run, the agent disables it for the remainder of that run and switches to configured cloud providers. The cloud generator follows `provider_order` (default `gemini, openrouter, xai, ollama` in the packaged config; the local primary is handled separately). `OPENROUTER_MODEL=openrouter/free` uses OpenRouter's free-model router. Free OpenRouter variants are limited to 20 requests/minute and 50/day on accounts with less than USD 10 in lifetime purchased credits; a larger cap requires purchases, so do not rely on that for a no-cost setup. [OpenRouter free models and limits](https://openrouter.ai/collections/free-models).

The packaged Gemini default is `gemini-3.8-flash`, which Google currently documents as a stable model with a no-charge Free Tier. Actual RPM/TPM/RPD limits vary by Google project/model/account and must be checked in AI Studio. Google states that Free Tier prompts may be used to improve its products; avoid sending unnecessary personal identifiers or sensitive candidate material to cloud providers, and prefer the private vLLM path where possible. [Gemini 3.8 Flash model and pricing](https://aistudio.google.com/docs/models/gemini-3.8-flash).

Cloud quotas can still be exhausted or unavailable for an individual account. The agent reports provider failures rather than fabricating successful evaluation. Job application submission continues to be independently governed by the three explicit opt-ins, kill switch, confidence/constraint checks, ATS allowlist and duplicate/cap controls.

## Neon persistence diagnostics and recovery behavior

The Python worker writes `artifacts/neon_ingest_report.json` for every live ingestion run. Job chunks are uploaded independently with per-request idempotency keys. Source-health metrics and source errors are sent once in a separate metadata-only request after the job chunks; a source-health metadata validation failure therefore does not reject the first batch of jobs. The report distinguishes expected/successful job batches, failed batches, metadata persistence, safe HTTP status/SQLSTATE/request IDs, and inserted/received counts. It never records Authorization headers or credential-bearing request URLs.

A failed job batch remains a real persistence failure and keeps the workflow non-zero. The uploader continues later independent batches and records the failed batch's job IDs and operational response details so the affected records can be investigated. It does not silently mark the run fully persisted. Source metadata failure is reported separately as a warning because it does not mean the job records failed to persist.

`[neon] assistant_timeout_sec` (default 120, clamped 20–300; environment override `NEON_ASSISTANT_TIMEOUT_SEC`) controls the assistant digest request independently from the 20-second ingestion timeout. The `assistant/digest` request is non-idempotent: the client makes one attempt and does not replay it to a fallback endpoint after an ambiguous timeout, because the server may have completed and persisted the digest after the client stopped waiting. The pipeline records the failure separately; already-persisted job ingestion is not rolled back or reclassified as a batch failure.

Inspect `artifacts/neon_ingest_report.json` before rerunning. For an HTTP failure, use `status_code`, `sqlstate`, `response_error`, `retryable`, and `request_id` to distinguish a validation/constraint problem from a transient server error. Never add tokens or raw request URLs to issue reports. A retryable transient ingestion POST reuses its original idempotency key for the bounded in-call retry; permanent errors are not blindly retried.
