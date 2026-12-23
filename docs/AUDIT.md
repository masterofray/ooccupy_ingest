# OOccupy Engine application automation audit

**Audit date:** 2026-12-20  
**Audited source:** uploaded `OOCCUPY_ENGINE.zip`, extracted to a working copy.  
**Scope:** `src/ooccupy_engine/jobapply`, `agentic`, `captsolver`, configuration, notebook, CI workflow, SQL schema, and tests.

This audit records the repository state *before implementation changes*. The supplied issue list was treated as hypotheses and checked against the source tree and runnable tests.

## Verified findings

| Claim / area | Finding | Evidence |
|---|---|---|
| Automatic submission path | **No browser code path clicks an ATS Submit button.** `fill_application_form()` explicitly returns before submit. The only `submitted_confirmed` path is a human `input()` prompt after the browser fill and the confirmation is recorded based on that self-report, not page evidence. | `src/ooccupy_engine/jobapply/browser_fill.py`, `fill_application_form()` and `run_browser_fill()`; `rg -n 'submit|input\(' ...` |
| Hard-coded submitted count | **True for the planning output.** The `plan` command emits `"applications_submitted": 0`. The `fill` command has a separate human-confirmation count. | `src/ooccupy_engine/jobapply/__main__.py`, `_command_plan_async()` output object and `_command_fill_async()` |
| Workflow invokes fill | **The ingest workflow does not call the `fill` command.** It runs `plan` and optionally `agent`, then uploads artifacts. There is no `fill` step in `ingest.yml`. | `.github/workflows/ingest.yml`, jobapply bridge steps around `Run jobapply plan` and `Run jobapply Ollama Agent` |
| CI browser support | `fill` is an interactive browser flow by default: visible Chromium and a blocking `input()` confirmation. The existing workflow does not call it. Playwright is already declared in a separate optional `browser` extra; the original workflow did not install that extra or invoke the fill command. | `pyproject.toml`; `src/ooccupy_engine/jobapply/browser_fill.py`; `.github/workflows/ingest.yml` |
| Ollama exposure | **True and security-sensitive.** Notebook cell 15 launches Ollama with `OLLAMA_HOST='0.0.0.0:11434'` and `OLLAMA_ORIGINS='*'`. Notebook cell 18 directs the public `cloudflared` tunnel at `http://127.0.0.1:11434` directly, with no bearer-token gateway in between. | `notebooks/ooccupy_agentic.ipynb`, cells 15 and 18 |
| Grok / xAI in jobapply | **Not supported by the jobapply provider factory.** `make_generator()` creates OpenRouter, Gemini, and optionally Ollama providers only. Workflow environment variables for XAI exist in a separate Neon Functions deployment environment, not in the jobapply provider implementation/config. | `src/ooccupy_engine/jobapply/coverletter.py`, `make_generator()`; `src/ooccupy_engine/configs/jobapplyconf.py`; `.github/workflows/ingest.yml` |
| Planner title-exclusion test | **The named test passes in the uploaded repository snapshot.** It asserts that a high-but-not-rescue-threshold score with a non-matching title is excluded. | `tests/test_jobapply.py::test_planner_excludes_no_title_match`; focused test run: `60 passed` |
| DATABASE_URL validation | **No PostgreSQL DSN scheme validation exists at configuration load.** `_resolve_db_url()` returns the first nonempty `DATABASE_URL` / `NEON_DATABASE_URL` value unchanged. `Database.connect()` only checks for nonempty input before passing it to asyncpg. The `agent` path separately skips values not starting with `postgresql://` or `postgres://`, but does not fail loudly. | `src/ooccupy_engine/configs/jobapplyconf.py`, `_resolve_db_url()` and `load_config()`; `src/ooccupy_engine/jobapply/database.py`, `Database.connect()`; `src/ooccupy_engine/jobapply/__main__.py`, `_command_agent_async()` |
| Database application statuses | Existing SQL `applied_jobs` status constraint only accepts `applied`, `interview`, `offer`, `rejected`, and `withdrawn`. A separate status model/table will be needed for `NEEDS_HUMAN`, dry-run, and unconfirmed states rather than writing invalid values to this existing constrained column. | `sql/schema.sql`, `applied_jobs_status_check`; `src/ooccupy_engine/jobapply/database.py` |
| Health / strict mode | No consolidated run-health verdict or strict-mode exit policy was found in the jobapply CLI. Failures in DB setup / provider calls can be fail-soft and the planning command can return success with degraded artifacts. | `src/ooccupy_engine/jobapply/__main__.py`; `src/ooccupy_engine/jobapply/planner.py`; `src/ooccupy_engine/jobapply/coverletter.py` |
| Logging | `jobapplyconf.py` and `configs/__init__.py` both call `configure_logging()` for the same package logger. `LOG_LEVEL` is read, but console `print()` calls do not consistently flush and stdout/stderr are separate streams. | `src/ooccupy_engine/configs/jobapplyconf.py`; `src/ooccupy_engine/configs/__init__.py`; `src/ooccupy_engine/configs/logger.py`; CLI output calls |
| CAPTCHA handling | `browser_fill.py` currently invokes the `captsolver` cascade and stealth preparation when CAPTCHA detection is positive, and prints an instruction for manual resolution if the automated cascade reports failure. The submit flow needs to stop and persist `NEEDS_HUMAN`; it must not rely on CAPTCHA-solving or stealth/evasion. | `src/ooccupy_engine/jobapply/browser_fill.py`, `fill_application_form()`; `src/ooccupy_engine/captsolver/` |

