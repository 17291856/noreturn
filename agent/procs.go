package main

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync"
	"syscall"
	"time"
)

type procSpec struct {
	Name   string   `json:"name"`
	Cmd    []string `json:"cmd"`
	Env    []string `json:"env"`
	Dir    string   `json:"dir"`
	Client bool     `json:"client"` // Part of the test, not of the system: no fault touches it.
}

type nodeSpec struct {
	Name  string     `json:"name"`
	Procs []procSpec `json:"procs"`
}

type systemSpec struct {
	Nodes      []nodeSpec `json:"nodes"`
	Env        []string   `json:"env"`         // Given to every process, and to the probe and the checks.
	Ready      []string   `json:"ready"`       // Run outside every node until it says yes: the system is whole.
	ReadyMS    int        `json:"ready_ms"`    // How long that may take.
	Probe      []string   `json:"probe"`       // Run in every node: one line of JSON about what the node believes.
	ProbeMS    int        `json:"probe_ms"`    // How long a node has to answer it.
	Check      []string   `json:"check"`       // Run outside every node, after healing: does the promise still hold?
	SettleMS   int        `json:"settle_ms"`   // How long a healed system is given before it is judged.
	PatienceMS int        `json:"patience_ms"` // How long the check may go on answering "not yet".
}

type line struct {
	T    int64  `json:"t"`
	Node string `json:"node"`
	Proc string `json:"proc"`
	Text string `json:"text"`
}

// journal is what happened, by the machine's own monotonic clock. It is in the machine's memory, so a point carries
// it and every fork's journal begins with what its past wrote.
type journal struct {
	mu    sync.Mutex
	born  time.Time
	lines []line
}

const journalKept = 20000

func (j *journal) now() int64 { return time.Since(j.born).Milliseconds() }

func (j *journal) say(node, proc, text string) {
	j.mu.Lock()
	defer j.mu.Unlock()
	if len(j.lines) >= journalKept {
		cut := journalKept / 4
		j.lines = append([]line(nil), j.lines[cut:]...)
	}
	j.lines = append(j.lines, line{T: j.now(), Node: node, Proc: proc, Text: text})
}

func (j *journal) between(after, until int64) []line {
	j.mu.Lock()
	defer j.mu.Unlock()
	kept := []line{}
	for _, l := range j.lines {
		if l.T > after && (until <= 0 || l.T <= until) {
			kept = append(kept, l)
		}
	}
	return kept
}

type proc struct {
	node   string
	spec   procSpec
	cmd    *exec.Cmd
	alive  bool
	paused bool
	died   chan struct{}
}

type system struct {
	mu     sync.Mutex
	spec   systemSpec
	fabric *fabric
	log    *journal
	procs  []*proc
	index  map[string]int
	split  string
	slow   map[string]int
}

func newSystem(spec systemSpec, log *journal) (*system, error) {
	s := &system{spec: spec, log: log, index: map[string]int{}, slow: map[string]int{}}
	names := []string{}
	for i, node := range spec.Nodes {
		names = append(names, node.Name)
		s.index[node.Name] = i
		for _, p := range node.Procs {
			s.procs = append(s.procs, &proc{node: node.Name, spec: p})
		}
	}
	fabric, err := newFabric(names)
	if err != nil {
		return nil, err
	}
	s.fabric = fabric
	return s, nil
}

func (s *system) environment(node string, more []string) []string {
	env := append(os.Environ(), "NR_NODE="+node)
	if i, ok := s.index[node]; ok {
		env = append(env, fmt.Sprintf("NR_ID=%d", i+1), "NR_ADDRESS="+address(i))
	}
	peers := []string{}
	for i, n := range s.spec.Nodes {
		peers = append(peers, n.Name+"="+address(i))
	}
	env = append(env, "NR_PEERS="+strings.Join(peers, ","))
	env = append(env, s.spec.Env...)
	return append(env, more...)
}

func (s *system) begin(p *proc) error {
	if p.alive {
		return nil
	}
	cmd := exec.Command(p.spec.Cmd[0], p.spec.Cmd[1:]...)
	cmd.Env = s.environment(p.node, p.spec.Env)
	cmd.Dir = p.spec.Dir
	if cmd.Dir != "" {
		if err := os.MkdirAll(cmd.Dir, 0o755); err != nil {
			return err
		}
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	read, write, err := os.Pipe()
	if err != nil {
		return err
	}
	cmd.Stdout, cmd.Stderr = write, write
	err = s.fabric.inside(p.node, cmd.Start)
	write.Close()
	if err != nil {
		read.Close()
		return fmt.Errorf("%s/%s: %w", p.node, p.spec.Name, err)
	}
	p.cmd, p.alive, p.paused, p.died = cmd, true, false, make(chan struct{})
	died := p.died
	go s.follow(p.node, p.spec.Name, read)
	go func() {
		err := cmd.Wait()
		s.mu.Lock()
		if p.cmd == cmd {
			p.alive = false
		}
		s.mu.Unlock()
		how := "exit 0"
		if err != nil {
			how = err.Error()
		}
		s.log.say(p.node, p.spec.Name, "[noreturn] ended: "+how)
		close(died)
	}()
	return nil
}

func (s *system) follow(node, name string, from io.ReadCloser) {
	defer from.Close()
	scanner := bufio.NewScanner(from)
	scanner.Buffer(make([]byte, 64<<10), 1<<20)
	for scanner.Scan() {
		if text := strings.TrimSpace(scanner.Text()); text != "" {
			s.log.say(node, name, text)
		}
	}
}

func (s *system) beginAll() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, p := range s.procs {
		if err := s.begin(p); err != nil {
			return err
		}
	}
	return nil
}

