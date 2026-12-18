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

import ast
import os
from pathlib      import Path
from configparser import ConfigParser
from .logger      import configure_logging
from .config      import (SourceConfig,
                          SourceDefaults,
                          Settings,
                          load_registry)
from .jobapplyconf import JobApplySettings

LocDir = Path(__file__).resolve().parents[0]
_cfg   = ConfigParser(interpolation=None)
_cfg.read(LocDir / "configuration.ini")

level  = (_cfg.get('logging', 'level', fallback='INFO')).upper()
# Env override supaya GitHub Actions (LOG_LEVEL=DEBUG) benar-benar berpengaruh.
level  = (os.getenv("LOG_LEVEL") or level).strip().upper()
logger = configure_logging(level)
