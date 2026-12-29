"""What we tell Claude about one customer, and which parts count as evidence.

A signed-in customer's request holds their profile, their latest messages and
the saved facts closest to the question. Each part that may support an answer
becomes a Source with an id that Claude can cite. The assistant's own earlier
messages are sent for context without an id, so an old mistake can't be cited.

Ids such as "fact-1" only mean something inside one request, and every source in
it belongs to that customer.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from app.store.base import Chunk, Citation, Customer, Fact, Match, Turn

# "policy": the bank's documents. "profile": the bank's record of the customer.
# "customer_said": the customer's own words, which the bank has not checked.
SourceKind = Literal["policy", "profile", "customer_said"]


@dataclass(frozen=True)
class Source:
    """One piece of text that a statement may cite."""

    id: str
    kind: SourceKind
    text: str
    citation: Citation  # where it came from, for the reader


@dataclass(frozen=True)
class CustomerContext:
    """Everything about one customer that goes into one request."""

    customer: Customer
    turns: list[Turn]  # latest messages, oldest first
    facts: list[Match[Fact]]  # closest to the question, best first

    def __post_init__(self) -> None:
        # The store already filters by customer. This stops a bug there, or a
        # caller mixing up two customers, before anything reaches Claude.
        owners = {turn.customer_id for turn in self.turns}
        owners |= {match.item.customer_id for match in self.facts}
        if owners - {self.customer.id}:
            raise ValueError("The context holds another customer's memory")


# --- The profile as sentences ---


def _money(value: float) -> str:
    return f"${value:,}" if value == int(value) else f"${value:,.2f}"


def _percent(value: float) -> str:
    text = f"{value:.3f}"
    return f"{text.removesuffix('0')}%"  # 4.10% and 5.575%, as the policies write them


def _day(value: str) -> str:
    day = date.fromisoformat(value)
    return f"{day:%B} {day.day}, {day.year}"


# One sentence per value, as for policy tables, so a quote names what it is about.
PROFILE_SENTENCES: dict[str, Any] = {
    "term_months": lambda v: f"the term is {v} months",
    "original_amount": lambda v: f"the original amount was {_money(v)}",
    "balance": lambda v: f"the current balance is {_money(v)}",
    "apy_percent": lambda v: f"the rate is {_percent(v)} APY",
    "interest_rate_percent": lambda v: f"the interest rate is {_percent(v)}",
    "opened": lambda v: f"opened on {_day(v)}",
    "matures": lambda v: f"matures on {_day(v)}",
    "overdraft_opt_in": lambda v: (
        f"the customer {'has' if v else 'has not'} opted in to debit card and ATM overdrafts"
    ),
    "linked_for_overdraft": lambda v: (
        f"{'linked' if v else 'not linked'} to checking for overdraft transfers"
    ),
    "autopay_discount": lambda v: (
        f"{'has' if v else 'does not have'} the mortgage autopay discount"
    ),
}


def profile_text(customer: Customer) -> str:
    """The profile, one sentence a line. A field we have no wording for is an
    error, so nothing is silently left out."""
    lines = [f"The customer's name is {customer.name}."]
    for product in customer.products:
        name = product["name"]
        lines.append(f"The customer has this {product['type']} product: {name}.")
        for key, value in product.items():
            if key in ("type", "name"):
                continue
            if key not in PROFILE_SENTENCES:
                raise ValueError(f"No sentence in PROFILE_SENTENCES for the field {key!r}")
            lines.append(f"{name}: {PROFILE_SENTENCES[key](value)}.")
    return "\n".join(lines)


# --- Sources ---


def _on(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d}"


def policy_source(chunk: Chunk) -> Source:
    return Source(chunk.id, "policy", chunk.text, Citation(chunk.source, chunk.section))


def profile_source(context: CustomerContext) -> Source:
    citation = Citation("customer profile", "Products and balances")
    return Source("profile", "profile", profile_text(context.customer), citation)


def fact_sources(context: CustomerContext) -> list[Source]:
    return [
        Source(f"fact-{n}", "customer_said", match.item.text,
               Citation("customer memory", f"Fact saved on {_on(match.item.created_at)}"))
        for n, match in enumerate(context.facts, start=1)
    ]


def message_sources(context: CustomerContext) -> list[Source | str]:
    """The conversation in order: a Source for each of the customer's messages,
    and plain text for each of the assistant's, which can't be cited."""
    return [
        Source(f"message-{n}", "customer_said", turn.text,
               Citation("customer memory", f"Customer message on {_on(turn.created_at)}"))
        if turn.role == "user" else turn.text
        for n, turn in enumerate(context.turns, start=1)
    ]
