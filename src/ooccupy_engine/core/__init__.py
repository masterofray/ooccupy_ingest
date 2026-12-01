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
__modified__   = "2026-11-27"


from .identity   import (
    normalize_identity_location, 
    role_fingerprint, 
    find_cross_source_candidates, 
    collapse_for_digest)
from .constants  import (
    ALLOWED_HTTP_SCHEMES,
    ALLOWED_REMOTE_TYPES,
    ALLOWED_SALARY_PERIODS,
    DEFAULT_REMOTE_TYPE,
    DEFAULT_SOURCE,
    MAX_SCORE,
    MIN_SCORE)
from .models     import JobRecord
from .raw_models import RawJob
from .validators import (
    clean_optional_http_url,
    clean_optional_text,
    coerce_non_negative_int,
    coerce_optional_int,
    coerce_score,
    copy_meta_dict,
    copy_string_list,
    make_json_safe,
    validate_http_url,
    validate_non_empty)

__all__ = ["ALLOWED_HTTP_SCHEMES",
           "ALLOWED_REMOTE_TYPES",
           "ALLOWED_SALARY_PERIODS",
           "DEFAULT_REMOTE_TYPE",
           "DEFAULT_SOURCE",
           "MAX_SCORE",
           "MIN_SCORE",
           "RawJob",
           "JobRecord",
           "clean_optional_http_url",
           "clean_optional_text",
           "coerce_non_negative_int",
           "coerce_optional_int",
           "coerce_score",
           "copy_meta_dict",
           "copy_string_list",
           "make_json_safe",
           "validate_http_url",
           "validate_non_empty",
           "normalize_identity_location",
           "role_fingerprint",
           "find_cross_source_candidates",
           "collapse_for_digest"]