package main

import (
	"reflect"
	"strconv"
	"testing"
	"time"
)

func TestASplitIsReadAsItsSides(t *testing.T) {
	got, err := parseGroups("n1 | n3,n2")
	if want := [][]string{{"n1"}, {"n2", "n3"}}; err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("%v, %v; want %v", got, err, want)
	}
}

func TestASplitWithoutTwoSidesIsRefused(t *testing.T) {
	for _, text := range []string{"", "n1", "n1|", "|n1", "n1|,"} {
		if got, err := parseGroups(text); err == nil {
			t.Errorf("%q was read as %v", text, got)
		}
	}
}

func TestAFullJournalForgetsItsOldestLines(t *testing.T) {
	j := &journal{born: time.Now()}
	for n := range journalKept + 1 {
		j.say("n1", "redis", strconv.Itoa(n))
	}
	if last := j.lines[len(j.lines)-1].Text; len(j.lines) > journalKept || last != strconv.Itoa(journalKept) {
		t.Fatalf("%d lines, the last one %s", len(j.lines), last)
	}
}
