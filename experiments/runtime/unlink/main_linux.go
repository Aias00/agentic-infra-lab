// Run as UID 10001 and PID 1 in an isolated OCI test bundle. The image has
// /work/base and /work/seed ("lower"), and /ram is a private tmpfs.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"runtime"
	"strconv"
	"syscall"
	"time"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}

func absent(path string) {
	if _, err := os.Lstat(path); !os.IsNotExist(err) {
		panic("unexpected path after deletion: " + path)
	}
}

// Overwriting, recreating or renaming over a lower file must not expose it
// when we remove its replacement. An already-open handle must remain usable.
func verify() {
	const p = "/work/seed"
	b, err := os.ReadFile(p)
	must(err)
	if string(b) != "lower" {
		panic("bad fixture")
	}
	must(os.WriteFile(p, []byte("copied"), 0600))
	must(os.Remove(p))
	absent(p)
	must(os.WriteFile(p, []byte("new"), 0600))
	f, err := os.Open(p)
	must(err)
	must(os.Remove(p))
	absent(p)
	var buf [3]byte
	n, err := f.Read(buf[:])
	must(err)
	if n != len(buf) || string(buf[:]) != "new" {
		panic("stale handle")
	}
	must(f.Close())
	must(os.WriteFile("/work/source", []byte("renamed"), 0600))
	must(os.Rename("/work/source", p))
	must(os.Remove(p))
	absent(p)
}

func batch(fd int, names []string) int64 {
	for _, name := range names {
		file, err := syscall.Openat(fd, name, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL, 0600)
		must(err)
		must(syscall.Close(file))
	}
	start := time.Now()
	for _, name := range names {
		must(syscall.Unlinkat(fd, name))
	}
	return time.Since(start).Nanoseconds()
}

func main() {
	if os.Getpid() != 1 || os.Getuid() != 10001 || len(os.Args) != 3 {
		panic("requires disposable test container")
	}
	runtime.GOMAXPROCS(1)
	verify()
	must(os.Mkdir("/work/live", 0700))
	paths := map[byte]string{'b': "/work/base", 'l': "/work/live", 't': "/ram"}
	rounds, err := strconv.Atoi(os.Args[2])
	must(err)
	if rounds < 1 || rounds > 4096 {
		panic("rounds out of range")
	}
	names := make([]string, 256)
	for i := range names {
		names[i] = "item-" + strconv.Itoa(i)
	}
	results := make(map[string][]int64)
	for _, k := range []byte(os.Args[1]) {
		path := paths[k]
		fd, err := syscall.Open(path, syscall.O_DIRECTORY|syscall.O_RDONLY, 0)
		must(err)
		for i := 0; i < 3; i++ {
			batch(fd, names)
		}
		for i := 0; i < rounds; i++ {
			results[path] = append(results[path], batch(fd, names))
		}
		must(syscall.Close(fd))
		files, err := os.ReadDir(path)
		must(err)
		if len(files) != 0 {
			panic(fmt.Sprintf("residue under %s", path))
		}
	}
	must(os.Remove("/work/live"))
	must(json.NewEncoder(os.Stdout).Encode(map[string]any{"unlink_ns": results, "verified": true}))
}
