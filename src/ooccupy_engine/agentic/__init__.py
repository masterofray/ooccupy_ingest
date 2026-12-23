#!/usr/bin/env python3

from __future__ import annotations
__author__     = "Aryanto"
__copyright__  = "Copyright 2026, Masterofray/OOccupy"
__credits__    = ["aryanto"]
__license__    = "GNU_Public"
__version__    = "2.1.0"
__maintainer__ = "Aryanto"
__email__      = "aryanto.dandan@gmail.com"
__status__     = "Development"
__created__    = "2026-12-18"
__modified__   = "2026-12-18"

"""
Separate Agentic AI feature package 
for OOccupy (Ollama Colab/Kaggle + 
optional LangGraph).
"""

from .notifier           import EmailNotifier
from .agent              import (AgentDecision,
                                 JobApplyAgent,
                                 run_agent_pipeline,
                                 write_agent_outputs)
from .langgraph_workflow import (AgentState,
                                 HAS_LANGGRAPH,
                                 build_langgraph_workflow,
                                 run_langgraph_or_fallback)
from .ollama_client      import (OllamaAllEndpointsFailedError,
                                 OllamaClient)

__all__ = ["AgentDecision",
           "AgentState",
           "EmailNotifier",
           "HAS_LANGGRAPH",
           "JobApplyAgent",
           "OllamaAllEndpointsFailedError",
           "OllamaClient",
           "build_langgraph_workflow",
           "run_agent_pipeline",
           "run_langgraph_or_fallback",
           "write_agent_outputs"]
