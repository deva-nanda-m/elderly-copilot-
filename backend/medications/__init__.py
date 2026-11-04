"""
Medications Module for ElderCare Copilot.
Provides medication schedule queries, due medicine evaluation,
Gemini-powered Malayalam reminder generation, reminder registration,
adherence acknowledgement, and history tracking.
"""

from .router import router

__all__ = ["router"]

