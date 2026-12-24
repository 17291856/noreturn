// nr-agent holds a whole distributed system inside one virtax machine: it gives each node a network namespace, runs
// the nodes' processes, injects faults, plays a script of them, and judges the system.
//
// Its state is ordinary memory, so a point of the machine keeps it, and a machine made from the point carries on with
// it. A fork learns what it is for from its own host name, which virtax's init sets as the fork comes up: no call from
// outside is waited for, so nothing of the network between the caller and the machine gets into what is measured.
//
//	nr-NAME-judge   take every fault back at once, let the system settle, and check it
//	nr-NAME-look    note at once what every node believes, and carry on
//	nr-NAME-play    carry on with the script that was running when the point was taken
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"time"

	"golang.org/x/sys/unix"
)

const defaultSocket = "/run/nr-agent.sock"

type step struct {
	At  int64  `json:"at"` // Milliseconds after the script began.
	Act string `json:"act"`
}

type request struct {
	Op     string `json:"op"`
	Node   string `json:"node"`
	Act    string `json:"act"`
	ID     string `json:"id"` // A script's name: asked again by the same name, it is not begun twice.
	Steps  []step `json:"steps"`
	ForMS  int64  `json:"for_ms"`
	After  int64  `json:"after"`
	Until  int64  `json:"until"`
	WaitMS int64  `json:"wait_ms"`
}

type verdict struct {
	Outcome string          `json:"outcome"` // "held", "broken", or "unclear" when the check never got an answer.
	Why     string          `json:"why"`
	Facts   json.RawMessage `json:"facts,omitempty"`
	From    int64           `json:"from"` // When the faults were taken back, on the machine's clock.
	Took    int64           `json:"took"`
}

type played struct {
	Acts []step `json:"acts"` // What was done, at the machine's own time.
	Done bool   `json:"done"`
	End  int64  `json:"end"`
}

type agent struct {
	sys *system
	log *journal

	mu      sync.Mutex
	halt    context.CancelFunc // Ends the script that is playing.
	script  *played
	named   string // The script's name, and when it began.
	began   int64
	over    chan struct{} // Closed when the script has ended.
	judged  chan struct{} // Closed when the verdict is there.
	verdict *verdict
	woke    int64 // When this machine came up from a point, 0 in the machine that booted.
	host    string
	seen    any   // What the nodes believed as this machine came up, when it is a look.
	saw     int64 // When the last of them had answered.
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "clock" { // The agent starts this for itself.
		fmt.Fprintln(os.Stderr, "the clock is not kept:", keepClock())
		os.Exit(1)
	}
	if len(os.Args) < 3 {
		fmt.Fprintln(os.Stderr, "usage: nr-agent serve SYSTEM.json | nr-agent ctl REQUEST | nr-agent in NODE COMMAND...")
		os.Exit(2)
	}
	socket := os.Getenv("NR_SOCKET")
	if socket == "" {
		socket = defaultSocket
	}
	var err error
	switch os.Args[1] {
	case "serve":
		err = serve(os.Args[2], socket)
	case "ctl":
		err = ctl(os.Args[2], socket)
	case "in":
		err = in(os.Args[2], os.Args[3:], socket)
	default:
		err = fmt.Errorf("no command is called %q", os.Args[1])
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "nr-agent:", err)
		os.Exit(1)
	}
}

// ctl puts one request to the agent. For a hand at a shell a bare word is enough, and the journal comes as text.
func ctl(text, socket string) error {
	word := !strings.HasPrefix(text, "{")
	if word {
		text = fmt.Sprintf(`{"op":%q}`, text)
	}
	said, err := put(text, socket)
	if err != nil {
		return err
	}
	var lines []line
	if word && json.Unmarshal(said, &lines) == nil {
		for _, one := range lines {
			fmt.Printf("%9d ms  %-20s %s\n", one.T, strings.Trim(one.Node+"/"+one.Proc, "/"), one.Text)
		}
		return nil
	}
	_, err = os.Stdout.Write(said)
	return err
}

