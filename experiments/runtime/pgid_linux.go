// Linux only. Run as non-root PID 1 in a disposable, private OCI PID namespace.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func check(ok bool, args ...any) {
	if !ok {
		panic(fmt.Sprint(args...))
	}
}
func must(err error) {
	if err != nil {
		panic(err)
	}
}
func stat(pid int) (string, int, int) {
	b, e := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
	must(e)
	f := strings.Fields(string(b[strings.LastIndexByte(string(b), ')')+1:]))
	p, e := strconv.Atoi(f[1])
	must(e)
	g, e := strconv.Atoi(f[2])
	must(e)
	return f[0], p, g
}
func trial(mode string, sig syscall.Signal) {
	// A blocking read keeps the group leader alive without creating a second child.
	script := "sleep 8 & echo $!; "
	if mode == "live" {
		script += "read hold"
	} else {
		script += "exit 0"
	}
	c := exec.Command("/bin/sh", "-c", script)
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	hold, e := c.StdinPipe()
	must(e)
	defer hold.Close()
	rd, wr, e := os.Pipe()
	must(e)
	defer rd.Close()
	c.Stdout = wr
	must(c.Start())
	wr.Close()
	leader := c.Process.Pid
	var child int
	_, e = fmt.Fscanln(rd, &child)
	must(e)
	check(leader > 1 && child > 1 && leader != child && leader != syscall.Getpgrp(), "invalid group")
	if mode == "reaped" {
		must(c.Wait())
	}
	deadline := time.Now().Add(time.Second)
	for {
		st, parent, group := stat(child)
		check(group == leader && st != "Z", "child group/state ", group, st)
		ready := mode == "live" && parent == leader || mode != "live" && parent == 1
		if mode != "reaped" {
			ls, lp, lg := stat(leader)
			check(lp == 1 && lg == leader, "leader group")
			ready = ready && (ls == "Z") == (mode == "zombie")
		}
		if ready {
			break
		}
		check(time.Now().Before(deadline), "not ready ", mode, parent)
		time.Sleep(time.Millisecond)
	}
	must(syscall.Kill(-leader, sig))
	if mode == "live" {
		err := c.Wait()
		check(err != nil && c.ProcessState.Sys().(syscall.WaitStatus).Signal() == sig, "leader exit ", err)
	} else if mode == "zombie" {
		must(c.Wait())
	}
	deadline = time.Now().Add(time.Second)
	for {
		var ws syscall.WaitStatus
		got, err := syscall.Wait4(child, &ws, syscall.WNOHANG, nil)
		if err == syscall.EINTR {
			continue
		}
		must(err)
		if got == child {
			check(ws.Signaled() && ws.Signal() == sig, "wrong child exit ", ws)
			return
		}
		check(time.Now().Before(deadline), "still live ", mode, sig)
		time.Sleep(time.Millisecond)
	}
}
func main() {
	check(os.Getpid() == 1 && os.Getuid() == 10001, "requires private OCI test environment")
	for _, mode := range []string{"live", "zombie", "reaped"} {
		for _, sig := range []syscall.Signal{syscall.SIGTERM, syscall.SIGKILL} {
			for i := 0; i < 25; i++ {
				trial(mode, sig)
			}
			fmt.Printf("--- PASS: leader=%s signal=%d trials=25\n", mode, sig)
		}
	}
	fmt.Println("PASS")
}
