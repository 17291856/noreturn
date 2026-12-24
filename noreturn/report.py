"""The run's page: one file, no network, to be read by someone who was not there."""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable
from html import escape
from pathlib import Path
from typing import Any

from .hunt import Step
from .pin import Pinned, Stop
from .stats import cutoff, wilson
from .store import Run
from .world import Verdict

WIDE, LEFT, RIGHT = 960, 56, 20


def write(run: Run, path: Path) -> None:
    path.write_text(page(run))


def page(run: Run) -> str:
    parts = [_head(run), _numbers(run)]
    if run.pinned:
        parts += [_curves(run, run.pinned), _healed(run, run.pinned), _pair(run, run.pinned), _why(run, run.pinned)]
    if run.path:
        parts.append(_way(run))
    if run.lives:
        parts.append(_lives(run))
    parts += [_tree(run), _enter(run), _honest(run)]
    return _SHELL.replace("{{title}}", escape(f"{run.name}: noreturn")).replace("{{body}}", "\n".join(parts))


# Words.


def _ms(value: float) -> str:
    return f"{value:,.0f} ms".replace(",", " ")


def _seconds(value: float) -> str:
    return f"{value * 1000:.0f} ms" if value < 1 else f"{value:.1f} s"


def _first_act(run: Run) -> int:
    """When the first fault of the way was made; the page counts from it."""
    for step in run.path[1:]:
        for at, act in step.film.acts:
            if act != "nop":
                return at
    return run.path[0].end.t if run.path else 0


def _head(run: Run) -> str:
    promise = f'<p class="promise">The promise: {escape(run.promise)}.</p>'
    if run.pinned:
        title = _title(run, run.pinned)
    elif run.found is not None:
        title = "The promise was broken."
    else:
        title = f"The promise held in all {len(run.steps) - 1} forks."
    return f'<header><p class="kicker">{escape(run.name)}</p><h1>{title}</h1>{promise}</header>'


def _title(run: Run, pinned: Pinned) -> str:
    healed = _healings(pinned)
    line = cutoff(healed)
    if line is None:  # Too few that answered. The moments still tell it.
        last, first = pinned.last, pinned.first
        low, high = pinned.window
        return (
            f"From {_ms(low)} after the first fault, healing saved {last.held} of {last.held + last.broken} forks. "
            f"From {_ms(high)}, {first.held} of {first.held + first.broken}."
        )
    low, high = line
    early, late = [broke for at, broke in healed if at <= low], [broke for at, broke in healed if at >= high]
    return (
        f"Healed within {_ms(low)} of the first fault, {sum(early)} of {len(early)} forks broke the promise. "
        f"Healed after {_ms(high)}, {sum(late)} of {len(late)}."
    )


def _healings(pinned: Pinned) -> list[tuple[int, bool]]:
    """When each fork was healed, counted from the first fault, and whether it broke the promise all the same."""
    return sorted((at, broke) for stop in pinned.stops for at, broke in stop.healed)


def _numbers(run: Run) -> str:
    tiles: list[tuple[str, str, str]] = []
    if run.pinned:
        low, high = run.pinned.window
        tiles.append(
            ("Window between moments", _ms(high - low), f"{min(run.pinned.sure, 0.999):.1%} sure of the last round")
        )
        judged = sum(stop.broken + stop.held for stop in run.pinned.stops)
        tiles.append(("Healed forks that answered", str(judged), f"{run.pinned.forks} forks in the walk back"))
    tiles.append(("Forks in the hunt", str(len(run.steps) - 1), f"seed {run.seed}"))
    if run.costs.get("capture"):
        kept = run.costs["capture"]
        tiles.append(
            ("Keeping a moment", _seconds(statistics.median(kept)), f"median of {len(kept)}, seen from the caller")
        )
    if run.costs.get("fork"):
        made = run.costs["fork"]
        tiles.append(("Making a fork", _seconds(statistics.median(made)), f"median of {len(made)}, until it answers"))
    cells = "".join(
        f'<div class="tile"><dt>{escape(name)}</dt><dd>{escape(value)}</dd><p>{escape(more)}</p></div>'
        for name, value, more in tiles
    )
    return f'<dl class="tiles">{cells}</dl>'


