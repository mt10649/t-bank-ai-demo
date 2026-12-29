"""Turns a result into the pieces the "behind the scenes" panel shows.

Plain data in, plain data out: nothing here draws anything or calls Claude.
"""

from dataclasses import dataclass

from app.rag import RagAnswer, citable_sources, shown_sentence, statement_problems
from app.store.base import Citation

# US dollars per million tokens (input, output), for prompts up to
# LONG_PROMPT_TOKENS. Longer prompts cost more, so we don't price them.
# Checked 2026-12-29: https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {"claude-haiku-5-5": (0.10, 0.50)}
LONG_PROMPT_TOKENS = 100_000


def cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Approximate cost in dollars, or None if we don't know the price."""
    if model not in PRICES or input_tokens > LONG_PROMPT_TOKENS:
        return None
    per_input, per_output = PRICES[model]
    return (input_tokens * per_input + output_tokens * per_output) / 1_000_000


def cost_text(dollars: float | None) -> str:
    return "cost unknown" if dollars is None else f"about ${dollars:.4f}"


def usage_text(model: str, input_tokens: int, output_tokens: int) -> str:
    return (
        f"{input_tokens:,} tokens in, {output_tokens:,} out, "
        f"{cost_text(cost(model, input_tokens, output_tokens))} ({model})"
    )


def source_name(citation: Citation) -> str:
    """A citation as the customer sees it."""
    names = {"customer profile": "Your profile", "customer memory": "What you told us"}
    return f"{names.get(citation.source, citation.source)}, {citation.section}"


def visible_sources(result: RagAnswer) -> list[str]:
    """Sources to show under an answer: none unless every check passed."""
    if result.outcome != "answered":
        return []
    return [source_name(citation) for citation in result.citations]


@dataclass(frozen=True)
class SentenceCheck:
    sentence: str  # Claude's own wording
    chunk_id: str  # the id Claude cited
    source: str  # where that id leads, or that it leads nowhere
    quote: str
    problems: list[str]  # empty means it passed
    shown_as: str | None  # the sentence after our code labelled it, if it did


def sentence_checks(result: RagAnswer) -> list[SentenceCheck]:
    """Every sentence Claude wrote, with its evidence and whether it passed."""
    sources = citable_sources(result.matches, result.context)
    checks = []
    for statement in result.statements:
        source = sources.get(statement.chunk_id)
        checks.append(SentenceCheck(
            sentence=statement.sentence,
            chunk_id=statement.chunk_id,
            source=source_name(source.citation) if source else "not in this request",
            quote=statement.quote,
            problems=statement_problems(statement, source),
            shown_as=(
                shown_sentence(statement, source)
                if source is not None and source.kind == "customer_said" else None
            ),
        ))
    return checks


def check_text(check: SentenceCheck) -> str:
    """One sentence and its evidence, as lines of plain text."""
    verdict = "Passed" if not check.problems else f"Failed: {'; '.join(check.problems)}"
    lines = [
        f"Sentence: {check.sentence}",
        f"Source: {check.source} [{check.chunk_id}]",
        f"Quote: {check.quote}",
        f"Check: {verdict}",
    ]
    if check.shown_as is not None:
        lines.append(f"With the label our code adds: {check.shown_as}")
    return "\n".join(lines)
