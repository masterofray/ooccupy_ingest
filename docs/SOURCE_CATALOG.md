# Source catalog and policy notes

This document explains the 35 portal/aggregator/ATS sources supplied for the integration update. The active registry currently contains **43 entries**: these 35 plus 8 disabled compatibility entries migrated from the earlier repositories.

The registry is deliberately conservative. It is not a blanket legal opinion, and an endpoint being public does not grant permission to republish job content, operate a competing job board, or bypass provider terms. The default use case is a private candidate digest and matching workflow. Every record retains a source name, canonical job-page URL, application URL when supplied, attribution metadata, policy URL, and usage scope.

## Active by default

| Registry id | Access | Endpoint | Schedule / limit | Notes |
|---|---|---|---|---|
| `remoteok` | JSON API | `https://remoteok.com/api` | Hourly; 24 requests/day | Public endpoint. Keep Remote OK attribution and link back to the original posting. |
| `remotive` | JSON API | `https://remotive.com/api/remote-jobs` | Every 6 hours; max 4/day | Feed is delayed (up to 24 hours). Credit Remotive and link to the original. Do not syndicate its postings to third-party job boards. |
| `himalayas` | JSON API | `https://himalayas.app/jobs/api` | Daily; max 5 pages/day; 20 rows/page | Uses `nextCursor`. `guid` is the job page identity; `applicationLink` is the Apply destination. Preserve country and timezone restrictions and Himalayas attribution. |
| `weworkremotely-all` | RSS | `https://weworkremotely.com/remote-jobs.rss` | Hourly; 24 requests/day | Official RSS feed; display source attribution and link back. Category RSS feeds are present as disabled legacy entries. |
| `jobicy-api` | JSON API | `https://jobicy.com/api/jobs` | Hourly; up to 4 pages/run; 24/day | Current API contract uses cursor pagination. Retain Jobicy attribution and source URL. The adapter uses the documented current endpoint, not the older `/api/v2/remote-jobs` path. |

The hourly GitHub workflow is only a scheduler wake-up. Per-source poll intervals and daily request budgets decide whether a provider is actually contacted.

## Remaining sources from the supplied list

These are registered but disabled until their current endpoint, response schema, terms, credentials, and use scope have been checked. `review_required` means the code will not make a request even if `enabled: true` is accidentally set.

| # | Registry id | Access | Endpoint in registry | Current gate / integration note |
|---:|---|---|---|---|
| 6 | `jobicy-rss` | RSS | `https://jobicy.com/jobs/feed` | Disabled because the Jobicy API is preferred for this source group. |
| 7 | `arbeitnow` | JSON API | `https://www.arbeitnow.com/api/job-board-api` | Review provider terms and payload before activation. |
| 8 | `workingnomads` | JSON API | `https://www.workingnomads.com/api/exposed_jobs/` | Review current API availability and payload before activation. |
| 9 | `nodesk` | RSS | `https://nodesk.co/remote-jobs/rss/` | Review feed availability and use terms. |
| 10 | `remoteco` | RSS | `https://remote.co/remote-jobs/rss/` | **Blocked.** Current Remote.co terms prohibit aggregation/copying without express written permission. Do not enable without that permission. |
| 11 | `remotejobslibrary` | RSS | `https://www.remotejobslibrary.com/rss` | Verify exact feed URL and applicable terms. |
| 12 | `remoteyeah` | RSS | `https://remoteyeah.com/rss.xml` | The configured `.xml` endpoint differs from the `.rss` URL supplied; verify live feed before activation. |
| 13 | `remoteonly` | RSS | `https://remoteonly.io/rss` | Verify feed availability and terms. |
| 14 | `seoulstart` | RSS | `https://seoulstart.com/jobs/remote/rss` | Verify feed availability and regional coverage. |
| 15 | `hn-who-is-hiring` | Algolia JSON API | `https://hn.algolia.com/api/v1/search_by_date` | Heuristic parser for monthly HN hiring comments; output must be reviewed for false positives. |
| 16 | `aidevjobs` | RSS | `https://aidevjobs.io/rss` | The supplied source also mentioned REST/MCP; verify exact official endpoints and permission first. |
| 17 | `adzuna` | JSON API | Country-specific `/v1/api/jobs/{country}/search/{page}` | Requires `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`; confirm quota, attribution, and country URL before enabling. |
| 18 | `jooble` | JSON API (POST) | `https://jooble.org/api/{api_key}` | Configure the full regional URL in `JOOBLE_API_URL`; never put the key directly in the committed YAML. Review regional terms and daily quota. |
| 19 | `careerjet` | JSON API | `https://search.api.careerjet.net/v4/query` | Requires `CAREERJET_API_KEY` and `CAREERJET_USER_IP`; uses Basic authentication. Confirm publisher account terms and request parameters. |
| 20 | `findwork` | JSON API | `https://findwork.dev/api/jobs/` | Requires `FINDWORK_API_KEY`; confirm the current token format, endpoint, and terms. |
| 21 | `themuse` | JSON API | `https://www.themuse.com/api/public/jobs` | Verify current API v2 contract, key requirements and content-use terms. |
| 22 | `reed` | JSON API | `https://www.reed.co.uk/api/1.0/search` | Requires `REED_API_KEY`; UK-centric. Confirm remote filters and API license. |
| 23 | `jobspipe` | JSON API (POST) | `https://api.jobspipe.dev/v1/jobs/search` | Credit/metered API, not assumed to be a free unlimited feed. Requires `JOBSPIPE_API_KEY` and budget approval. |
| 24 | `eures` | Web/search page | EURES search-results page | The supplied URL is a search page, not a verified machine-readable API. Keep disabled until a supported API/feed is documented. |
| 25 | `jobtech-sweden` | JSON API | `https://jobsearch.api.jobtechdev.se/search` | Official Swedish job-search API candidate; verify current data contract and remote fields. |
| 26 | `mycareersfuture` | JSON API | `https://api.mycareersfuture.gov.sg/v2/jobs` | Verify current public API contract, access and Singapore-specific constraints. |
| 27 | `nyc-opendata` | JSON/Open Data | `https://data.cityofnewyork.us/resource/kpav-sd4t.json` | Public government dataset; not remote-first. Enable only if public-sector/onsite roles are in scope. |

