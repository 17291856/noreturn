"""The command, the run it keeps and the page it writes, on the world in this process."""

import contextlib
from html.parser import HTMLParser
from typing import ClassVar

import pytest

from noreturn import cli
from noreturn.scenario import BadScenario, load
from noreturn.sim_world import SimWorld
from noreturn.store import read

SCENARIO = """
name = "a leader & two others"
promise = "what was acknowledged is <there>"
[machine]
image = "none"
files = { "/nr/one" = "one.sh" }
[system]
nodes = ["a", "b", "c"]
check = ["true"]
env = { PATIENCE = "1", KEPT = "yes" }
[[system.proc]]
name = "server"
run = ["true"]
[faults]
acts = ["split a|b,c", "join", "slow b 200", "nop"]
dwell_ms = [500, 1500, 4000]
"""


class World(SimWorld):
    patience_ms = 3000
    cluster: ClassVar[dict] = {}
    """Its points, which outlive a command as they do on a cluster."""

    def __init__(self, *_, say, **__):
        super().__init__(seed=3, patience=self.patience_ms, kept=self.cluster, count=len(self.cluster))
        self.costs, self.lag, self.lost, self.say = {"capture": [0.03, 0.05], "fork": [0.4]}, [12], [], say


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    @contextlib.asynccontextmanager
    async def cluster():
        yield None

    (tmp_path / "one.sh").write_text("")
    (tmp_path / "scenario.toml").write_text(SCENARIO)
    built = tmp_path / "nr-agent"
    built.write_text("")
    monkeypatch.setattr(cli, "BUILT", built)
    monkeypatch.setattr(cli, "_cluster", cluster)
    monkeypatch.setattr(cli, "VirtaxWorld", World)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "scenario.toml"


def _only(tmp_path):
    [home] = (tmp_path / "runs").iterdir()
    return home


class Balanced(HTMLParser):
    """Every element that is opened is closed, in order."""

    def __init__(self):
        super().__init__()
        self.open = []

    def handle_starttag(self, tag, attrs):
        if tag not in ("meta", "br"):
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        assert self.open.pop() == tag


def _page(home):
    page = (home / "report.html").read_text()
    reader = Balanced()
    reader.feed(page)
    assert reader.open == []
    return page


@pytest.mark.parametrize("steps", [[], ["--steps", "slow b 200 @500; split a|b,c @4000"]])
def test_a_hunt_ends_in_a_run_and_a_page(scenario, tmp_path, steps):
    assert cli.main(["hunt", str(scenario), "--note", "a <simulated> world", *steps]) == 0
    home = _only(tmp_path)
    run = read(home)
    assert run.pinned is not None
    low, high = run.pinned.window
    assert 0 < high - low <= 100
    assert {step.act for step in run.path[1:]} - {"nop"} == {"split a|b,c"}
    page = _page(home)
    assert "point of no return" in page
    assert "a &lt;simulated&gt; world" in page
    assert "I am the leader now" in page
    assert "what was acknowledged is &lt;there&gt;" in page
    assert "When healing really came" in page
    assert all(len(stop.healed) == stop.broken + stop.held for stop in run.pinned.stops)
    assert run.pinned.saved.outcome == "held"
    assert run.pinned.lost.outcome == "broken"
    assert "{{" not in page


def test_a_run_is_read_back_as_it_was_written(scenario, tmp_path):
    cli.main(["hunt", str(scenario)])
    home = _only(tmp_path)
    run = read(home)
    run.save(tmp_path / "again")
    assert (tmp_path / "again" / run.id / "run.json").read_text() == (home / "run.json").read_text()


def test_a_run_can_be_pinned_more_finely_later(scenario, tmp_path):
    cli.main(["hunt", str(scenario), "--no-pin"])
    home = _only(tmp_path)
    assert read(home).pinned is None
    assert "The promise was broken" in _page(home)
    assert cli.main(["pin", home.name, "--resolution", "20"]) == 0
    low, high = read(home).pinned.window
    assert high - low <= 20


def test_a_way_can_be_lived_again(scenario, tmp_path):
    cli.main(["hunt", str(scenario), "--no-pin", "--steps", "split a|b,c @4000"])
    home = _only(tmp_path)
    assert cli.main(["again", home.name, "--times", "3"]) == 0
    assert [one.outcome for one in read(home).lives] == ["broken"] * 3
    assert "broken in 3 of 3 lives" in _page(home)


def test_a_promise_that_holds_is_said_to_have_held(scenario, tmp_path, monkeypatch):
    monkeypatch.setattr(World, "patience_ms", 10**9)
    assert cli.main(["hunt", str(scenario), "--budget", "9"]) == 0
    assert "The promise held in all" in _page(_only(tmp_path))


@pytest.mark.parametrize(
    "told", [["pin", "nothing"], ["hunt", "nowhere.toml"], ["hunt", "scenario.toml", "--steps", "split a|b"]]
)
def test_what_is_not_there_is_said_in_a_line(scenario, told, capsys):
    assert cli.main(told) == 1
    assert capsys.readouterr().err.startswith("noreturn: ")


def test_a_scenario_goes_over_the_one_it_extends(scenario, tmp_path):
    (tmp_path / "over.toml").write_text('extends = "scenario.toml"\n[system.env]\nPATIENCE = "9"\n')
    over = load(tmp_path / "over.toml", ("KEPT=no",))
    assert over.env == ("PATIENCE=9", "KEPT=yes", "KEPT=no")
    assert over.nodes == load(scenario).nodes


@pytest.mark.parametrize(
    ("old", "new"), [('"b", "c"', '"B/", "c"'), ("[500, 1500, 4000]", "[]"), ("one.sh", "two.sh"), ("check", "chekc")]
)
def test_a_scenario_that_cannot_be_meant_is_refused(scenario, old, new):
    scenario.write_text(SCENARIO.replace(old, new))
    with pytest.raises(BadScenario):
        load(scenario)
