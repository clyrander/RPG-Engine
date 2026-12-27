"""The Dungeon Master's secret notebook in a campaign's database.

Python owns the pace: when a lead may be offered and when a threat moves on. The main plot
has no clock at all. The notebook is part of the state, so undoing a turn reverses it.

Functions that write must run inside the caller's transaction().
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from app.schemas.blueprint import Act, Story
from app.schemas.notebook import (
    Fact,
    Lead,
    MainPlot,
    NewFact,
    Notebook,
    NotebookUpdate,
    PlannedSidePlot,
    PlannedThreat,
    Reveal,
    SidePlot,
    StoryPlan,
    Threat,
    ThreatUpdate,
)
from app.services import bible_service, relationship_service, story_acts, world_service
from app.services.names import name_key

# Turns before the first lead, between leads, and before one is offered again.
FIRST_HOOK = 3
HOOK_PAUSE = 8
LEAD_REST = 20
# An ignored lead is offered this often, and then only if the player looks for it.
MAX_OFFERS = 2
MAX_OPEN = 3
# With fewer side plots waiting than this, the Dungeon Master is asked for one.
MIN_WAITING = 2
# How long a step takes, in days of the world or in turns without one.
PACES = {
    "day": {"fast": 1, "normal": 2, "slow": 4},
    "turn": {"fast": 8, "normal": 12, "slow": 20},
}
SIGN_TURNS = 3
MAX_FACTS = 80
# Side plots and threats that are over are forgotten beyond this many.
MAX_CLOSED = 10


def read(conn: sqlite3.Connection) -> Notebook:
    row = conn.execute("SELECT data FROM dm_notebook WHERE id = 1").fetchone()
    return Notebook.model_validate_json(row["data"]) if row else Notebook()


def write(conn: sqlite3.Connection, notebook: Notebook) -> None:
    conn.execute(
        """
        INSERT INTO dm_notebook (id, data) VALUES (1, ?)
        ON CONFLICT (id) DO UPDATE SET data = excluded.data
        """,
        (notebook.model_dump_json(),),
    )


def check_all(conn: sqlite3.Connection) -> None:
    """Raise ValueError if an imported database holds an invalid notebook."""
    notebook = read(conn)
    if notebook.act is not None:
        story_acts.check(notebook, story_acts.acts_of(bible_service.read(conn)))


# --- Adding ------------------------------------------------------------------


def _new_id(notebook: Notebook) -> int:
    notebook.next_id += 1
    return notebook.next_id - 1


def _add_fact(notebook: Notebook, item: NewFact, *, established: bool = False) -> None:
    if any(name_key(fact.text) == name_key(item.text) for fact in notebook.facts):
        return
    notebook.facts.append(
        Fact(id=_new_id(notebook), about=item.about, text=item.text, established=established)
    )
    if len(notebook.facts) > MAX_FACTS:
        # The oldest that was made up along the way, or else the oldest.
        oldest = next((f for f in notebook.facts if not f.established), notebook.facts[0])
        notebook.facts.remove(oldest)


def _add_side_plot(notebook: Notebook, item: PlannedSidePlot) -> None:
    if any(name_key(plot.title) == name_key(item.title) for plot in notebook.side_plots):
        return
    notebook.side_plots.append(SidePlot(id=_new_id(notebook), **item.model_dump()))
    closed = [plot for plot in notebook.side_plots if plot.status in ("done", "dropped")]
    for plot in closed[:-MAX_CLOSED]:
        notebook.side_plots.remove(plot)


def _add_threat(notebook: Notebook, item: PlannedThreat) -> None:
    notebook.threats.append(Threat(id=_new_id(notebook), **item.model_dump()))
    closed = [threat for threat in notebook.threats if threat.status in ("stopped", "finished")]
    for threat in closed[:-MAX_CLOSED]:
        notebook.threats.remove(threat)


def from_story(story: Story) -> Notebook:
    """The notebook of a new campaign, from a story written by its author.

    Without a main plot, the Dungeon Master still plans one and from_plan() adds to this.
    """
    notebook = Notebook(next_hook_turn=1 + FIRST_HOOK)
    if (main := story.main) is not None:
        notebook.main = MainPlot(
            id=_new_id(notebook),
            hook=main.hook,
            truth=main.truth,
            actors=main.actors,
            # In order, as each act builds on the one before.
            reveals=[
                Reveal(id=_new_id(notebook), text=text)
                for act in story.acts
                for text in act.reveals
            ],
            endings=main.endings,
        )
    for quest in story.side_quests:
        # The player already has the known ones in their list of quests.
        if not quest.known:
            plot = PlannedSidePlot(title=quest.title, hook=quest.hook, truth=quest.truth)
            _add_side_plot(notebook, plot)
    for clock in story.clocks:
        # Not a PlannedThreat, which needs more steps than an author may want.
        notebook.threats.append(Threat(id=_new_id(notebook), **clock.model_dump()))
    return notebook


def from_plan(plan: StoryPlan, turn: int, authored: Notebook | None = None) -> Notebook:
    """A new notebook. turn is the number of the turn about to be played.

    Side plots and threats in the authored notebook are kept, and come first.
    """
    notebook = authored.model_copy(deep=True) if authored else Notebook()
    notebook.next_hook_turn, notebook.retry_at = turn + FIRST_HOOK, 0
    for fact in plan.established:
        _add_fact(notebook, fact, established=True)
    main = plan.main
    notebook.main = MainPlot(
        id=_new_id(notebook),
        hook=main.hook,
        truth=main.truth,
        actors=main.actors,
        reveals=[Reveal(id=_new_id(notebook), text=text) for text in main.reveals],
        endings=main.endings,
    )
    for plot in plan.side_plots:
        _add_side_plot(notebook, plot)
    for threat in plan.threats:
        _add_threat(notebook, threat)
    return notebook


# --- What the Dungeon Master may use now -------------------------------------


def wants_side_plot(notebook: Notebook) -> bool:
    waiting = [
        plot
        for plot in notebook.side_plots
        if plot.status == "waiting" and plot.offers < MAX_OFFERS
    ]
    return len(waiting) < MIN_WAITING


def wants_threat(notebook: Notebook) -> bool:
    return not any(item.status in ("active", "waiting") for item in notebook.threats)


def choose_lead(notebook: Notebook | None, turn: int, *, in_combat: bool) -> Lead | None:
    """At most one lead the Dungeon Master may offer this turn."""
    if notebook is None or notebook.main is None:
        return None
    if in_combat or turn < notebook.next_hook_turn:
        return None
    if sum(plot.status == "open" for plot in notebook.side_plots) >= MAX_OPEN:
        return None
    leads: list[Lead] = [plot for plot in notebook.side_plots if plot.status == "waiting"]
    main = notebook.main
    # Once the player has discovered something, the main plot needs no more offers.
    if not main.over and not any(reveal.known for reveal in main.reveals):
        leads.insert(1, main)
    ready = [lead for lead in leads if lead.offers < MAX_OFFERS and turn >= lead.rests_until]
    # min() keeps the order among those offered equally often.
    return min(ready, key=lambda lead: lead.offers, default=None)


# --- After a turn ------------------------------------------------------------


def _update_plots(
    notebook: Notebook,
    update: NotebookUpdate,
    acts: Sequence[Act],
    lead_id: int | None,
    turn: int,
) -> None:
    main = notebook.main
    leads: list[Lead] = [main, *notebook.side_plots]
    offered = next((lead for lead in leads if lead.id == lead_id), None)
    if offered is not None and update.hook_used:
        offered.offers += 1
        offered.rests_until = turn + LEAD_REST
        notebook.next_hook_turn = turn + HOOK_PAUSE
    # One discovery each turn, and only the one the Dungeon Master was shown.
    hidden = story_acts.next_discovery(notebook, acts)
    if hidden is not None and hidden.id in update.revealed:
        hidden.known = True
    if update.main_plot_over and story_acts.may_end(notebook, acts):
        main.over = True
    statuses = {item.id: item.status for item in update.side_plots}
    for plot in notebook.side_plots:
        plot.status = statuses.get(plot.id, plot.status)


def _close_threat(notebook: Notebook, threat: Threat, status: str, text: str) -> None:
    """End a threat and remember how it went."""
    threat.status = status
    _add_fact(notebook, NewFact(about=[threat.title, *threat.about], text=text))


def _change_threat(notebook: Notebook, threat: Threat, update: ThreatUpdate, now: int) -> None:
    """What the player's actions did to a threat."""
    if update.change == "stopped":
        _close_threat(notebook, threat, "stopped", f"{threat.title} was stopped: {update.reason}")
        return
    if update.change == "setback" and threat.done:
        threat.done -= 1
        threat.sign_until = 0
    if update.next:
        threat.steps[threat.done] = update.next
    if update.change == "hastened":
        threat.since = max(0, threat.since - PACES[threat.unit][threat.pace])
    else:
        threat.since = now