## Employer-direct ATS connectors

These are **templates**, not global ATS crawlers. Duplicate one entry per employer, replace the board token/tenant/site slug, set `company_name`, verify the employer career page, and use a slow polling interval. Never enable a placeholder URL.

| # | Registry id | Endpoint pattern | State |
|---:|---|---|---|
| 28 | `greenhouse-company-template` | `https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs` | Disabled template; public job board API. |
| 29 | `lever-company-template` | `https://api.lever.co/v0/postings/{site}?mode=json` | Disabled template; public postings API. |
| 30 | `ashby-company-template` | `https://api.ashbyhq.com/posting-api/job-board/{board_name}` | Disabled template; public posting API. |
| 31 | `smartrecruiters-company-template` | `https://api.smartrecruiters.com/v1/companies/{company}/postings` | Disabled; validate access for each employer. |
| 32 | `workable-company-template` | `https://apply.workable.com/api/v3/accounts/{company_slug}/jobs` | Disabled; verify current documented endpoint and tenant access. |
| 33 | `recruitee-company-template` | `https://{company_slug}.recruitee.com/api/offers/` | Disabled template; verify the employer's public offers. |
| 34 | `teamtailor-company-template` | `https://api.teamtailor.com/v1/jobs` | Disabled; requires tenant token with appropriate read scope. |
| 35 | `workday-company-template` | Tenant-specific `/wday/cxs/{tenant}/{site}/jobs` | Disabled; tenant-specific payload and pagination must be verified individually. |

## Eight compatibility entries

The registry also retains eight sources from the older codebase: `4dayweek-legacy`, `authenticjobs-legacy`, `jobspresso-legacy`, three category-specific We Work Remotely RSS feeds, `himalayas-rss-legacy`, and `nodesk-legacy`. All are disabled by default. Prefer the primary source-group connector to avoid duplicate ingestion.

## Policy and use references

These are the provider pages reviewed when preparing the initial defaults. Re-check them before a production release because endpoint contracts and terms can change:

- Remote OK FAQ: <https://remoteok.com/faq>
- Remotive API and usage notes: <https://remotive.com/remote-jobs/api>
- Himalayas API and terms: <https://himalayas.app/api>
- We Work Remotely RSS: <https://weworkremotely.com/remote-job-rss-feed>
- Jobicy Remote Jobs API: <https://github.com/Jobicy/remote-jobs-api>
- Remote.co terms: <https://remote.co/tos>
- Jooble API: <https://jooblehelpcenter.freshdesk.com/en/support/solutions/articles/60001448238-rest-api-documentation>
- Careerjet Publisher API: <https://www.careerjet.com/partners/api/>
- JobsPipe documentation: <https://docs.jobspipe.dev/>

A source marked `verified` means the adapter/endpoint and the narrow personal-digest use have been reviewed for this configuration. It does **not** mean unrestricted redistribution, bulk republication, or commercial syndication is permitted. `redistribution_allowed` remains false for every catalog item.
