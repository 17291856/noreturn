# noreturn

**It finds a failure in your distributed system. Then it finds the moment after which nobody could have prevented it.**

A test that fails tells you that a promise was broken: a write was acknowledged, and it is gone. The log of that run
tells you what was said. Neither tells you *when it was already too late*, and that is the question that leads to the
cause, because whatever turned at that moment is the bug.

Nobody can ask it of a system that ran once. noreturn runs the system inside one [virtax](https://virtax.dev) machine
and asks it many times:

1. **Hunt.** Three nodes, their network and their clients live in one machine. A point of that machine is the whole
   system at one instant: every process, socket, timer and packet in flight. noreturn forks points, does one more thing
   wrong in each fork (cuts the network, kills, pauses, slows), heals it, and checks the promise.
2. **Shrink.** Once a promise is broken, it leaves out every fault the failure does not need.
3. **Pin.** Along the shortest way to the failure it keeps points. A fork of each takes *every fault back at once* as it
   comes up, and then the promise is checked. Before some moment healing saves the system; after it, healing is too late.
   Two forks of one moment do not live the same life, so this is a search with noise: a Bayesian one, which puts forks
   where they tell the most, and then goes back to the last savable point and does it again, finer.
4. **Explain.** It compares what every node believed just before and just after, and shows what they wrote in between.
5. **Walk in.** Both moments are still points. `noreturn enter RUN` gives you a live machine from the last one that could
   be saved, to look at with your own hands.

The result is one page: [an example](docs/example-report.html), from the run below.

## What it found

Redis with three nodes and three Sentinels, `redis:7.4-alpine`. The promise: a write that Redis acknowledged is still there
after a failover.

Told nothing but the scenario, noreturn needed four forks and five minutes to break it: the master and its client are cut off
from the other two for 15 seconds, and 38 of 108 acknowledged writes are gone. Healed and checked twice more from the same
end, it broke both times. For the walk back below it was told the way (`--steps`) and given a longer one, a cut of 45
seconds, so that there is more to walk back over: 57 of 151 gone.

That this can happen is known, and Redis documents it. What a test does not tell is from when on it could not be prevented:

> **Healed within 17.6 s of the cut, 1 of 33 forks lost writes. Healed later than that, 32 of 35 did.**

![one dot for each fork, placed by when it was healed](docs/healed.png)

The journals say why, and it is not what we expected. Of the 33 forks that lost writes, 31 have a journal that reaches back
to the healing. In all 31 the Sentinel that led the failover won its vote *after* the network was whole again, 2.2 to 11.3 s
after. In 19 of them it had not even called the master down yet when the network came back: it did so 0.4 to 3.6 s later. The
report shows one at full length: 2.8 s after the healing a Sentinel calls the master down, at 3.9 s it takes that back, at
5.0 s it wins its vote and replaces the master all the same. Of the 34 forks that kept every write, one saw a new master at
all. So the write is not lost by the cut, but by a failover that begins or goes on although the old master can be reached
again, and that then makes the old master throw away what it alone had.

Our reading, which we did not test: a connection that was cut for 17 s does not come back with the network. TCP sends again
after ever longer waits, so for some seconds a Sentinel still hears nothing on a network that is whole.

`noreturn enter` walks into the last moment that could be saved, 9.2 s after the cut. The cut goes on there, and when we looked a
little later, two of the three nodes said `"redis":"master"`.

Does a cure cure? The same cut, from the same healthy point, again and again:

| | lives that lost writes | writes lost |
|---|---|---|
| as it was | 4 of 4 | 77 to 94 of 178 to 216 |
| `MIN_REPLICAS=1 MAX_LAG=10`, which the Redis documentation gives against this | 6 of 6 | 16 to 21 of 117 to 132 |
| `WAIT_FOR=1`, a client that counts a write only once a replica has it | 0 of 6 | none, with a new master in all six |

The setting makes the loss smaller and does not end it: for as long as it lets a lonely master go on, that master still says yes. `WAIT`
is no guarantee either, by Redis's own words; it held here six times.

These runs were made on an emulated processor, with every patience in the system stretched to match
(`down-after-milliseconds` is 12 s, and one Sentinel may ask for votes alone; [emulated.toml](demos/redis-sentinel/emulated.toml)). The seconds are
that system's own and not those of Redis on real hardware. The walk back took 75 forks and 31 minutes there.

## Running it

You need a virtax cluster (`VIRTAX_API` and `VIRTAX_API_KEY`, as for `vx`), Python 3.12 or later and Go 1.24 or later.

```sh
make                               # the two small programs that go into the machine
pip install -e .
noreturn hunt demos/redis-sentinel/scenario.toml
```

| | |
|---|---|
| `noreturn hunt SCENARIO` | hunt, shrink, pin, and write the page |
| `noreturn hunt SCENARIO --steps 'split n1\|n2,n3 @8000'` | you know the way; only pin it |
| `noreturn hunt SCENARIO --env MIN_REPLICAS=1 --env MAX_LAG=1` | the same system with another setting: does the cure cure? |
| `noreturn pin RUN --resolution 20` | pin it more finely, from the points that are still there |
| `noreturn again RUN --times 8` | live the same way again from the same healthy point: how often does it break? |
| `noreturn enter RUN [--at first]` | a live machine from the last savable moment, or from the first lost one |
| `noreturn clean RUN` | remove its machines and points |

On a host that emulates its processor, use `demos/redis-sentinel/emulated.toml`, which stretches every timeout.

## Your own system

A scenario is one TOML file: an image, the names of the nodes, what each runs, which faults may happen, and three
commands. `ready` says whether the system is whole, `probe` says what one node believes (as JSON; its `state` tells
situations apart, its `facts` are shown), and `check` says after healing whether the promise held (exit 0 or 1; anything else
means that it could not tell). [demos/redis-sentinel/scenario.toml](demos/redis-sentinel/scenario.toml) is a whole one.

The faults: `split n1|n2,n3`, `join`, `slow n1 200`, `kill n1/redis`, `start n1`, `pause n1/redis`, `resume n1/redis`.

## What it does with virtax

- **One machine holds the whole system**, a network namespace for each node. So one capture is a consistent cut of a distributed
  system, with the packets that were under way. No clocks have to be lined up and nothing is recorded or replayed.
- **It captures while the script runs.** `machine.capture` leaves the machine running, so one life of the system gives six or
  more moments. Where we measured it, the call that captures took 42 ms (median of 42, on an emulated host).
- **A fork knows what it is for from its host name.** virtax's init gives a fork its machine's name as it comes up. The
  agent inside, which was asleep in the point, sees `nr-…-judge` and takes every fault back at once, with no call from
  outside to wait for. How long that took, on the system's own clock, is measured for each fork and is in the report.
- **A point outlives its machine, and its host.** Our emulated test host crashed again and again under this load. After
  every restart the points were all there, and because noreturn writes its search down after each fork, it went on from
  the fork it had reached. A run can also be pinned more finely, or walked into, a day later.

## What we learned about forks and time

Four things that matter to anyone who judges a system by forking it:

- **A fork's wall clock leaps.** A fork sleeps in its point; when it comes up, its wall clock is set to now, and jumps
  forward by the point's age (we saw 12 s and 44 s). Its monotonic clock does not. Redis and Sentinel keep their timers by the
  wall clock, so in a fork Redis drops its replicas and Sentinel takes everybody for dead: a failure that the fork
  made, not the system. noreturn's agent therefore keeps the clock: a process of its own, scheduled before every other, sets the
  wall clock back to where it was in the point (`agent/clock.go`). It has to be a process of its own. As a goroutine of
  the agent it once came seconds too late on a busy host, and some forks then broke a promise that would have held.
- **The first moments of a fork are blind.** Nothing can be done in a fork until its agent has woken up. A
  judged fork is therefore healed a little *after* its moment; noreturn measures by how much, on the system's own clock,
  and the page says it. When it replays a stretch more finely, it starts from an earlier point, so that the stretch does
  not pass while the fork is still waking up, and lives on past the last moment by as much as a judged fork would.
- **Two forks of one point do not make their fault at the same time.** When noreturn lives a stretch again from before the
  fault, the fork takes its own while to wake up, and cuts the network that much earlier or later on the system's clock.
  Lives are therefore compared by the time since their own first fault, never by the clock.
- **A full pool looks like a hung system.** Old points hold room in the storage pool. When it ran out, no machine failed, but
  every write to a disk waited, and a Sentinel that waits for its disk starts no failover: the promise held for the wrong
  reason. The storage worker's log says so. `noreturn clean RUN` gives the room back.

The clock and the pool spoiled runs of ours, which we threw away. What a fork's processes wrote is
now kept beside each run (`runs/RUN/forks/`), so that an outcome can be checked and not only counted.

## Where it was measured

We had no machine with `/dev/kvm`, so the virtax host of every run here is itself emulated: QEMU 10.2.1 without KVM,
on a cloud box with four cores. Times are therefore several times longer than on real hardware, and we did not check
virtax's own figures. Running virtax this way crashed the host every few minutes until we found out why: in QEMU, any
virtual CPU that clears its x87 exceptions rewrites the flags of CPU 0 from its own thread, without a lock, and now and then
brings back "nested paging is on" just after a guest was left. [docs/qemu-ignne-race.patch](docs/qemu-ignne-race.patch) is
the change we ran with; it matters to nobody who has real hardware.

## How it is built

- `agent/` (Go, one static binary): the nodes' namespaces, bridges and processes, the faults, the journal, the healing and the check.
- `noreturn/hunt.py`: the search over forks, and the shrinking. `noreturn/pin.py` and `stats.py`: the noisy search for the turn.
- `noreturn/virtax_world.py`: everything that touches virtax. The search knows only `world.py`, so the tests run it against a
  world in the same process whose answer is known (`sim_world.py`).
- `make check` runs the tests, ruff, mypy, gofmt and vet.

## What to be careful with

- The turn is a statement about *healing everything at that moment*. It is not a proof that no cleverer rescue existed.
- A fork takes its faults back a little after the moment it was made from. The page says by how much.
- An outcome that is rare after the turn, or common before it, needs more forks (`--forks`, `--sure`); when the forks do not
  separate, noreturn says so and pins nothing.
- All nodes share one kernel and one clock, so clock skew and kernel faults of a single node cannot be tried.

## What is new here

All of it was written for the virtax Holiday Hackathon, from 24 December 2026. It uses virtax and its Python SDK, Redis as the system
under test, and the Go libraries `vishvananda/netlink` and `vishvananda/netns`.

Written by Cheng-En Jheng, NTUST EE, with an AI assistant, which wrote most of the code and ran the experiments.

Apache-2.0