# Pictures.


class _Scale:
    def __init__(self, low: float, high: float) -> None:
        self.low, self.high = low, max(high, low + 1)

    def __call__(self, value: float) -> float:
        return LEFT + (value - self.low) / (self.high - self.low) * (WIDE - LEFT - RIGHT)

    def ticks(self) -> list[float]:
        span = self.high - self.low
        step = 10 ** len(str(int(span / 5))) / 10 if span >= 5 else 1
        for more in (1, 2, 5, 10):
            if span / (step * more) <= 7:
                step *= more
                break
        first = -(-self.low // step) * step
        found = []
        while first <= self.high:
            found.append(first + 0.0)  # no "-0"
            first += step
        return found


def _axis(scale: _Scale, y: float, top: float) -> str:
    marks = "".join(
        f'<line class="grid" x1="{scale(at):.1f}" x2="{scale(at):.1f}" y1="{top}" y2="{y}"/>'
        f'<text class="tick" x="{scale(at):.1f}" y="{y + 18}" text-anchor="middle">{f"{at:,.0f}".replace(",", " ")}</text>'
        for at in scale.ticks()
    )
    return f'{marks}<line class="base" x1="{LEFT}" x2="{WIDE - RIGHT}" y1="{y}" y2="{y}"/>'


def _svg(height: float, inside: str, label: str) -> str:
    return f'<svg viewBox="0 0 {WIDE} {height:.0f}" role="img" aria-label="{escape(label)}">{inside}</svg>'


def _curves(run: Run, pinned: Pinned) -> str:
    low, high = pinned.window
    asked = [stop for stop in pinned.stops if stop.broken + stop.held]
    times = [stop.moment.since for stop in pinned.stops]
    whole = _Scale(min(times), max(times))
    near = max(high - low, 1) * 6
    close = _Scale(low - near, high + near)
    pictures = [("The whole way", whole)]
    if whole.high - whole.low > (close.high - close.low) * 1.5:
        pictures.append(("Close to the turn", close))
    figures = "".join(
        f"<figure><figcaption>{name}</figcaption>{_curve(run, asked, scale, low, high)}</figure>"
        for name, scale in pictures
    )
    rows = "".join(
        f"<tr><td>{_ms(stop.moment.since)}</td><td>{stop.round + 1}</td><td>{stop.broken}</td><td>{stop.held}</td>"
        f"<td>{stop.share:.0%}</td><td>{stop.low:.0%} to {stop.high:.0%}</td></tr>"
        for stop in sorted(asked, key=lambda one: one.moment.since)
    )
    return f"""<section><h2>How often healing came too late</h2>
<p>Each dot is one kept moment. Its forks took every fault back as they came up, and then the promise was checked. The
line through a dot is the 95% interval of the chance; few forks were spent far from the turn, so those lines are long.
Time runs from the first fault, on the clock of the system itself: each round is another life, with its first fault at
another time.</p>
{figures}
<details><summary>The same as a table</summary><table><thead><tr><th>Moment</th><th>Round</th><th>Broken</th><th>Held</th>
<th>Broken share</th><th>95% interval</th></tr></thead><tbody>{rows}</tbody></table></details></section>"""


def _curve(run: Run, stops: list[Stop], scale: _Scale, low: int, high: int) -> str:
    top, bottom = 34, 210
    inside = [_axis(scale, bottom, top)]
    for share in (0, 0.5, 1):
        y = bottom - share * (bottom - top)
        inside.append(f'<text class="tick" x="{LEFT - 8}" y="{y + 4}" text-anchor="end">{share:.0%}</text>')
        if share:
            inside.append(f'<line class="grid" x1="{LEFT}" x2="{WIDE - RIGHT}" y1="{y}" y2="{y}"/>')
    from_, to = scale(low), max(scale(high), scale(low) + 2)
    right = from_ > WIDE * 0.7
    inside.append(f'<rect class="turn" x="{from_:.1f}" y="{top}" width="{to - from_:.1f}" height="{bottom - top}"/>')
    inside.append(
        f'<text class="mark" x="{from_ - 6 if right else to + 6:.1f}" y="{top - 10}" '
        f'text-anchor="{"end" if right else "start"}">point of no return</text>'
    )
    for stop in stops:
        at = stop.moment.since
        if not scale.low <= at <= scale.high:
            continue
        x, y = scale(at), bottom - stop.share * (bottom - top)
        y1, y2 = bottom - stop.high * (bottom - top), bottom - stop.low * (bottom - top)
        tip = f"{_ms(at)}: broken {stop.broken} of {stop.broken + stop.held}"
        inside.append(
            f'<g class="dot" data-tip="{escape(tip)}"><rect x="{x - 9:.1f}" y="{top}" width="18" '
            f'height="{bottom - top}" fill="transparent"/><line x1="{x:.1f}" x2="{x:.1f}" y1="{y1:.1f}" y2="{y2:.1f}"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5"/></g>'
        )
    inside.append(
        f'<text class="tick" x="{WIDE - RIGHT}" y="{bottom + 36}" text-anchor="end">ms after the first fault</text>'
    )
    return _svg(bottom + 44, "".join(inside), "Share of healed forks that broke the promise, by moment")


def _healed(run: Run, pinned: Pinned) -> str:
    """Every fork at the instant its faults were gone, which is some time after the moment it was made of."""
    healed = _healings(pinned)
    line = cutoff(healed)
    if line is None:
        return ""
    low, high = line
    scale = _Scale(min(healed[0][0], 0), healed[-1][0])
    piles = {row: _piled([scale(at) for at, broke in healed if broke is row]) for row in (False, True)}
    high_as = {row: 12 * max(pile, default=0) for row, pile in piles.items()}
    top = 24
    floor = {False: top + 18 + high_as[False]}
    floor[True] = floor[False] + 30 + high_as[True]
    bottom = floor[True] + 26
    inside = [_axis(scale, bottom, top)]
    for broke, name in ((False, "held"), (True, "broken")):
        inside.append(f'<text class="tick" x="{LEFT - 12}" y="{floor[broke] + 4}" text-anchor="end">{name}</text>')
    from_, to = scale(low), max(scale(high), scale(low) + 2)
    inside.append(f'<rect class="turn" x="{from_:.1f}" y="{top}" width="{to - from_:.1f}" height="{bottom - top}"/>')
    level = {row: iter(pile) for row, pile in piles.items()}
    for at, broke in healed:
        y = floor[broke] - 12 * next(level[broke])
        inside.append(
            f'<g class="one {"broken" if broke else "held"}" data-tip="healed at {_ms(at)}: '
            f'{"broken" if broke else "held"}"><circle cx="{scale(at):.1f}" cy="{y}" r="6"/></g>'
        )
    inside.append(
        f'<text class="tick" x="{WIDE - RIGHT}" y="{bottom + 36}" text-anchor="end">ms from the first fault to healing</text>'
    )
    early = [broke for at, broke in healed if at <= low]
    late = [broke for at, broke in healed if at >= high]
    return f"""<section><h2>When healing really came</h2>
<p>A fork needs a while to wake before it can take its faults back, and no two need the same. Here each dot is one fork, at
the instant when its faults were gone. The line that parts them best lies between {_ms(low)} and {_ms(high)}: of the forks
healed before it {sum(early)} of {len(early)} broke, of those healed after it {sum(late)} of {len(late)}.</p>
<figure>{_svg(bottom + 44, "".join(inside), "Every healed fork, by the instant of healing")}</figure></section>"""


def _piled(places: list[float]) -> list[int]:
    """How high each dot lies when dots that would cover each other are piled up. The places are in order."""
    ends: list[float] = []
    levels: list[int] = []
    for x in places:
        level = next((at for at, end in enumerate(ends) if x - end >= 12), len(ends))
        ends[level : level + 1] = [x]
        levels.append(level)
    return levels


def _pair(run: Run, pinned: Pinned) -> str:
    """The rescue that came just in time beside the one that came just too late."""
    if pinned.saved is None or pinned.lost is None:
        return ""

    def side(name: str, one: Verdict) -> str:
        lines = [line for line in one.lines if line.t >= one.t - 2000]
        shown = "".join(
            f'<li><span class="when">{line.t - one.t:+} ms</span><span class="who">{escape(line.node)}/{escape(line.proc)}'
            f"</span><span>{escape(line.text)}</span></li>"
            for line in lines[:40]
        )
        wrote = f'<ol class="lines">{shown}</ol>' if shown else "<p>No process wrote a line.</p>"
        more = f"<p>{len(lines) - 40} more lines are in the run's file.</p>" if len(lines) > 40 else ""
        why = f", {escape(one.why)}" if one.why else ""
        return f"<h3>{name}: healed at {_ms(one.since)}{why}</h3>{wrote}{more}"

    return f"""<section><h2>After healing: one that held, one that broke</h2>
<p>The two forks beside that line: the last that held before it, and the first that broke after it. This is what each
wrote from two seconds before its faults were gone. Times count from that instant.</p>
{side("Held", pinned.saved)}{side("Broke", pinned.lost)}</section>"""


def _why(run: Run, pinned: Pinned) -> str:
    rows = "".join(
        f"<tr><td><code>{escape(where)}</code></td><td>{_told(before)}</td><td>{_told(after)}</td></tr>"
        for where, before, after in pinned.changed[:60]
    )
    changed = (
        f"<table><thead><tr><th>What</th><th>The last savable moment</th><th>The next one</th></tr></thead><tbody>{rows}</tbody></table>"
        if rows
        else "<p>What the nodes said of themselves is the same on both sides: the probe does not show what turned.</p>"
    )
    start = pinned.last.moment.t
    lines = "".join(
        f'<li><span class="when">+{line.t - start} ms</span><span class="who">{escape(line.node)}/{escape(line.proc)}'
        f"</span><span>{escape(line.text)}</span></li>"
        for line in pinned.lines[:80]
    )
    wrote = f'<ol class="lines">{lines}</ol>' if lines else "<p>No process wrote a line in between.</p>"
    seen = ""
    if pinned.before and pinned.after:
        seen = (
            "<p>One more fork of each moment was not healed, but asked. All its nodes had answered by "
            f"{_ms(pinned.before.look.since)} after the first fault, and by {_ms(pinned.after.look.since)}.</p>"
        )
    return f"""<section><h2>What went on without healing</h2>{seen}
<h3>What the nodes believed, before and after</h3>{changed}
<h3>What they wrote in between</h3>{wrote}</section>"""


def _told(value: Any) -> str:
    if value is None:
        return "<i>nothing</i>"
    return escape(value if isinstance(value, str) else json.dumps(value))


def _way(run: Run) -> str:
    zero = _first_act(run)
    items = []
    for step in run.path[1:]:
        at = step.film.acts[0][0] if step.film.acts else (step.start.t if step.start else 0)
        act = "nothing is done" if step.act == "nop" else f"<code>{escape(step.act or '')}</code>"
        items.append(f"<li>at {_ms(at - zero)}: {act}, then {_ms(step.dwell)} go by</li>")
    broke = run.path[-1].film.verdict
    short = (
        f" It is what was left after {run.shrink_forks} forks tried to do without each step."
        if run.shrink_forks
        else ""
    )
    return f"""<section><h2>The way to it</h2><ol>{"".join(items)}</ol>
<p>Then everything is healed and checked: <strong>{escape(broke.outcome)}</strong>, {escape(broke.why)}.{short}</p></section>"""


def _lives(run: Run) -> str:
    rows = "".join(
        f"<tr><td>{number}</td><td>{one.outcome}</td><td>{escape(one.why)}</td><td><code>{_told(one.facts)}</code></td></tr>"
        for number, one in enumerate(run.lives, 1)
    )
    broke = sum(one.outcome == "broken" for one in run.lives)
    return f"""<section><h2>The same way, lived again</h2><p>From the same healthy point, with the same faults. The promise was
broken in {broke} of {len(run.lives)} lives.</p>
<table><thead><tr><th>Life</th><th>Outcome</th><th>Why</th><th>What the check found</th></tr></thead><tbody>{rows}</tbody></table>
</section>"""


def _tree(run: Run) -> str:
    """Every fork of the hunt: along the way of the system's time, a row each."""
    if len(run.steps) < 2:
        return ""
    children: dict[int, list[Step]] = {}
    for step in run.steps[1:]:
        children.setdefault(step.parent or 0, []).append(step)
    order: list[Step] = []

    def visit(step: Step) -> None:
        order.append(step)
        for child in children.get(step.id, []):
            visit(child)

    visit(run.steps[0])
    won: set[int] = set()
    at = run.found
    while at is not None:
        won.add(at)
        at = run.steps[at].parent
    root = run.steps[0].end.t
    scale = _Scale(0, max(step.end.t for step in run.steps) - root)
    high, top = 22, 12
    row = {step.id: number for number, step in enumerate(order[1:])}
    bottom = top + high * len(row) + 4
    inside = [_axis(scale, bottom, top)]
    for step in order[1:]:
        parent = run.steps[step.parent or 0]
        y = top + high * row[step.id] + high / 2
        x1, x2 = scale(parent.end.t - root), scale(step.end.t - root)
        above = top + high * row[parent.id] + high / 2 if parent.id in row else top
        kind = "won" if step.id in won else step.film.verdict.outcome
        sign = {"held": "○", "broken": "✕", "unclear": "?"}[step.film.verdict.outcome]
        tip = f"{step.act} for {step.dwell} ms: {step.film.verdict.outcome} {step.film.verdict.why}"
        # The label goes where there is room for it.
        room = x2 + 200 < WIDE
        inside.append(
            f'<g class="fork {kind}" data-tip="{escape(tip)}"><rect x="{x1:.1f}" y="{y - high / 2}" '
            f'width="{max(x2 - x1, 8):.1f}" height="{high}" fill="transparent"/>'
            f'<path d="M{x1:.1f} {above:.1f}V{y:.1f}H{x2:.1f}"/>'
            f'<text x="{x2 + 6 if room else x1 - 6:.1f}" y="{y + 4:.1f}" text-anchor="{"start" if room else "end"}">'
            f"{sign} {escape(step.act or '')}</text></g>"
        )
    held = sum(step.film.verdict.outcome == "held" for step in run.steps[1:])
    legend = "○ healed and held · ✕ healed and broken · ? no answer · thick: the way to the failure"
    return f"""<section><h2>The hunt</h2><p>Every row is a fork of a moment that was already reached, so none of them
began again from the start. {held} of {len(run.steps) - 1} held.</p>
<figure><figcaption>{legend}</figcaption>{_svg(bottom + 40, "".join(inside), "Every fork of the hunt")}
<p class="unit">ms after the system was whole</p></figure></section>"""


def _enter(run: Run) -> str:
    if not run.pinned:
        return ""
    return f"""<section><h2>Walk in</h2><p>Both moments are still points on the cluster. This gives a live machine from the
last one that could be saved, with every node, socket and packet as it was:</p><pre>noreturn enter {run.id}
noreturn enter {run.id} --at first</pre></section>"""


def _honest(run: Run) -> str:
    items: list[str] = []
    if run.note:
        items.append(escape(run.note))
    if run.lag:
        items.append(
            f"A fork took its faults back {_ms(statistics.median(run.lag))} (median; at most {_ms(max(run.lag))}) of the "
            "system's own time after the moment it was made from. The point of no return is placed by the moments; when "
            "each fork was really healed is shown apart."
        )
    if run.lost:
        items.append(f"{len(run.lost)} forks were lost to the machine or the cluster, and were made again.")
    if run.pinned:
        asked = [stop for stop in run.pinned.stops if stop.broken + stop.held]
        before = [stop for stop in asked if stop.moment.since <= run.pinned.last.moment.since]
        after = [stop for stop in asked if stop.moment.since >= run.pinned.first.moment.since]
        items.append(f"Before the turn {_share(before)} healed forks broke, after it {_share(after)}.")
        items.append(
            "Two forks of one moment do not live the same life, so each round is a search with noise, and the finer "
            "rounds replay the last stretch rather than cut the first life thinner."
        )
    took = ", ".join(f"{name} {seconds / 60:.1f} min" for name, seconds in run.took.items())
    items.append(f"Run {run.id}, begun {escape(run.began)}{f'; {took}' if took else ''}. Image {escape(run.image)}.")
    return f"<section><h2>What to know about these numbers</h2><ul>{''.join(f'<li>{one}</li>' for one in items)}</ul></section>"


def _share(stops: Iterable[Stop]) -> str:
    every = list(stops)
    broken = sum(stop.broken for stop in every)
    of = broken + sum(stop.held for stop in every)
    low, high = wilson(broken, of)
    return f"{broken} of {of} ({low:.0%} to {high:.0%})"


_SHELL = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{title}}</title><style>
:root{color-scheme:light;--page:#fafaf8;--card:#fff;--ink:#191919;--soft:#666;--line:#e4e4e0;--blue:#257de0;--bad:#dc3c3d;--wash:#dc3c3d22}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#111;--card:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#333;--blue:#338ced;--bad:#dc3c3d;--wash:#dc3c3d44}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1040px;margin:0 auto;padding:48px 20px 80px}
h1{font-size:clamp(26px,4vw,42px);line-height:1.15;letter-spacing:-.02em;margin:.2em 0 .4em;max-width:22em;text-wrap:balance}
h2{font-size:22px;margin:0 0 .4em}h3{font-size:16px;margin:1.6em 0 .5em}.kicker{margin:0;color:var(--soft);font-family:ui-monospace,monospace}
.promise{font-size:18px;color:var(--soft);margin:0}section{margin-top:56px}section>p{max-width:46em}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:1px;margin:36px 0 0;background:var(--line);border:1px solid var(--line)}
.tile{background:var(--card);padding:16px}.tile dt{color:var(--soft);font-size:14px}.tile dd{margin:2px 0;font-size:28px;font-weight:600}.tile p{margin:0;color:var(--soft);font-size:13px}
figure{margin:20px 0 0;background:var(--card);border:1px solid var(--line);padding:14px 14px 8px;overflow-x:auto}figcaption{font-size:14px;color:var(--soft)}
svg{display:block;width:100%;min-width:640px;height:auto;font:12px system-ui,sans-serif}.grid{stroke:var(--line)}.base{stroke:var(--soft)}
.tick{fill:var(--soft)}.mark{fill:var(--ink);font-weight:600}.turn{fill:var(--wash);stroke:var(--bad);stroke-width:1}
.dot line{stroke:var(--blue);stroke-width:2;opacity:.45}.dot circle{fill:var(--blue);stroke:var(--card);stroke-width:2}
.one circle{stroke:var(--card);stroke-width:2}.one.held circle{fill:var(--blue)}.one.broken circle{fill:var(--bad)}
.dot:hover line{opacity:1}.fork path{fill:none;stroke:var(--soft);stroke-width:1.5;opacity:.6}.fork text{fill:var(--soft)}
.fork.won path{stroke:var(--bad);stroke-width:4;opacity:1}.fork.won text,.fork.broken text{fill:var(--ink);font-weight:600}.fork:hover path{opacity:1}
.unit{margin:0;text-align:right;font-size:12px;color:var(--soft)}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}th{color:var(--soft);font-weight:500}
details{margin-top:14px}summary{cursor:pointer;color:var(--soft)}code,pre,.lines{font-family:ui-monospace,monospace;font-size:13px}
pre{background:var(--card);border:1px solid var(--line);padding:14px;overflow-x:auto}
.lines{list-style:none;padding:0;margin:0;border-top:1px solid var(--line)}.lines li{display:grid;grid-template-columns:76px 110px 1fr;gap:10px;padding:5px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.when,.who{color:var(--soft)}#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--page);padding:6px 9px;font-size:13px;max-width:340px;opacity:0;z-index:2}
@media (max-width:600px){.lines li{grid-template-columns:70px 1fr}.lines li span:last-child{grid-column:1/-1}}
</style></head><body><main>
{{body}}
</main><div id="tip" role="status"></div><script>
const tip=document.getElementById("tip");
document.addEventListener("pointermove",e=>{const g=e.target.closest&&e.target.closest("[data-tip]");
if(!g){tip.style.opacity=0;return}tip.textContent=g.dataset.tip;tip.style.opacity=1;
tip.style.left=Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8)+"px";tip.style.top=Math.min(e.clientY+14,innerHeight-tip.offsetHeight-8)+"px"});
</script></body></html>
"""
