"""The AI bookkeeping engine (Phase 4).

`engine.start_run` is the entry point. Everything that talks to Anthropic is in
`provider`, everything that shapes the request is in `prompts`, and everything that
checks the answer is in `engine` — so the code that decides whether output is
trustworthy is never the same code that produced it.
"""

from app.ai.engine import RunBlocked, RunOutcome, start_run
from app.ai.provider import AIError, AINotConfigured, BookkeepingModel, ModelResult, get_model

__all__ = [
    "AIError",
    "AINotConfigured",
    "BookkeepingModel",
    "ModelResult",
    "RunBlocked",
    "RunOutcome",
    "get_model",
    "start_run",
]
