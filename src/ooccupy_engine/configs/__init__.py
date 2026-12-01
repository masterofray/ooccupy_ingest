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
from pathlib      import Path
from configparser import ConfigParser
from .logger      import configure_logging
from .config      import (SourceConfig,
                          SourceDefaults,
                          Settings,
                          load_registry)

LocDir = Path(__file__).resolve().parents[0]
_cfg   = ConfigParser()
_cfg.read(LocDir / "configuration.ini")

level  = (_cfg.get('logging', 'level')).upper()
logger = configure_logging(level)
