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
__modified__   = "2026-11-26"

from .client  import NeonIngestionClient
from .quality import (QualityAssessment, 
                      assess_job_quality, 
                      apply_quality_assessments)

__all__        = ['NeonIngestionClient',
                  'QualityAssessment', 
                  'assess_job_quality', 
                  'apply_quality_assessments']