// chosen is what a target names: "n1" is every process of the system in n1, "n1/redis" is that one.
func (s *system) chosen(target string) ([]*proc, error) {
	node, name, one := strings.Cut(target, "/")
	var found []*proc
	for _, p := range s.procs {
		if p.node == node && ((one && p.spec.Name == name) || (!one && !p.spec.Client)) {
			found = append(found, p)
		}
	}
	if len(found) == 0 {
		return nil, fmt.Errorf("nothing is called %q", target)
	}
	return found, nil
}

func (s *system) signal(p *proc, sig syscall.Signal) {
	if p.alive && p.cmd != nil && p.cmd.Process != nil {
		_ = syscall.Kill(-p.cmd.Process.Pid, sig)
	}
}

func (s *system) act(text string) error {
	verb, rest, _ := strings.Cut(strings.TrimSpace(text), " ")
	rest = strings.TrimSpace(rest)
	s.log.say("", "noreturn", "act: "+text)
	var dying []chan struct{}
	s.mu.Lock()
	err := func() error {
		switch verb {
		case "nop", "":
			return nil
		case "kill":
			found, err := s.chosen(rest)
			if err != nil {
				return err
			}
			for _, p := range found {
				if p.alive {
					dying = append(dying, p.died)
				}
				s.signal(p, syscall.SIGKILL)
			}
			return nil
		case "start":
			found, err := s.chosen(rest)
			if err != nil {
				return err
			}
			for _, p := range found {
				if err := s.begin(p); err != nil {
					return err
				}
			}
			return nil
		case "pause", "resume":
			found, err := s.chosen(rest)
			if err != nil {
				return err
			}
			for _, p := range found {
				if verb == "pause" {
					s.signal(p, syscall.SIGSTOP)
				} else {
					s.signal(p, syscall.SIGCONT)
				}
				p.paused = verb == "pause"
			}
			return nil
		case "split":
			groups, err := parseGroups(rest)
			if err != nil {
				return err
			}
			s.split = rest
			return s.fabric.split(groups)
		case "join":
			s.split = ""
			return s.fabric.join()
		case "slow":
			var node string
			var ms int
			if _, err := fmt.Sscanf(rest, "%s %d", &node, &ms); err != nil {
				return fmt.Errorf("slow takes a node and milliseconds: %q", rest)
			}
			s.slow[node] = ms
			return s.fabric.slow(node, ms)
		case "heal":
			return s.heal()
		}
		return fmt.Errorf("no action is called %q", verb)
	}()
	s.mu.Unlock()
	for _, died := range dying {
		select {
		case <-died:
		case <-time.After(5 * time.Second):
			return fmt.Errorf("a killed process of %s has not gone", rest)
		}
	}
	if err != nil {
		s.log.say("", "noreturn", "act failed: "+err.Error())
	}
	return err
}

// heal takes every fault back: what is paused runs, what is dead starts, the network is whole and fast.
func (s *system) heal() error {
	s.split = ""
	if err := s.fabric.join(); err != nil {
		return err
	}
	for node, ms := range s.slow {
		if ms != 0 {
			if err := s.fabric.slow(node, 0); err != nil {
				return err
			}
		}
		delete(s.slow, node)
	}
	for _, p := range s.procs {
		if p.paused {
			s.signal(p, syscall.SIGCONT)
			p.paused = false
		}
		if err := s.begin(p); err != nil {
			return err
		}
	}
	return nil
}

// faults is what is broken right now, in the order the system is written in.
func (s *system) faults() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	broken := []string{}
	for _, p := range s.procs {
		if p.spec.Client {
			continue
		}
		if !p.alive {
			broken = append(broken, "dead "+p.node+"/"+p.spec.Name)
		} else if p.paused {
			broken = append(broken, "paused "+p.node+"/"+p.spec.Name)
		}
	}
	if s.split != "" {
		broken = append(broken, "split "+s.split)
	}
	for _, node := range s.spec.Nodes {
		if s.slow[node.Name] != 0 {
			broken = append(broken, "slow "+node.Name)
		}
	}
	return broken
}
