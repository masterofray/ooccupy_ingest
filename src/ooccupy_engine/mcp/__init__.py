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
__modified__   = "2026-12-01"


from .exceptions import AssistantApiError, AssistantFailoverError
from .mcp_server import create_server
from .mcp_server import main as RunMCP
from .tools      import register_tools
from .api_client import AssistantApi

__all__ = ["AssistantApi",
           "AssistantApiError",
           "AssistantFailoverError",
           "create_server",
           "RunMCP",
           "register_tools"]