func put(text, socket string) ([]byte, error) {
	conn, err := net.Dial("unix", socket)
	if err != nil {
		return nil, err
	}
	defer conn.Close()
	if _, err := fmt.Fprintln(conn, text); err != nil {
		return nil, err
	}
	return io.ReadAll(conn)
}

// in becomes COMMAND on NODE's network: the addresses, the routes and the faults it sees are the node's own.
func in(node string, command []string, socket string) error {
	if len(command) == 0 {
		return errors.New("in NODE needs a command")
	}
	said, err := put(fmt.Sprintf(`{"op":"space","node":%q}`, node), socket)
	if err != nil {
		return err
	}
	var where struct{ Path, Error string }
	if err := json.Unmarshal(said, &where); err != nil {
		return err
	}
	if where.Error != "" {
		return errors.New(where.Error)
	}
	program, err := exec.LookPath(command[0])
	if err != nil {
		return err
	}
	space, err := os.Open(where.Path)
	if err != nil {
		return err
	}
	runtime.LockOSThread()
	if err := unix.Setns(int(space.Fd()), unix.CLONE_NEWNET); err != nil {
		return fmt.Errorf("the network of %s cannot be entered: %w", node, err)
	}
	return unix.Exec(program, command, os.Environ())
}

func serve(path, socket string) error {
	text, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var spec systemSpec
	decoder := json.NewDecoder(bytes.NewReader(text))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&spec); err != nil {
		return fmt.Errorf("%s: %w", path, err)
	}
	log := &journal{born: time.Now()}
	sys, err := newSystem(spec, log)
	if err != nil {
		return err
	}
	host, _ := os.Hostname()
	a := &agent{sys: sys, log: log, host: host}
	_ = os.Remove(socket)
	listener, err := net.Listen("unix", socket)
	if err != nil {
		return err
	}
	if err := sys.beginAll(); err != nil {
		return err
	}
	runtime.GOMAXPROCS(4) // One waits for the name to change; the others must not keep it from running when it does.
	if err := a.startClock(); err != nil {
		return err
	}
	go a.watchName()
	for {
		conn, err := listener.Accept()
		if err != nil {
			return err
		}
		go a.answer(conn)
	}
}

const nameFile = "/proc/sys/kernel/hostname"

// watchName notices that this machine is a fork: its host name is no longer the one it had. The kernel wakes whoever
// polls the name's file when the name changes, so nothing is spent on waiting and nothing is lost to it.
func (a *agent) watchName() {
	named, err := os.Open(nameFile)
	if err != nil {
		a.log.say("", "noreturn", "the host name cannot be watched: "+err.Error())
		return
	}
	defer named.Close()
	if err := goFirst(40); err != nil {
		a.log.say("", "noreturn", "whoever watches the name is a thread like any other: "+err.Error())
	}
	name := make([]byte, 256)
	for {
		n, err := unix.Pread(int(named.Fd()), name, 0)
		if err != nil {
			a.log.say("", "noreturn", "the host name cannot be read: "+err.Error())
			return
		}
		host := strings.TrimSpace(string(name[:n]))
		if host == a.host {
			// Woken by a change alone; the second is for a kernel that would not say.
			_, _ = unix.Poll([]unix.PollFd{{Fd: int32(named.Fd()), Events: unix.POLLPRI}}, 1000)
			continue
		}
		a.mu.Lock()
		a.host, a.woke = host, a.log.now()
		a.verdict, a.judged, a.seen = nil, nil, nil
		a.mu.Unlock()
		a.log.say("", "noreturn", "came up as "+host)
		switch {
		case strings.HasSuffix(host, "-judge"):
			a.judge()
		case strings.HasSuffix(host, "-look"):
			seen := a.probe()
			a.mu.Lock()
			a.seen, a.saw = seen, a.log.now()
			a.mu.Unlock()
		}
	}
}

