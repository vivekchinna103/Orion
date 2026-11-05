"""Model configuration stays separate from the repository investigation loop."""

import os
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI

from ..config import load_backend_env
from ..errors import AppError
from ..logging_config import logger


ModelRole = Literal["router", "context_resolver", "repository_analyst", "code_changes_analyst", "issue_investigator", "implementation_planner", "synthesizer"]
ReasoningTier = Literal["easy", "medium", "hard"]


def create_model_for_role(role: ModelRole, *, reasoning_tier: ReasoningTier | None = None) -> BaseChatModel:
    """Backend-owned model policy; never accept a model name from an LLM."""
    if role not in ("router", "context_resolver", "repository_analyst", "code_changes_analyst", "issue_investigator", "implementation_planner", "synthesizer"):
        raise ValueError("Unknown model responsibility.")
    if reasoning_tier not in (None, "easy", "medium", "hard"):
        raise ValueError("Unknown reasoning tier.")
    if role in ("router", "context_resolver") and reasoning_tier is not None:
        raise ValueError("Routing and context resolution use fixed thinking policies.")
    if role == "synthesizer" and reasoning_tier not in (None, "medium"):
        raise ValueError("Synthesis uses the fixed medium thinking policy.")
    load_backend_env()
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise AppError("GEMINI_API_KEY is not configured.", status_code=503)
    thinking_level = None
    if role in ("router", "context_resolver"):
        model_name = (os.getenv("GEMINI_CONTEXT_MODEL") if role == "context_resolver" else None) or os.getenv("GEMINI_ROUTER_MODEL", "gemini-3.5-flash-lite")
        # Compact plans need room for multiple tasks; this is a ceiling, not a target.
        output_limit = 768 if role == "context_resolver" else 2048
        thinking_level = "low"
    elif reasoning_tier == "easy":
        model_name = os.getenv("GEMINI_EASY_MODEL", "gemini-3.5-flash-lite")
        output_limit = 4096
        thinking_level = "low"
    elif reasoning_tier in ("medium", "hard") or role == "synthesizer":
        model_name = (os.getenv("GEMINI_SYNTHESIS_MODEL") if role == "synthesizer" else None)
        role_model = (os.getenv("GEMINI_CODE_CHANGES_MODEL") if role == "code_changes_analyst"
                      else os.getenv("GEMINI_ISSUE_MODEL") if role == "issue_investigator"
                      else os.getenv("GEMINI_IMPLEMENTATION_MODEL") if role == "implementation_planner"
                      else os.getenv("GEMINI_REPOSITORY_MODEL"))
        model_name = (model_name or os.getenv("GEMINI_REASONING_MODEL") or role_model
                      or os.getenv("GEMINI_MODEL") or "gemini-3.6-flash")
        thinking_level = "high" if reasoning_tier == "hard" else "medium"
        output_limit = (4096 if role == "synthesizer" else
                        16384 if reasoning_tier == "hard" else 8192)
    else:
        role_model = (os.getenv("GEMINI_CODE_CHANGES_MODEL") if role == "code_changes_analyst"
                      else os.getenv("GEMINI_ISSUE_MODEL") if role == "issue_investigator"
                      else os.getenv("GEMINI_IMPLEMENTATION_MODEL") if role == "implementation_planner"
                      else os.getenv("GEMINI_REPOSITORY_MODEL"))
        model_name = role_model or os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
        output_limit = 8192
    model = ChatGoogleGenerativeAI(
        model=model_name,
        api_key=api_key,
        vertexai=False,
        timeout=60,
        max_retries=0,
        max_output_tokens=output_limit,
        **({"thinking_level": thinking_level} if thinking_level else {}),
    )
    logger.info("model.configured", extra={"fields": {
        "role": role, "model": model_name, "max_output_tokens": output_limit,
        "reasoning_tier": reasoning_tier, "thinking_level": thinking_level,
    }})
    return model
