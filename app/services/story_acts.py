"""How the story moves through the acts its author wrote. No database or network access here.

The Dungeon Master only reports what happened. Python decides when an act ends, what a failure
leads to and which discoveries can be made. The texts stay in the bible, and the notebook only
holds how far the story has come, so that undoing a turn reverses it.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.schemas.blueprint import Act, Blueprint
from app.schemas.notebook import ActProgress, Notebook, NotebookUpdate, Reveal


def acts_of(bible: Blueprint | None) -> list[Act]:
    """The acts to play. A plot planned by the Dungeon Master does not follow them."""
    return bible.story.acts if bible is not None and bible.story.main is not None else []


# --- Where the story is ------------------------------------------------------


def _begin(acts: Sequence[Act], number: int) -> ActProgress:
    """The start of an act, or the end of them all."""
    count = len(acts[number].milestones) if number < len(acts) else 0
    return ActProgress(number=number, milestones=["open"] * count)


def _fits(acts: Sequence[Act], item: ActProgress) -> bool:
    if item.number > len(acts):
        return False
    return len(item.milestones) == len(_begin(acts, item.number).milestones)


def _first_act(notebook: Notebook, acts: Sequence[Act]) -> int:
    """That of the latest discovery, for a campaign from before acts were followed."""
    known = sum(reveal.known for reveal in notebook.main.reveals)
    number = 0
    # Discoveries are made in order, so their number tells which the latest one is.
    while number < len(acts) - 1 and known > len(acts[number].reveals):
        known -= len(acts[number].reveals)
        number += 1
    return number


def progress(notebook: Notebook, acts: Sequence[Act]) -> ActProgress | None:
    """None without acts or a main plot."""
    if not acts or notebook.main is None:
        return None
    if notebook.act is not None and _fits(acts, notebook.act):
        return notebook.act
    return _begin(acts, _first_act(notebook, acts))


def current(notebook: Notebook, acts: Sequence[Act]) -> tuple[Act, ActProgress] | None:
    """The act being played, if there is one."""
    now = progress(notebook, acts)
    if now is None or notebook.main.over or now.number >= len(acts):
        return None
    return acts[now.number], now


def check(notebook: Notebook, acts: Sequence[Act]) -> None:
    """Raise ValueError if the progress in an imported campaign is not about its acts."""
    if notebook.act is not None and not (acts and _fits(acts, notebook.act)):
        raise ValueError("The progress does not fit the acts")


# --- What it allows ----------------------------------------------------------


def _in_last_act(notebook: Notebook, acts: Sequence[Act]) -> bool:
    now = progress(notebook, acts)
    return now is None or now.number >= len(acts) - 1


def next_discovery(notebook: Notebook, acts: Sequence[Act]) -> Reveal | None:
    """The one that can be made now. Those of later acts wait, but those left behind do not."""
    reveals = notebook.main.reveals
    index = next((n for n, reveal in enumerate(reveals) if not reveal.known), None)
    if index is None:
        return None
    if not _in_last_act(notebook, acts):
        number = progress(notebook, acts).number
        if index >= sum(len(act.reveals) for act in acts[: number + 1]):
            return None
    return reveals[index]


def may_end(notebook: Notebook, acts: Sequence[Act]) -> bool:
    """Whether the main plot can be resolved now."""
    known = all(reveal.known for reveal in notebook.main.reveals)
    return known and _in_last_act(notebook, acts)


def can_escalate(act: Act, now: ActProgress) -> bool:
    return bool(act.escalation.trigger and act.escalation.effect) and not now.escalated


# --- After a turn ------------------------------------------------------------


def _is_over(notebook: Notebook, acts: Sequence[Act], now: ActProgress) -> bool:
    if now.milestones:
        return "open" not in now.milestones
    # Without milestones, the discoveries up to here are what the act was about.
    count = sum(len(act.reveals) for act in acts[: now.number + 1])
    return all(reveal.known for reveal in notebook.main.reveals[:count])


def advance(notebook: Notebook, acts: Sequence[Act], update: NotebookUpdate) -> list[str]:
    """Apply a report to the notebook. Returns what has become true because of it.

    At most one act ends, so that the Dungeon Master sees each of them.
    """
    if (found := current(notebook, acts)) is None:
        return []
    act, now = found
    news = []
    # The numbers shown are the places in this act, so any others are ignored.
    statuses = {item.id: item.status for item in update.milestones}
    for index, milestone in enumerate(act.milestones):
        status = statuses.get(index + 1)
        if status is None or now.milestones[index] != "open":
            continue
        now.milestones[index] = status
        if status == "failed" and milestone.if_failed:
            news.append(milestone.if_failed)
    if update.escalated and can_escalate(act, now):
        now.escalated = True
        news.append(act.escalation.effect)
    is_over = _is_over(notebook, acts, now)
    notebook.act = _begin(acts, now.number + 1) if is_over else now
    return news