func (a *agent) answer(conn net.Conn) {
	defer conn.Close()
	text, err := bufio.NewReader(conn).ReadString('\n')
	if err != nil {
		return
	}
	var asked request
	var said any
	if err = json.Unmarshal([]byte(text), &asked); err == nil {
		said, err = a.do(asked)
	}
	if err != nil {
		said = map[string]string{"error": err.Error()}
	}
	_ = json.NewEncoder(conn).Encode(said)
}

func (a *agent) do(asked request) (any, error) {
	switch asked.Op {
	case "status":
		return a.status(), nil
	case "at": // The status, once the machine's clock says UNTIL.
		time.Sleep(time.Duration(asked.Until-a.log.now()) * time.Millisecond)
		return a.status(), nil
	case "ready":
		if len(a.sys.spec.Ready) == 0 {
			return verdict{Outcome: "held"}, nil
		}
		return a.ask(a.sys.spec.Ready, a.sys.spec.ReadyMS), nil
	case "act":
		return a.status(), a.sys.act(asked.Act)
	case "play":
		return a.play(asked.ID, asked.Steps, asked.ForMS), nil
	case "played":
		return a.waitPlayed(asked.WaitMS), nil
	case "judge":
		a.judge()
		return a.status(), nil
	case "verdict":
		return a.waitVerdict(asked.WaitMS)
	case "probe":
		return a.probe(), nil
	case "space":
		path, err := a.sys.fabric.space(asked.Node)
		return map[string]string{"path": path}, err
	case "journal":
		return a.log.between(asked.After, asked.Until), nil
	}
	return nil, fmt.Errorf("no operation is called %q", asked.Op)
}

func (a *agent) status() map[string]any {
	a.mu.Lock()
	defer a.mu.Unlock()
	return map[string]any{"now": a.log.now(), "woke": a.woke, "host": a.host, "faults": a.sys.faults(), "seen": a.seen, "saw": a.saw}
}

// play does each step at its time and then lets the system run until FOR has passed, by the machine's own clock. It
// is a goroutine in the machine's memory: a point taken half way through holds the half that is still to come.
func (a *agent) play(id string, steps []step, forMS int64) any {
	ctx, cancel := context.WithCancel(context.Background())
	run := &played{Acts: []step{}}
	over := make(chan struct{})
	a.mu.Lock()
	defer a.mu.Unlock()
	if id != "" && id == a.named {
		cancel()
		return map[string]any{"began": a.began}
	}
	if a.halt != nil {
		a.halt()
	}
	began := time.Now()
	a.halt, a.script, a.over, a.named, a.began = cancel, run, over, id, a.log.now()
	at := func(ms int64) bool {
		select {
		case <-ctx.Done():
			return false
		case <-time.After(time.Until(began.Add(time.Duration(ms) * time.Millisecond))):
			return true
		}
	}
	go func() {
		defer close(over)
		for _, s := range steps {
			if !at(s.At) {
				return
			}
			done := step{At: a.log.now(), Act: s.Act}
			if err := a.sys.act(s.Act); err != nil {
				done.Act += " (failed: " + err.Error() + ")"
			}
			a.log.say("", "noreturn", fmt.Sprintf("done in %d ms: %s", a.log.now()-done.At, done.Act))
			a.mu.Lock()
			run.Acts = append(run.Acts, done)
			a.mu.Unlock()
		}
		if at(forMS) {
			a.mu.Lock()
			run.Done, run.End = true, a.log.now()
			a.mu.Unlock()
		}
	}()
	return map[string]any{"began": a.began}
}

