#!/usr/bin/env python3

__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-01"


from .digconstants import (BUCKET_LOW,
                           BUCKET_POSSIBLE,
                           BUCKET_STRONG,
                           BUCKET_UNSCORED,
                           CSV_ARTIFACT_FILENAME,
                           HTML_ARTIFACT_FILENAME,
                           JSON_ARTIFACT_FILENAME,
                           MARKDOWN_ARTIFACT_FILENAME,
                           POSSIBLE_MATCH_THRESHOLD,
                           STRONG_MATCH_THRESHOLD)
from .digest       import build_digest, write_digest_artifacts
from .digester     import (digest_jobs, 
                           extract_salary, 
                           filter_applied_jobs, 
                           filter_recent_jobs)
from .digmodels    import (DigestedJob, 
                           DigestResult, 
                           classify_match_bucket, 
                           resolve_source_attribution)
from .renderers    import (render_csv_content,
                           render_html_content,
                           render_json_content,
                           render_markdown_content)

__all__             = ["BUCKET_LOW",
                    "BUCKET_POSSIBLE",
                    "BUCKET_STRONG",
                    "BUCKET_UNSCORED",
                    "CSV_ARTIFACT_FILENAME",
                    "HTML_ARTIFACT_FILENAME",
                    "JSON_ARTIFACT_FILENAME",
                    "MARKDOWN_ARTIFACT_FILENAME",
                    "POSSIBLE_MATCH_THRESHOLD",
                    "STRONG_MATCH_THRESHOLD",
                    "DigestedJob",
                    "DigestResult",
                    "build_digest",
                    "write_digest_artifacts",
                    "classify_match_bucket",
                    "resolve_source_attribution",
                    "render_csv_content",
                    "render_html_content",
                    "render_json_content",
                    "render_markdown_content",
                    "extract_salary",
                    "filter_recent_jobs",
                    "digest_jobs",
                    "filter_applied_jobs"]
