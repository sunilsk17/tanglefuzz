"""Framework adapters. Each module imports its framework lazily, so install only what you use:
``pip install 'tanglefuzz[langgraph]'`` (or ``openai-agents``, ``agent-framework``, ``adk``,
``crewai``, ``all``)."""

from __future__ import annotations


def missing_framework(name: str, extra: str, cause: ImportError) -> ImportError:
    """The error an adapter raises when its framework is not installed."""
    return ImportError(
        f"this tanglefuzz adapter needs {name}: pip install 'tanglefuzz[{extra}]' "
        f"(import failed: {cause})"
    )
