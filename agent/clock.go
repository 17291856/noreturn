package main

import (
	"bufio"
	"errors"
	"fmt"
	"os/exec"
	"runtime"
	"runtime/debug"
	"time"

	"golang.org/x/sys/unix"
)

// A fork comes up with the true time of day, which is right for a machine and wrong for an experiment: to the system
// inside, the wall clock leaps by the age of the point. Every timer that is kept by that clock runs out at once. A Redis
// drops its replicas, a Sentinel declares everyone dead and then does nothing for thirty seconds, and all of it would look
// like something the faults had done.
//
// So the time of day in here is the first machine's, and goes on from there. The kernel tells a timer that waits by the
// wall clock when that clock is set; the thread that waits for it goes before every other, and sets the clock back.
//
// It does so in a process of its own. A Go thread that comes back from a wait needs one of the runtime's few places to
// run on, and in the agent an ordinary thread can hold them all while the system under test keeps that one from running:
// the clock was then set back seconds late. Here nobody else wants a place.
func keepClock() error {
	runtime.GOMAXPROCS(4)
	debug.SetGCPercent(-1)
	if err := goFirst(50); err != nil {
		fmt.Println("the clock's keeper is a thread like any other: " + err.Error())
	}
	return stillClock()
}

// goFirst binds the caller to its thread and puts that before every ordinary one. What it starts is ordinary again.
func goFirst(priority uint32) error {
	runtime.LockOSThread()
	first := unix.SchedAttr{
		Size: unix.SizeofSchedAttr, Policy: unix.SCHED_FIFO, Priority: priority, Flags: unix.SCHED_FLAG_RESET_ON_FORK,
	}
	return unix.SchedSetAttr(0, &first, 0)
}

// startClock runs the keeper beside the agent and writes down what it says.
func (a *agent) startClock() error {
	keeper := exec.Command("/proc/self/exe", "clock")
	said, err := keeper.StdoutPipe()
	if err != nil {
		return err
	}
	keeper.Stderr = keeper.Stdout
	if err := keeper.Start(); err != nil {
		return err
	}
	go func() {
		for lines := bufio.NewScanner(said); lines.Scan(); {
			a.log.say("", "noreturn", lines.Text())
		}
		a.log.say("", "noreturn", fmt.Sprintf("the clock is not kept any more: %v", keeper.Wait()))
	}()
	return nil
}

func stillClock() error {
	fd, err := unix.TimerfdCreate(unix.CLOCK_REALTIME, unix.TFD_CLOEXEC)
	if err != nil {
		return err
	}
	defer unix.Close(fd)
	ahead, err := aheadOfBoot()
	if err != nil {
		return err
	}
	never := unix.ItimerSpec{Value: unix.Timespec{Sec: 1 << 34}}
	buffer := make([]byte, 8)
	for {
		if err := unix.TimerfdSettime(fd, unix.TFD_TIMER_ABSTIME|unix.TFD_TIMER_CANCEL_ON_SET, &never, nil); err != nil &&
			!errors.Is(err, unix.ECANCELED) {
			return err
		}
		// It may have been set between two waits.
		now, err := aheadOfBoot()
		if err != nil {
			return err
		}
		if leap := now - ahead; leap.Abs() > time.Millisecond {
			var boot unix.Timespec
			if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &boot); err != nil {
				return err
			}
			back := unix.NsecToTimespec(boot.Nano() + int64(ahead))
			if err := unix.ClockSettime(unix.CLOCK_REALTIME, &back); err != nil {
				return err
			}
			fmt.Printf("the wall clock leapt %d ms and was set back\n", leap.Milliseconds())
			continue
		}
		if _, err := unix.Read(fd, buffer); err != nil && !errors.Is(err, unix.ECANCELED) && !errors.Is(err, unix.EINTR) {
			return err
		}
	}
}

// aheadOfBoot is how far the wall clock is ahead of the clock that only ever goes on.
func aheadOfBoot() (time.Duration, error) {
	var wall, boot unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_REALTIME, &wall); err != nil {
		return 0, err
	}
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &boot); err != nil {
		return 0, err
	}
	return time.Duration(wall.Nano() - boot.Nano()), nil
}
