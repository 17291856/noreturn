package main

import (
	"fmt"
	"os"
	"runtime"
	"sort"
	"strings"

	"github.com/vishvananda/netlink"
	"github.com/vishvananda/netns"
)

// The network of the system under test: one network namespace a node, joined by bridges in the machine. Nodes on the
// same bridge hear each other; a split puts each side on a bridge of its own. It all lives inside one machine, so a
// point of that machine holds every node, every socket and every packet in flight, at one and the same instant.

const addressPrefix = "10.200.0."

type fabric struct {
	home   netns.NsHandle
	spaces map[string]netns.NsHandle
	ends   map[string]netlink.Link
	names  []string
	sides  map[string]int // which bridge each node is on
}

func newFabric(nodes []string) (*fabric, error) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	home, err := netns.Get()
	if err != nil {
		return nil, err
	}
	f := &fabric{home: home, spaces: map[string]netns.NsHandle{}, ends: map[string]netlink.Link{}, names: nodes, sides: map[string]int{}}
	if err := up("lo"); err != nil {
		return nil, fmt.Errorf("lo: %w", err)
	}
	first, err := f.bridge(0)
	if err != nil {
		return nil, err
	}
	// The checker runs outside every node and reaches them through the first bridge.
	if err := netlink.AddrAdd(first, mustAddr(addressPrefix+"254/24")); err != nil {
		return nil, fmt.Errorf("the checker's address: %w", err)
	}
	// A bridge for every side a split can have is made now, so that a split is nothing but ports that move.
	for i := range nodes {
		if _, err := f.bridge(i); err != nil {
			return nil, err
		}
	}
	for i, node := range nodes {
		if err := f.addNode(i, node, first); err != nil {
			return nil, fmt.Errorf("node %s: %w", node, err)
		}
	}
	return f, nil
}

func mustAddr(s string) *netlink.Addr {
	a, err := netlink.ParseAddr(s)
	if err != nil {
		panic(err)
	}
	return a
}

func up(name string) error {
	link, err := netlink.LinkByName(name)
	if err != nil {
		return err
	}
	return netlink.LinkSetUp(link)
}

func (f *fabric) bridge(i int) (netlink.Link, error) {
	name := fmt.Sprintf("nr%d", i)
	if link, err := netlink.LinkByName(name); err == nil {
		return link, nil
	}
	attrs := netlink.NewLinkAttrs()
	attrs.Name = name
	if err := netlink.LinkAdd(&netlink.Bridge{LinkAttrs: attrs}); err != nil {
		return nil, fmt.Errorf("bridge %s: %w", name, err)
	}
	link, err := netlink.LinkByName(name)
	if err != nil {
		return nil, err
	}
	return link, netlink.LinkSetUp(link)
}

func (f *fabric) addNode(i int, node string, bridge netlink.Link) error {
	end, peer := fmt.Sprintf("v%d", i), fmt.Sprintf("p%d", i)
	attrs := netlink.NewLinkAttrs()
	attrs.Name = end
	if err := netlink.LinkAdd(&netlink.Veth{LinkAttrs: attrs, PeerName: peer}); err != nil {
		return err
	}
	link, err := netlink.LinkByName(end)
	if err != nil {
		return err
	}
	inner, err := netlink.LinkByName(peer)
	if err != nil {
		return err
	}
	if err := netlink.LinkSetMaster(link, bridge); err != nil {
		return err
	}
	if err := netlink.LinkSetUp(link); err != nil {
		return err
	}
	space, err := netns.New() // this thread is in the new one now
	if err != nil {
		return err
	}
	if err := netns.Set(f.home); err != nil {
		return err
	}
	if err := netlink.LinkSetNsFd(inner, int(space)); err != nil {
		return err
	}
	f.spaces[node], f.ends[node] = space, link
	return f.inside(node, func() error {
		inner, err := netlink.LinkByName(peer)
		if err != nil {
			return err
		}
		if err := netlink.AddrAdd(inner, mustAddr(address(i)+"/24")); err != nil {
			return err
		}
		if err := netlink.LinkSetUp(inner); err != nil {
			return err
		}
		return up("lo")
	})
}

func address(i int) string { return fmt.Sprintf("%s%d", addressPrefix, i+1) }

// inside runs WORK on a thread that is in the node's network namespace; a process it starts is born there.
func (f *fabric) inside(node string, work func() error) error {
	space, ok := f.spaces[node]
	if !ok {
		return fmt.Errorf("no node %q", node)
	}
	runtime.LockOSThread()
	if err := netns.Set(space); err != nil {
		runtime.UnlockOSThread()
		return err
	}
	result := work()
	if err := netns.Set(f.home); err != nil {
		// The thread stays locked, and so dies with its goroutine: it must not carry other work into the namespace.
		return err
	}
	runtime.UnlockOSThread()
	return result
}

// split puts each group on a bridge of its own. A node in no group joins the first.
func (f *fabric) split(groups [][]string) error {
	side := map[string]int{}
	for i, group := range groups {
		for _, node := range group {
			if _, ok := f.spaces[node]; !ok {
				return fmt.Errorf("no node %q", node)
			}
			if _, twice := side[node]; twice {
				return fmt.Errorf("node %q is on two sides", node)
			}
			side[node] = i
		}
	}
	for _, node := range f.names {
		if side[node] == f.sides[node] {
			continue // A port that was taken off and put back would drop packets nobody asked it to.
		}
		bridge, err := f.bridge(side[node])
		if err != nil {
			return err
		}
		if err := netlink.LinkSetMaster(f.ends[node], bridge); err != nil {
			return err
		}
		f.sides[node] = side[node]
	}
	return nil
}

func (f *fabric) join() error { return f.split([][]string{f.names}) }

// slow holds back what the node is sent by this many milliseconds; 0 takes the delay away.
func (f *fabric) slow(node string, ms int) error {
	end, ok := f.ends[node]
	if !ok {
		return fmt.Errorf("no node %q", node)
	}
	attrs := netlink.QdiscAttrs{LinkIndex: end.Attrs().Index, Handle: netlink.MakeHandle(1, 0), Parent: netlink.HANDLE_ROOT}
	delay := netlink.NewNetem(attrs, netlink.NetemQdiscAttrs{Latency: uint32(ms) * 1000, Limit: 10000})
	if ms == 0 {
		if err := netlink.QdiscDel(delay); err != nil && !strings.Contains(err.Error(), "no such file") &&
			!strings.Contains(err.Error(), "invalid argument") {
			return err
		}
		return nil
	}
	return netlink.QdiscReplace(delay)
}

func parseGroups(text string) ([][]string, error) {
	var groups [][]string
	for _, side := range strings.Split(text, "|") {
		var group []string
		for _, node := range strings.Split(side, ",") {
			if node = strings.TrimSpace(node); node != "" {
				group = append(group, node)
			}
		}
		if len(group) == 0 {
			return nil, fmt.Errorf("a side of %q has no node", text)
		}
		sort.Strings(group)
		groups = append(groups, group)
	}
	if len(groups) < 2 {
		return nil, fmt.Errorf("%q has one side; a split has two or more, such as n1|n2,n3", text)
	}
	return groups, nil
}

// space is where another process of this machine finds a node's network.
func (f *fabric) space(node string) (string, error) {
	space, there := f.spaces[node]
	if !there {
		return "", fmt.Errorf("no node is called %q", node)
	}
	return fmt.Sprintf("/proc/%d/fd/%d", os.Getpid(), int(space)), nil
}