def _move_threat(
    notebook: Notebook,
    update: ThreatUpdate | None,
    turn: int,
    minutes: int | None,
    *,
    in_combat: bool,
) -> None:
    """Let the one active threat react, or take a step if it is time. Never both."""
    unit, now = ("turn", turn) if minutes is None else ("day", minutes // world_service.DAY)
    threat = next((item for item in notebook.threats if item.status == "active"), None)
    if threat is None:
        threat = next((item for item in notebook.threats if item.status == "waiting"), None)
        if threat is not None:
            threat.status, threat.unit, threat.since = "active", unit, now
        return
    if threat.unit != unit or threat.since > now:
        # The map was turned on or off, or the world was replaced.
        threat.unit, threat.since = unit, now
    if update is not None:
        _change_threat(notebook, threat, update, now)
        return
    if in_combat or now - threat.since < PACES[unit][threat.pace]:
        return
    threat.done += 1
    threat.since, threat.sign_until = now, turn + SIGN_TURNS
    if threat.done >= len(threat.steps):
        text = f"{threat.title} came to pass: {threat.steps[-1]}"
        _close_threat(notebook, threat, "finished", text)


def advance(
    conn: sqlite3.Connection,
    turn_id: int,
    update: NotebookUpdate,
    *,
    lead_id: int | None,
    was_in_combat: bool,
) -> None:
    """Apply one turn. Call after the state changes, as they move the world's clock."""
    notebook = read(conn)
    if notebook.main is None:
        return
    turn = relationship_service.number_of_turn(conn, turn_id)
    row = conn.execute("SELECT in_combat FROM campaign_state WHERE id = 1").fetchone()
    in_combat = was_in_combat or bool(row and row["in_combat"])
    world = world_service.read_active(conn)

    # Only when asked for, so that the notebook does not fill with loose ends.
    if update.new_side_plot and wants_side_plot(notebook):
        _add_side_plot(notebook, update.new_side_plot)
    if update.new_threat and wants_threat(notebook):
        _add_threat(notebook, update.new_threat)
    acts = story_acts.acts_of(bible_service.read(conn))
    _update_plots(notebook, update, acts, lead_id, turn)
    removed = set(update.remove_facts)
    notebook.facts = [fact for fact in notebook.facts if fact.id not in removed]
    for fact in update.facts:
        _add_fact(notebook, fact)
    # After the discoveries, as they can end an act. The author's text stands alone, as a fact
    # has no room for more.
    for text in story_acts.advance(notebook, acts, update):
        _add_fact(notebook, NewFact(text=text), established=True)
    _move_threat(
        notebook, update.threat, turn, world.minutes if world else None, in_combat=in_combat
    )
    write(conn, notebook)
