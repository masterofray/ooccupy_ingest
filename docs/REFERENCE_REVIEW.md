# Reference repository review

This release uses the uploaded repositories as engineering references, not as a mandate to copy their scrapers or operational assumptions.

## JobFunnel

The supplied JobFunnel project is archived. Its useful ideas are declarative searches and filters, age limits, company exclusion, cached state, and an explicit application-status lifecycle. OOCCupy adopts these ideas through `SearchFilters`, `config/search_filters.example.yaml`, persistent saved/application state, and the private assistant workflow. Archived site-specific scraping behavior is not used as the default acquisition mechanism.

## JobSpy

JobSpy contributes a practical typed job-data shape: location details, employment type, compensation values and periods, and optional company/posting metadata. OOCCupy adopts salary-period normalization and annualization factors (hourly 2,080; daily 260; weekly 52; monthly 12; annual 1) while preserving the original currency. It does not perform foreign-exchange conversion. JobSpy's browser/site scraper architecture is not used to replace the registry's official API/RSS-first collection policy. The uploaded source identifies an MIT license; retain its attribution if code is ever copied directly rather than independently implementing the data contract.

## job-search-bot-main

The earlier job-search-bot reference contributes practical candidate-assistant workflow ideas: resume bootstrap, target titles and anchor skills, bookmarks, application tracking, interview scheduling, reminders, comparisons, analytics, data export, and assistant tool integration. OOCCupy now represents the persistent pieces in PostgreSQL and exposes private HTTP/MCP tools. The single-candidate security boundary remains explicit; this is not a multi-tenant service.

## Adopted engineering principles

- Separate job-page URL from the actual application URL.
- Preserve source provenance and the raw source payload shape for parser diagnosis.
- Keep normalized compensation period and annualized values separate from the provider's original salary fields.
- Use conservative cross-source identity candidates for review; never merge or discard a job because a fuzzy matcher guessed.
- Keep browser scraping as a fallback for sources that lack a usable official API/RSS connector.
- Keep candidate facts, resume content, and application materials private and opt-in for export or AI processing.
