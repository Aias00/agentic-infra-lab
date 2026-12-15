// Copyright 2026 The Kagent Authors
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	a2a "github.com/a2aproject/a2a-go/v2/a2a"
	"github.com/a2aproject/a2a-go/v2/a2asrv"
)

func TestChildEnvironment(t *testing.T) {
	t.Setenv("KAGENT_TOKEN", "must-not-reach-child")
	got := childEnvironment([]string{"PATH=/bin", "AIL_PI_MODEL=model", "KAGENT_TOKEN=private", "OPENAI_API_KEY=private", "HOME=/home/user", "HTTP_PROXY=http://private"})
	want := "PATH=/bin,AIL_PI_MODEL=model"
	if strings.Join(got, ",") != want {
		t.Fatalf("unexpected child environment names")
	}
	if childEnvironment(nil) == nil {
		t.Fatal("empty child environment must not inherit the parent")
	}
}

func helper(scenario string) ([]string, []string) {
	return []string{os.Args[0], "-test.run=^TestPiProcessHelper$"}, []string{"AIL_PI_TEST_SCENARIO=" + scenario}
}

func TestPiProcessHelper(t *testing.T) {
	scenario := os.Getenv("AIL_PI_TEST_SCENARIO")
	if scenario == "" {
		return
	}
	switch scenario {
	case "ok":
		var in struct{ Prompt string }
		if json.NewDecoder(os.Stdin).Decode(&in) != nil {
			os.Exit(2)
		}
		if os.Getenv("KAGENT_TOKEN") != "" || os.Getenv("OPENAI_API_KEY") != "" {
			os.Exit(3)
		}
		_ = json.NewEncoder(os.Stdout).Encode(map[string]string{"text": in.Prompt})
	case "invalid":
		fmt.Println("private child diagnostic")
	case "empty":
		fmt.Println(`{"text":" "}`)
	case "multiple":
		fmt.Println("{\"text\":\"one\"}\n{\"text\":\"two\"}")
	case "large":
		fmt.Print(strings.Repeat("x", maxTurnBytes+1))
	case "failure":
		fmt.Fprint(os.Stderr, "secret-private-credentials")
		os.Exit(1)
	case "wait":
		time.Sleep(10 * time.Second)
	}
	os.Exit(0)
}

func TestRunTurn(t *testing.T) {
	t.Setenv("KAGENT_TOKEN", "private")
	t.Setenv("OPENAI_API_KEY", "private")
	for _, scenario := range []string{"ok", "invalid", "empty", "multiple", "large", "failure"} {
		t.Run(scenario, func(t *testing.T) {
			command, env := helper(scenario)
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			text, err := runTurn(ctx, "hello\nworld", command, env)
			if scenario == "ok" {
				if err != nil || text != "hello\nworld" {
					t.Fatalf("turn did not preserve prompt, err=%v", err)
				}
			} else if !errors.Is(err, errTurn) || text != "" {
				t.Fatalf("expected safe turn failure, got %v", err)
			}
		})
	}
}

func TestRunTurnDeadlineAndCancellation(t *testing.T) {
	command, env := helper("wait")
	ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer cancel()
	start := time.Now()
	if _, err := runTurn(ctx, "wait", command, env); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("expected deadline, got %v", err)
	}
	if time.Since(start) > 2*time.Second {
		t.Fatal("child was not reaped promptly")
	}
	ctx2, stop := context.WithCancel(context.Background())
	stop()
	if _, err := runTurn(ctx2, "wait", command, env); !errors.Is(err, context.Canceled) {
		t.Fatalf("expected cancellation, got %v", err)
	}
}

func request() *a2asrv.ExecutorContext {
	return &a2asrv.ExecutorContext{TaskID: "test-task", ContextID: "test-context",
		Message: a2a.NewMessage(a2a.MessageRoleUser, a2a.NewTextPart("hello"))}
}

func TestExecutorCompletesAndRejectsEmptyPrompt(t *testing.T) {
	e := newExecutor(nil)
	e.command, e.env = helper("ok")
	var states []a2a.TaskState
	for ev, err := range e.Execute(context.Background(), request()) {
		if err != nil {
			t.Fatal(err)
		}
		if update, ok := ev.(*a2a.TaskStatusUpdateEvent); ok {
			states = append(states, update.Status.State)
			if update.Status.State == a2a.TaskStateCompleted && update.Status.Message.Parts[0].Text() != "hello" {
				t.Fatal("missing answer")
			}
		}
	}
	if len(states) != 2 || states[0] != a2a.TaskStateWorking || states[1] != a2a.TaskStateCompleted || len(e.active) != 0 {
		t.Fatalf("unexpected task lifecycle %v", states)
	}
	r := request()
	r.Message = a2a.NewMessage(a2a.MessageRoleUser, a2a.NewTextPart(" "))
	for _, err := range e.Execute(context.Background(), r) {
		if !errors.Is(err, a2a.ErrInvalidParams) {
			t.Fatal("empty prompt was not rejected")
		}
	}
}

func TestExecutorCancelWaitsForReaping(t *testing.T) {
	e := newExecutor(nil)
	e.command, e.env = helper("wait")
	working := make(chan struct{})
	done := make(chan struct{})
	go func() {
		defer close(done)
		for ev, err := range e.Execute(context.Background(), request()) {
			if err != nil {
				t.Errorf("execute error %v", err)
				return
			}
			if update, ok := ev.(*a2a.TaskStatusUpdateEvent); ok && update.Status.State == a2a.TaskStateWorking {
				close(working)
			}
		}
	}()
	<-working
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	count := 0
	for event, err := range e.Cancel(ctx, request()) {
		if err != nil {
			t.Fatal(err)
		}
		if event.(*a2a.TaskStatusUpdateEvent).Status.State != a2a.TaskStateCanceled {
			t.Fatal("expected canceled task")
		}
		count++
	}
	<-done
	if count != 1 || len(e.active) != 0 {
		t.Fatal("cancellation did not release the turn")
	}
}

func TestStandaloneAddress(t *testing.T) {
	for _, address := range []string{"0.0.0.0:8080", "localhost:8080", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:no"} {
		if _, _, err := standaloneAddress(address); err == nil {
			t.Fatal("accepted non-loopback or invalid address")
		}
	}
	if host, port, err := standaloneAddress("127.0.0.1:19319"); err != nil || host != "127.0.0.1" || port != "19319" {
		t.Fatal("rejected loopback address")
	}
}
