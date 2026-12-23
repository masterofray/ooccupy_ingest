 #!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "1.2.1"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-11-24"
__modified__   = "2026-12-04"


from .filters     import (SearchFilters, 
                          filter_jobs)
from .matching    import (CandidateProfile, 
                          MatchResult, 
                          candidate_search_terms,
                          score_job)
from .salary      import (annualize_compensation, 
                          infer_salary_period, 
                          normalize_salary_period)
from .search_plan import (SearchQuery, 
                          build_search_plan)

__all__ = [# Filters
           "SearchFilters",
           "filter_jobs",
           # Matching
           "CandidateProfile",
           "MatchResult",
           "candidate_search_terms",
           "score_job",
           # Salary
           "annualize_compensation",
           "infer_salary_period",
           "normalize_salary_period",
           # Search plan
           "SearchQuery",
           "build_search_plan"]