func (a *agent) waitPlayed(waitMS int64) any {
	a.mu.Lock()
	over := a.over
	a.mu.Unlock()
	if over != nil {
		select {
		case <-over:
		case <-time.After(time.Duration(waitMS) * time.Millisecond):
		}
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.script == nil {
		return played{Acts: []step{}}
	}
	return *a.script
}

// judge takes every fault back, waits for the system to settle, and asks the check whether the promise still holds.
// What the check breaks does not matter: whoever wants the state from before it has a point of it.
func (a *agent) judge() {
	a.mu.Lock()
	if a.judged != nil {
		a.mu.Unlock()
		return
	}
	if a.halt != nil {
		a.halt()
	}
	done := make(chan struct{})
	a.judged = done
	a.mu.Unlock()
	healed := a.sys.act("heal")
	from := a.log.now()
	go func() {
		var found verdict
		if healed != nil {
			found = verdict{Outcome: "unclear", Why: "the faults could not be taken back: " + healed.Error()}
		} else {
			time.Sleep(time.Duration(a.sys.spec.SettleMS) * time.Millisecond)
			found = a.ask(a.sys.spec.Check, a.sys.spec.PatienceMS)
		}
		found.From, found.Took = from, a.log.now()-from
		a.log.say("", "noreturn", "verdict: "+found.Outcome+": "+found.Why)
		a.mu.Lock()
		a.verdict = &found
		a.mu.Unlock()
		close(done)
	}()
}

// ask runs a command of the scenario's until it says yes (exit 0) or no (exit 1). Any other exit is "ask me again".
func (a *agent) ask(command []string, patienceMS int) verdict {
	deadline := time.Now().Add(time.Duration(patienceMS) * time.Millisecond)
	for {
		out, errs, code, err := run(command, a.sys.environment("", nil), 30*time.Second)
		said := verdict{Why: strings.TrimSpace(errs)}
		if json.Valid(out) && len(bytes.TrimSpace(out)) > 0 {
			said.Facts = bytes.TrimSpace(out)
		}
		switch {
		case err != nil:
			said.Outcome, said.Why = "unclear", err.Error()
		case code == 0:
			said.Outcome = "held"
			return said
		case code == 1:
			said.Outcome = "broken"
			return said
		default:
			said.Outcome = "unclear"
		}
		if time.Now().After(deadline) {
			return said
		}
		time.Sleep(200 * time.Millisecond)
	}
}

func (a *agent) waitVerdict(waitMS int64) (any, error) {
	a.mu.Lock()
	judged := a.judged
	a.mu.Unlock()
	if judged == nil {
		return map[string]string{"outcome": "none"}, nil
	}
	select {
	case <-judged:
	case <-time.After(time.Duration(waitMS) * time.Millisecond):
		return map[string]string{"outcome": "waiting"}, nil
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	return *a.verdict, nil
}

// probe asks every node, at once, what it believes.
func (a *agent) probe() any {
	found := map[string]any{}
	if len(a.sys.spec.Probe) == 0 {
		return found
	}
	var mu sync.Mutex
	var wait sync.WaitGroup
	for _, node := range a.sys.spec.Nodes {
		wait.Add(1)
		go func() {
			defer wait.Done()
			var said any = "no answer"
			_ = a.sys.fabric.inside(node.Name, func() error {
				out, _, code, err := run(a.sys.spec.Probe, a.sys.environment(node.Name, nil), time.Duration(a.sys.spec.ProbeMS)*time.Millisecond)
				if err == nil && code == 0 && json.Valid(out) {
					said = json.RawMessage(bytes.TrimSpace(out))
				}
				return nil
			})
			mu.Lock()
			found[node.Name] = said
			mu.Unlock()
		}()
	}
	wait.Wait()
	return found
}

func run(command, env []string, limit time.Duration) (out []byte, errs string, code int, err error) {
	if len(command) == 0 {
		return nil, "", 0, errors.New("the system says no command for this")
	}
	ctx, cancel := context.WithTimeout(context.Background(), limit)
	defer cancel()
	cmd := exec.CommandContext(ctx, command[0], command[1:]...)
	cmd.Env = env
	var wrote, complained bytes.Buffer
	cmd.Stdout, cmd.Stderr = &wrote, &complained
	err = cmd.Run()
	var exited *exec.ExitError
	if errors.As(err, &exited) {
		return wrote.Bytes(), complained.String(), exited.ExitCode(), nil
	}
	return wrote.Bytes(), complained.String(), 0, err
}
