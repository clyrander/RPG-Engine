"""Fit a prompt into the model's context. No database or network access here.

Sizes are in UTF-8 bytes, as every model counts tokens in its own way. Three bytes for each
token is a careful guess: English has about four, and other languages fewer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

BYTES_PER_TOKEN = 3
# Room for the reply: a quarter of the context, but never more tokens than this.
REPLY_SHARE = 4
MAX_REPLY = 4_096
# Less than this of a running text says nothing, so then all of it goes.
MIN_TEXT = 200

Prompt = list[dict[str, str]]


def size(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def prompt_size(prompt: Prompt) -> int:
    return sum(size(message["content"]) for message in prompt)


def estimate_tokens(prompt: Prompt) -> int:
    return -(-prompt_size(prompt) // BYTES_PER_TOKEN)


def reply_tokens(context: int) -> int:
    """How many tokens of the context are kept free for the reply."""
    return min(MAX_REPLY, context // REPLY_SHARE)


def prompt_tokens(context: int) -> int:
    """How many tokens of the context the prompt may use."""
    return context - reply_tokens(context)


def room(context: int) -> int:
    """The same as a size."""
    return prompt_tokens(context) * BYTES_PER_TOKEN


def _tail(text: str, limit: int) -> str:
    """The end of a text, from the start of a line if that costs little."""
    if size(text) <= limit:
        return text
    cut = text.encode("utf-8", "replace")[-limit:].decode("utf-8", "ignore")
    rest = cut.partition("\n")[2]
    return rest if size(rest) * 2 > limit else cut


@dataclass
class Part:
    """A part of a prompt that can give way when the context is small."""

    head: str
    entries: list[str]
    # Which entries matter most. "all" keeps or drops the part as a whole.
    keep: Literal["first", "last", "all"] = "last"
    # Rules in the system message that only make sense together with this part.
    rules: str = ""
    # Shown instead of a part that had to go.
    left_out: str = ""
    # Entries that are never dropped.
    least: int = 0
    # For running text, which is cut from the start down to this size.
    floor: int | None = None

    def text(self) -> str:
        return "\n".join([self.head, *self.entries]) if self.entries else self.left_out

    def active_rules(self) -> list[str]:
        return [self.rules] if self.rules and self.entries else []

    def shrink(self, excess: int) -> None:
        """Give up at least this much, or as much as possible."""
        if not self.entries:
            return
        if self.keep == "all":
            self.entries = []
        elif self.floor is not None:
            text = "\n".join(self.entries)
            limit = max(self.floor, size(text) - excess)
            self.entries = [_tail(text, limit)] if limit >= MIN_TEXT else []
        else:
            while excess > 0 and len(self.entries) > self.least:
                entry = self.entries.pop(0 if self.keep == "last" else -1)
                excess -= size(entry) + 1


def fit(assemble: Callable[[], Prompt], parts: Iterable[Part], context: int | None) -> Prompt:
    """The prompt, with its parts shrunk in the given order until it fits.

    Without a known context, nothing is shrunk. The result can still be too large, as what
    is not in parts always stays; see warning().
    """
    prompt = assemble()
    if context is None:
        return prompt
    for part in parts:
        excess = prompt_size(prompt) - room(context)
        if excess <= 0:
            break
        part.shrink(excess)
        prompt = assemble()
    return prompt


def fits(prompt: Prompt, context: int | None) -> bool:
    """Whether a prompt leaves room for the reply. An unknown context is taken to be enough."""
    return context is None or prompt_size(prompt) <= room(context)


def warning(prompt: Prompt, context: int | None) -> str | None:
    """What to tell the player if a fitted prompt is still too large.

    By then every part that may go is gone, the notebook too, so the number says nothing
    about it.
    """
    if context is None or fits(prompt, context):
        return None
    return (
        "The context size in Settings was too small for this turn. The rules and the turn "
        f"alone need about {estimate_tokens(prompt)} tokens, but only {prompt_tokens(context)} "
        "are left beside the reply, so the model may have missed some of the rules."
    )