## Test baseline

Commands were run against the unmodified extracted source.

1. Focused jobapply and browser-fill tests:

```text
PYTHONPATH=src python -m pytest -q tests/test_jobapply.py tests/test_browser_fill.py
............................................................             [100%]
60 passed in 0.27s
```

2. Full suite:

```text
python -m pytest -q
```

**Did not complete collection.** Seven test modules fail during import because the runtime does not have `selectolax` installed; this prevents text/HTML utility re-exports and raises import errors such as `cannot import name 'canonicalize_url' from 'ooccupy_engine.utils'`. The project declares `selectolax>=0.3.26,<1` as a required dependency in `pyproject.toml`, but this environment cannot install it: PyPI access from the container failed with DNS/network errors. This is an environment/dependency issue in this run, not evidence that the tests themselves fail.

## Claims not independently verifiable from this archive

- The claimed historical CI log events (stale model names returning 404, an HTTPS function URL being supplied as `DATABASE_URL`, and a digest with all scores equal to zero) cannot be confirmed because CI logs / workflow run artifacts were not included. The current code does confirm that model names are configurable and that DATABASE_URL is not validated as a DSN.
- The actual availability, permissions, and quota state of Gemini, OpenRouter, xAI, Ollama, Neon, GitHub repository variables, and the linked CV cannot be tested without the user's credentials / live services. No secrets were present or used during this audit.
- Real ATS behavior, acceptance by any employer, ToS permissions, and confirmation pages cannot be established with repository inspection. This project will use local fixtures only for tests.

## Implementation guardrails

- CAPTCHAs, login walls, bot-defense screens, sensitive questions, unresolved required fields, and missing application evidence must stop submission and result in a human-required or unconfirmed state as appropriate. This implementation will not defeat CAPTCHAs, evade bot defenses, or use stealth tactics to bypass access controls.
- Application submission remains disabled unless all three opt-ins are present, and the kill switch always wins.
- Job-page content is untrusted data. LLM output will be constrained to mapping or drafting; only deterministic application code may select a configured ATS adapter and perform form actions.
- Tracker intent is persisted before the final click. Without an explicit confirmation signal, the application is not recorded as applied.
- No real employer site will be contacted by automated tests.

## Implementation report (2026-12-20)

The changes below were made after the baseline findings above. Tests use local HTML fixtures only; no production ATS URL was opened and no real application was submitted.

### Implemented

- Added a submitter state machine for OPEN, DETECT_BLOCKERS, FILL, VALIDATE, PRE_SUBMIT_SCREENSHOT, SUBMIT, VERIFY, and RECORD. Deterministic ATS adapters support Greenhouse, Lever, and Ashby. Unknown ATS hosts, non-HTTPS destinations, CAPTCHA/bot-defense screens, login walls, unknown required questions, protected questions without explicit pre-approved answers, and missing required resume/field validation stop safely for human review.
- Added the three independent submission opt-ins (`[jobapply.submit] enabled`, `JOBAPPLY_ALLOW_SUBMIT=true`, and `--submit`), the `artifacts/jobapply/STOP` / `JOBAPPLY_KILL=true` kill switch, configured ATS allowlist, threshold, per-run/per-day caps, and fixed inter-submission delay. A dry run remains the default.
- Added tracker and Neon `application_attempts` idempotency ledgers. Intent is written before the final click. Submission confirmation is recorded only with page text/URL evidence; absence of evidence produces `SUBMITTED_UNCONFIRMED`, not an applied-job record.
- Removed CAPTCHA-solver and stealth invocation from the application fill path. CAPTCHA and bot-defense detection is now a stop condition; human review is required.
- Added a provider abstraction with Gemini, OpenRouter, xAI Grok, and Ollama failover, per-run disabling for fatal provider errors, sanitized error excerpts, JSON schema validation, and one retry. Provider models/endpoints are configuration/environment driven. The xAI implementation uses its documented OpenAI-compatible Responses API endpoint.
- Secured notebook Ollama exposure by binding Ollama to loopback and putting a bearer-token gateway in front of the public tunnel. The gateway restricts paths/methods and requires a token of at least 24 characters. CI health checks include endpoint reachability, token authentication, and requested model presence before selecting Ollama.
- Added a dedicated workflow-dispatch `apply` job gated by an explicit submit input and repository variable, headless Chromium, Neon migration application, report/screenshot artifacts, and one-job cap for the workflow path.
- Added strict health verdicts, PostgreSQL DSN validation when a database URL is supplied, package-level log redaction for URL credentials, bearer tokens, common credential assignments, and matching secret environment values. Added a separate browser optional dependency extra (the `browser` extra already existed in the uploaded project and is retained).
- Updated project, jobapply, agentic, and notebook documentation with the dry-run workflow, ToS and account-risk warnings, and the fact that the ATS allowlist is an owner decision.

