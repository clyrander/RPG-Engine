"""Describe the secret notebook for the prompt. No database or network access here.

The Dungeon Master sees only what this turn may need, never the whole plan, so that it is
not tempted to hurry toward it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from app.schemas.blueprint import Act
from app.schemas.notebook import Lead, Notebook, Threat
from app.services import notebook_service, story_acts

MAX_FACTS_SHOWN = 12


def _list(title: str, lines: list[str]) -> list[str]:
    return [f"{title}:", *(f"- {line}" for line in lines)] if lines else []


def _flat(text: str) -> str:
    """On one line, as the author's text can have several."""
    return " ".join(text.split())


def _act(notebook: Notebook, acts: Sequence[Act]) -> list[str]:
    """The act being played. What a failure or the escalation leads to is told when it happens."""
    if (found := story_acts.current(notebook, acts)) is None:
        return []
    act, now = found
    lines = [_flat(f"The act the story is in: {act.title}. {act.summary}")]
    lines += _list(
        "Its open milestones",
        [
            f"[{number}] {_flat(milestone.text)}"
            for number, (milestone, status) in enumerate(
                zip(act.milestones, now.milestones, strict=True), start=1
            )
            if status == "open"
        ],
    )
    if story_acts.can_escalate(act, now):
        lines.append(f"It escalates if this happens: {_flat(act.escalation.trigger)}")
    return lines


def _main(notebook: Notebook, acts: Sequence[Act]) -> list[str]:
    plot = notebook.main
    if plot.over:
        return [f"The main plot is over. What was true: {plot.truth}"]
    known = [reveal.text for reveal in plot.reveals if reveal.known]
    hidden = story_acts.next_discovery(notebook, acts)
    lines = [f"Main plot, the truth: {plot.truth}"]
    lines += _list("Who wants what", plot.actors)
    lines += _list("The player has discovered", known)
    if hidden is not None:
        lines.append(f"Can be discovered next, if the player looks into it: [{hidden.id}] {hidden.text}")
    elif story_acts.may_end(notebook, acts):
        lines += _list("Possible endings, for the player's choices to decide", plot.endings)
    elif len(known) < len(plot.reveals):
        lines.append("Nothing more of it can be discovered until a later act")
    return lines + _act(notebook, acts)


def _threat(threat: Threat, turn: int) -> list[str]:
    lines = [f"Threat in the background: {threat.title}. Goal: {threat.goal}"]
    lines += _list("Has happened so far", threat.steps[: threat.done])
    if threat.done and turn <= threat.sign_until:
        lines.append(f"Its latest sign may be noticed now: {threat.steps[threat.done - 1]}")
    return lines


def describe(
    notebook: Notebook | None,
    turn: int,
    lead: Lead | None,
    is_present: Callable[[str], bool],
    acts: Sequence[Act] = (),
) -> str | None:
    """None without a plan. is_present tells whether a name is part of the scene."""
    if notebook is None or notebook.main is None:
        return None
    lines = _main(notebook, acts)
    plots = notebook.side_plots
    lines += _list(
        "Side plots the player has taken on",
        [f"[{p.id}] {p.title}: {p.truth}" for p in plots if p.status == "open"],
    )
    lines += _list(
        "Side plots offered but not taken on. Leave them alone unless the player returns to them",
        [f"[{p.id}] {p.title}: {p.truth}" for p in plots if p.status == "waiting" and p.offers],
    )
    for threat in notebook.threats:
        # A finished one is still news for a few turns.
        if threat.status == "active" or (
            threat.status == "finished" and turn <= threat.sign_until
        ):
            lines += _threat(threat, turn)
    facts = [
        fact
        for fact in notebook.facts
        if not fact.about or any(is_present(name) for name in fact.about)
    ]
    lines += _list(
        "Facts that hold in this scene",
        [f"[{fact.id}] {fact.text}" for fact in facts[-MAX_FACTS_SHOWN:]],
    )
    if lead is not None:
        lines.append(f"A lead you may let the player notice, if it fits: {lead.hook}")
    if notebook_service.wants_side_plot(notebook):
        lines.append("Wanted: a new_side_plot that grows out of people and places already met")
    if notebook_service.wants_threat(notebook):
        lines.append("Wanted: a new_threat that grows out of the story so far")
    return "\n".join(lines)
