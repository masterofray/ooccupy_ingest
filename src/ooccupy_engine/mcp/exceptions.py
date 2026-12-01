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
__modified__   = "2026-11-28"


class AssistantApiError(RuntimeError):
    """Base exception raised when the private assistant API request fails."""
    def __init__(self,
                 message     : str,
                 *,
                 status_code : int | None = None,
                 endpoint    : str        = "",
        ) -> None:
        super().__init__(message)
        self.status_code : int | None = status_code
        self.endpoint    : str        = endpoint


class AssistantFailoverError(AssistantApiError):
    """Exception raised after all primary and backup endpoints fail."""

if __name__ == '__main__':
    pass