### Verification commands and results

Run from the repository root. `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` is used in these targeted test invocations to avoid unrelated third-party pytest plugin autoload side effects in this environment.

1. Core jobapply, browser fill, provider, Ollama health, and log-redaction tests:

```text
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src python -m pytest -p pytest_asyncio.plugin -q tests/test_jobapply.py tests/test_browser_fill.py tests/test_llm_layer.py tests/test_ollama_client_health.py tests/test_logging_redaction.py
..................................................................       [100%]
66 passed in 0.21s
```

2. Local ATS fixture submitter tests:

```text
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src python -m pytest -p pytest_asyncio.plugin -q tests/test_submitter.py
...............                                                          [100%]
15 passed in 30.36s
```

3. Local bearer gateway tests, run independently:

```text
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src python -m pytest -p pytest_asyncio.plugin -q tests/test_ollama_gateway.py
..                                                                       [100%]
2 passed in 0.53s
```

The targeted batches above cover 83 passing tests. The fixture cases assert `DRY_RUN_OK` without the three opt-ins, `SUBMITTED_CONFIRMED` with all opt-ins and fixture confirmation evidence, and `NEEDS_HUMAN` for CAPTCHA, login, sensitive-question, and unknown-required-question pages. The fixtures are in-process HTML; browser tests do not contact employer sites.

The full suite was also attempted:

```text
PYTHONPATH=src python -m pytest -q
```

It remains blocked at test collection by seven import errors in `tests/test_client.py`, `test_dedup.py`, `test_digest.py`, `test_digester.py`, `test_matching.py`, `test_source_control.py`, and `test_sources.py`. All arise because the current execution environment lacks the declared required package `selectolax`; utility re-exports such as `canonicalize_url` and `normalize_company` are consequently unavailable. The attempt exits with code 2. Installing the missing package was not possible in this network-restricted execution environment. This prevents claiming that the repository-wide suite passes.

Other checks:

- `python -m compileall -q src/ooccupy_engine notebooks/scheduling/ollama_gateway.py` completed successfully.
- `.github/workflows/ingest.yml` parsed as YAML and `notebooks/ooccupy_agentic.ipynb` parsed as JSON (32 cells).
- `python -m ooccupy_engine.jobapply fill --help` displays `--dry-run`, `--submit`, `--strict`, `--kit-file`, and the headless-by-default browser options.
- `ruff` is declared in the dev dependency group but is not installed in this runtime; lint checks could not be run.
- An automated scan found no `.env`, PEM, private-key, or credential-named files. Credential-shaped strings found in source are dummy test inputs or documentation placeholders, not live credentials. The logger redaction regression tests pass.

### Not verified / remaining blockers

- No Gemini, OpenRouter, xAI, or user-hosted Ollama credentials were available, so real provider calls, model availability, quotas, and billing behavior were not tested. Provider protocol behavior is validated with mocked/local tests.
- No Neon credentials were available. The new SQL migration was not applied to a real Neon database, and the transaction semantics, grants, connection-pool behavior, and daily-cap enforcement against the real database remain unverified. A real submission fails closed without database persistence.
- The GitHub Actions workflow was syntax-checked but not run on GitHub. Repository variables/secrets, artifact permissions, external runner networking, and migration access need owner-side verification.
- The public Colab/Kaggle tunnel was not launched in this runtime. The local gateway authentication behavior was tested against a local upstream fixture; external tunnel and GitHub variable publishing remain unverified.
- No live ATS was accessed. Real-world form changes, confirmation signals, resume upload behavior, and employer-side acceptance are unverified. No real application has been confirmed.
- The current runtime lacks `selectolax` and `ruff`, and has managed-browser lifecycle/network restrictions. Test suites were therefore run in isolated batches. A combined multi-suite shell invocation stalled after the browser batch, while the browser, submitter, and gateway suites each passed when run independently.
- The uploaded ZIP has no Git metadata (`.git` directory), so changes could not be committed as small commits. The original input archive was not modified.

### Operational caution

This code is an application assistant with an explicitly gated final click, not a guarantee that every posting is automatable. CAPTCHAs, logins, employer-specific questions, and bot defenses intentionally become `NEEDS_HUMAN`. Using browser automation may violate an employer's or ATS provider's Terms of Service, trigger anti-abuse controls, or result in account restrictions. The owner must decide whether each ATS is appropriate to keep on the allowlist and must review each dry-run screenshot/report before enabling a single live submission.
