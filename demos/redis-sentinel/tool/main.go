// The test's own part of the Redis demo, in one program:
//
//	write   a client beside each Redis: adds one new member after another to a set and notes each one Redis said yes to
//	probe   what this node believes: its role, whom it follows, whom its Sentinel calls the master
//	check   after healing: is every member Redis said yes to still in the set?
package main

import (
	"bufio"
	"cmp"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

var (
	data = cmp.Or(os.Getenv("NR_DATA"), "/data")
	acks = data + "/acks"
	stop = data + "/stop"
	// How long one question may take: a host that is slow by itself needs more, or it looks like a fault.
	limit = milliseconds(cmp.Or(os.Getenv("ANSWER_MS"), "1000"))
)

func milliseconds(text string) time.Duration {
	n, err := strconv.Atoi(text)
	if err != nil {
		panic(err)
	}
	return time.Duration(n) * time.Millisecond
}

type redis struct {
	conn net.Conn
	read *bufio.Reader
}

func dial(address string) (*redis, error) {
	conn, err := net.DialTimeout("tcp", address, limit)
	if err != nil {
		return nil, err
	}
	return &redis{conn: conn, read: bufio.NewReader(conn)}, nil
}

func (r *redis) ask(words ...string) (any, error) {
	_ = r.conn.SetDeadline(time.Now().Add(limit))
	var b strings.Builder
	fmt.Fprintf(&b, "*%d\r\n", len(words))
	for _, w := range words {
		fmt.Fprintf(&b, "$%d\r\n%s\r\n", len(w), w)
	}
	if _, err := r.conn.Write([]byte(b.String())); err != nil {
		return nil, err
	}
	return r.answer()
}

type refused string

func (e refused) Error() string { return string(e) }

func (r *redis) answer() (any, error) {
	line, err := r.read.ReadString('\n')
	if err != nil {
		return nil, err
	}
	line = strings.TrimRight(line, "\r\n")
	if line == "" {
		return nil, fmt.Errorf("an empty answer")
	}
	switch rest := line[1:]; line[0] {
	case '+':
		return rest, nil
	case '-':
		return nil, refused(rest)
	case ':':
		return strconv.ParseInt(rest, 10, 64)
	case '$':
		n, err := strconv.Atoi(rest)
		if err != nil || n < 0 {
			return nil, err
		}
		body := make([]byte, n+2)
		for got := 0; got < len(body); {
			more, err := r.read.Read(body[got:])
			if err != nil {
				return nil, err
			}
			got += more
		}
		return string(body[:n]), nil
	case '*':
		n, err := strconv.Atoi(rest)
		if err != nil || n < 0 {
			return nil, err
		}
		all := make([]any, n)
		for i := range all {
			if all[i], err = r.answer(); err != nil {
				return nil, err
			}
		}
		return all, nil
	}
	return nil, fmt.Errorf("not an answer: %q", line)
}

func write(every time.Duration) error {
	node, copies := os.Getenv("NR_NODE"), os.Getenv("WAIT_FOR") // One digit.
	if err := os.MkdirAll(acks, 0o755); err != nil {
		return err
	}
	noted, err := os.OpenFile(filepath.Join(acks, node), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	var r *redis
	for n := 0; ; n++ {
		time.Sleep(every)
		if _, err := os.Stat(stop); err == nil {
			return nil
		}
		if r == nil {
			if r, err = dial("127.0.0.1:6379"); err != nil {
				r = nil
				continue
			}
		}
		member := fmt.Sprintf("%s-%d", node, n)
		_, err := r.ask("SADD", "members", member)
		if _, no := err.(refused); no {
			time.Sleep(4 * every)
			continue // A replica, or a master that will not take writes: it promised nothing.
		}
		if err != nil {
			r.conn.Close()
			r = nil
			continue
		}
		if copies != "" {
			// The client asks for more than Redis promises: the write counts once that many replicas have it.
			have, err := r.ask("WAIT", copies, "500")
			if err != nil {
				r.conn.Close()
				r = nil
				continue
			}
			if fmt.Sprint(have) < copies {
				continue
			}
		}
		fmt.Fprintln(noted, member)
	}
}

func info(address, section string) (map[string]string, error) {
	r, err := dial(address)
	if err != nil {
		return nil, err
	}
	defer r.conn.Close()
	said, err := r.ask("INFO", section)
	if err != nil {
		return nil, err
	}
	found := map[string]string{}
	text, _ := said.(string)
	for _, line := range strings.Split(text, "\r\n") {
		if key, value, ok := strings.Cut(line, ":"); ok {
			found[key] = value
		}
	}
	return found, nil
}

func namedMaster(address string) (string, error) {
	r, err := dial(address)
	if err != nil {
		return "", err
	}
	defer r.conn.Close()
	said, err := r.ask("SENTINEL", "GET-MASTER-ADDR-BY-NAME", "main")
	if err != nil {
		return "", err
	}
	parts, _ := said.([]any)
	if len(parts) != 2 {
		return "", fmt.Errorf("the Sentinel names no master")
	}
	return parts[0].(string), nil
}

func probe() error {
	state, facts := map[string]string{}, map[string]string{}
	if found, err := info("127.0.0.1:6379", "replication"); err != nil {
		state["redis"] = "silent"
	} else {
		state["redis"] = found["role"]
		if found["role"] == "slave" {
			state["follows"] = found["master_host"]
			state["link"] = found["master_link_status"]
		} else {
			state["replicas"] = found["connected_slaves"]
		}
		facts["offset"] = found["master_repl_offset"]
		facts["replid"] = found["master_replid"]
	}
	if named, err := namedMaster("127.0.0.1:26379"); err != nil {
		state["sentinel"] = "silent"
	} else {
		state["sentinel"] = named
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{"state": state, "facts": facts})
}

func notYet(why string) {
	fmt.Fprintln(os.Stderr, why)
	os.Exit(2)
}

// ready says when the system is whole: both replicas follow n1, each Sentinel has found the others and the replicas,
// and the client beside the master has had writes acknowledged.
func ready() error {
	first := ""
	for _, peer := range strings.Split(os.Getenv("NR_PEERS"), ",") {
		node, address, _ := strings.Cut(peer, "=")
		first = cmp.Or(first, address)
		found, err := info(address+":6379", "replication")
		if err != nil {
			notYet(node + "'s Redis is silent")
		}
		if address != first && (found["master_host"] != first || found["master_link_status"] != "up") {
			notYet(node + " does not follow the master yet")
		}
		watch, err := info(address+":26379", "sentinel")
		if err != nil {
			notYet(node + "'s Sentinel is silent")
		}
		if watch["sentinel_tilt"] != "0" {
			notYet(node + "'s Sentinel stood still for too long, and does nothing for a while")
		}
		r, err := dial(address + ":26379")
		if err != nil {
			notYet(node + "'s Sentinel is silent")
		}
		said, err := r.ask("SENTINEL", "MASTER", "main")
		if err != nil {
			notYet(err.Error())
		}
		words, _ := said.([]any)
		knows := map[any]any{}
		for i := 0; i+1 < len(words); i += 2 {
			knows[words[i]] = words[i+1]
		}
		if knows["num-slaves"] != "2" || knows["num-other-sentinels"] != "2" || knows["flags"] != "master" {
			notYet(fmt.Sprintf("%s's Sentinel sees a master that is %v, %v replicas and %v other Sentinels", node,
				knows["flags"], knows["num-slaves"], knows["num-other-sentinels"]))
		}
	}
	if noted, _ := os.ReadFile(filepath.Join(acks, "n1")); strings.Count(string(noted), "\n") < 10 {
		notYet("hardly a write was acknowledged yet")
	}
	return nil
}

func check() error {
	if err := os.WriteFile(stop, nil, 0o644); err != nil {
		return err
	}
	time.Sleep(300 * time.Millisecond)
	peers := strings.Split(os.Getenv("NR_PEERS"), ",")
	master := ""
	for _, peer := range peers {
		node, address, _ := strings.Cut(peer, "=")
		named, err := namedMaster(address + ":26379")
		if err != nil {
			notYet(node + "'s Sentinel is silent")
		}
		if master != "" && named != master {
			notYet("the Sentinels name two masters")
		}
		master = named
	}
	for _, peer := range peers {
		node, address, _ := strings.Cut(peer, "=")
		found, err := info(address+":6379", "replication")
		if err != nil {
			notYet(node + "'s Redis is silent")
		}
		if address == master && found["role"] != "master" {
			notYet(node + " is named the master and is not one yet")
		}
		if address != master && (found["master_host"] != master || found["master_link_status"] != "up") {
			notYet(node + " does not follow the master yet")
		}
	}
	r, err := dial(master + ":6379")
	if err != nil {
		notYet("the master is silent")
	}
	said, err := r.ask("SMEMBERS", "members")
	if err != nil {
		notYet(err.Error())
	}
	kept := map[string]bool{}
	for _, member := range said.([]any) {
		kept[member.(string)] = true
	}
	files, err := filepath.Glob(acks + "/*")
	if err != nil {
		return err
	}
	sort.Strings(files)
	promised, lost := 0, []string{}
	for _, file := range files {
		text, err := os.ReadFile(file)
		if err != nil {
			return err
		}
		for _, member := range strings.Fields(string(text)) {
			promised++
			if !kept[member] {
				lost = append(lost, member)
			}
		}
	}
	few := lost
	if len(few) > 5 {
		few = few[:5]
	}
	_ = json.NewEncoder(os.Stdout).Encode(map[string]any{"master": master, "promised": promised, "lost": len(lost), "first_lost": few})
	if promised == 0 {
		notYet("no write was ever acknowledged, so there is nothing to judge")
	}
	if len(lost) > 0 {
		fmt.Fprintf(os.Stderr, "%d of %d acknowledged writes are gone\n", len(lost), promised)
		os.Exit(1)
	}
	fmt.Fprintf(os.Stderr, "all %d acknowledged writes are there\n", promised)
	return nil
}

func main() {
	var err error
	switch os.Args[1] {
	case "write":
		err = write(milliseconds(cmp.Or(os.Getenv("WRITE_EVERY_MS"), "100")))
	case "probe":
		err = probe()
	case "ready":
		err = ready()
	case "check":
		err = check()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(3)
	}
}
