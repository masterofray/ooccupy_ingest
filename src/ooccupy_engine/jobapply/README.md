# Job application preparation (LinkedIn excluded)

This package consumes the **latest persisted digest** from the existing scraper/API ingestion pipeline and creates a CSV plus Markdown review checklist. It uses the real application URL when the job provider supplied one and adds the CV URL configured in GitHub Actions.

## Safety and scope

This intentionally does **not** automate employer websites, upload your CV, answer screening questions, or submit an application. Job application forms include consent, eligibility, and other legally significant declarations that need your review. Use the generated employer application link and CV link to complete the application yourself. LinkedIn jobs are excluded by source and URL.

The CV URL must be an HTTPS link you control. Configure it as a GitHub Actions **secret** named `JOBAPPLY_CV_URL`; use a private, expiring share link if the provider supports it. The generated artifact contains that URL, so keep repository Actions access limited to trusted people. The feature never prints the URL to logs.

## Run locally

```bash
export NEON_INGEST_URL="https://<your-neon-function-url>"
export APPLIER_API_KEY="<your-applier-key>"
export JOBAPPLY_CV_URL="https://<your-private-cv-link>"
PYTHONPATH=src python -m ooccupy_engine.jobapply --min-score 70 --limit 25
```

## Run in GitHub Actions
Add repository Actions secrets `NEON_INGEST_URL`, `APPLIER_API_KEY`, and `JOBAPPLY_CV_URL`. The Job application review queue workflow runs after a successful Job ingestion pipeline run, or manually from *Actions → Job application review queue → Run workflow*. Download and review the generated artifact. The scheduled job ingestion workflow must first be enabled on the default branch.

### .github/workflows/jobapply-review.yml

```yml
name: Job application review queue

on:
  workflow_run:
    workflows: ["Job ingestion pipeline"]
    types: [completed]
    branches: [master]
  workflow_dispatch:
    inputs:
      min_score:
        description: "Minimum digest match score (0-100)"
        required: false
        type: number
        default: 0
      limit:
        description: "Maximum jobs to include (1-200)"
        required: false
        type: number
        default: 50

permissions:
  contents: read

env:
  PYTHONPATH: src

jobs:
  prepare-review-queue:
    if: github.event_name == 'workflow_dispatch' || github.event.workflow_run.conclusion == 'success'
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - name: Checkout
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install package dependencies
        run: python -m pip install "httpx>=0.27.2,<1"

      - name: Build application review queue
        env:
          NEON_INGEST_URL: ${{ secrets.NEON_INGEST_URL }}
          APPLIER_API_KEY: ${{ secrets.APPLIER_API_KEY }}
          JOBAPPLY_CV_URL: ${{ secrets.JOBAPPLY_CV_URL }}
          MIN_SCORE: ${{ inputs.min_score || 0 }}
          JOB_LIMIT: ${{ inputs.limit || 50 }}
        run: |
          python -m ooccupy_engine.jobapply --min-score "$MIN_SCORE" --limit "$JOB_LIMIT"

      - name: Upload review checklist
        uses: actions/upload-artifact@v4
        with:
          name: job-application-review-${{ github.run_id }}
          path: artifacts/jobapply/
          if-no-files-found: error
          retention-days: 7
```