// Copyright 2026 The Kagent Authors
// SPDX-License-Identifier: Apache-2.0

// This experimental BYO harness runs one Pi process for each A2A turn.
package main

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"iter"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	a2a "github.com/a2aproject/a2a-go/v2/a2a"
	"github.com/a2aproject/a2a-go/v2/a2asrv"
	"github.com/kagent-dev/kagent/go/adk/pkg/a2a/server"
	"github.com/kagent-dev/kagent/go/adk/pkg/app"
	"github.com/kagent-dev/kagent/go/adk/pkg/config"
)

const maxTurnBytes = 1 << 20

var errTurn = errors.New("Pi turn failed")

type activeTurn struct {
	cancel   context.CancelFunc
	done     chan struct{}
	canceled bool // guarded by executor.mu
}

type executor struct {
	command []string
	env     []string
	timeout time.Duration
	mu      sync.Mutex
	active  map[a2a.TaskID]*activeTurn
}

func newExecutor(env []string) *executor {
	return &executor{command: []string{"/opt/pi/node", "/opt/pi/turn.mjs"}, env: env,
		timeout: 90 * time.Second, active: make(map[a2a.TaskID]*activeTurn)}
}

func childEnvironment(parent []string) []string {
	env := []string{}
	for _, value := range parent {
		name, _, ok := strings.Cut(value, "=")
		if ok && (name == "PATH" || strings.HasPrefix(name, "AIL_PI_")) {
			env = append(env, value)
		}
	}
	return env
}

func promptText(message *a2a.Message) (string, error) {
	if message == nil || message.Role != a2a.MessageRoleUser {
		return "", a2a.ErrInvalidParams
	}
	var parts []string
	for _, part := range message.Parts {
		if part == nil {
			return "", a2a.ErrInvalidParams
		}
		if _, ok := part.Content.(a2a.Text); !ok {
			return "", a2a.ErrInvalidParams
		}
		parts = append(parts, part.Text())
	}
	text := strings.Join(parts, "\n")
	if strings.TrimSpace(text) == "" || len(text) > maxTurnBytes {
		return "", a2a.ErrInvalidParams
	}
	return text, nil
}

func taskMessage(request *a2asrv.ExecutorContext, text string) *a2a.Message {
	message := a2a.NewMessage(a2a.MessageRoleAgent, a2a.NewTextPart(text))
	message.ContextID, message.TaskID = request.ContextID, request.TaskID
	return message
}

func (e *executor) Execute(ctx context.Context, request *a2asrv.ExecutorContext) iter.Seq2[a2a.Event, error] {
	return func(yield func(a2a.Event, error) bool) {
		prompt, err := promptText(request.Message)
		if err != nil {
			yield(nil, err)
			return
		}
		turnCtx, cancel := context.WithTimeout(ctx, e.timeout)
		turn := &activeTurn{cancel: cancel, done: make(chan struct{})}
		e.mu.Lock()
		if e.active[request.TaskID] != nil {
			e.mu.Unlock()
			cancel()
			yield(nil, a2a.ErrUnsupportedOperation)
			return
		}
		e.active[request.TaskID] = turn
		e.mu.Unlock()
		var once sync.Once
		var canceled bool
		finish := func() bool {
			once.Do(func() {
				cancel()
				e.mu.Lock()
				canceled = turn.canceled
				delete(e.active, request.TaskID)
				close(turn.done)
				e.mu.Unlock()
			})
			return canceled
		}
		defer finish()
		if !yield(a2a.NewSubmittedTask(request, request.Message), nil) ||
			!yield(a2a.NewStatusUpdateEvent(request, a2a.TaskStateWorking, nil), nil) {
			return
		}
		text, err := runTurn(turnCtx, prompt, e.command, e.env)
		if finish() {
			return // Cancel publishes the terminal event after the child is reaped.
		}
		if err != nil {
			state, reason := a2a.TaskStateFailed, "Pi turn failed"
			if errors.Is(err, context.DeadlineExceeded) {
				reason = "Pi turn timed out"
			} else if errors.Is(err, context.Canceled) {
				state, reason = a2a.TaskStateCanceled, "Pi turn canceled"
			}
			yield(a2a.NewStatusUpdateEvent(request, state, taskMessage(request, reason)), nil)
			return
		}
		yield(a2a.NewStatusUpdateEvent(request, a2a.TaskStateCompleted, taskMessage(request, text)), nil)
	}
}

func (e *executor) Cancel(ctx context.Context, request *a2asrv.ExecutorContext) iter.Seq2[a2a.Event, error] {
	return func(yield func(a2a.Event, error) bool) {
		e.mu.Lock()
		turn := e.active[request.TaskID]
		if turn == nil {
			e.mu.Unlock()
			yield(nil, a2a.ErrTaskNotCancelable)
			return
		}
		turn.canceled = true
		turn.cancel()
		e.mu.Unlock()
		select {
		case <-turn.done:
			yield(a2a.NewStatusUpdateEvent(request, a2a.TaskStateCanceled, nil), nil)
		case <-ctx.Done():
			yield(nil, ctx.Err())
		}
	}
}

type turnOutput struct {
	bytes.Buffer
	cancel context.CancelFunc
	over   bool
}

func (b *turnOutput) Write(p []byte) (int, error) {
	n := len(p)
	if b.Len()+n > maxTurnBytes {
		b.over = true
		b.cancel()
		return n, nil
	}
	return b.Buffer.Write(p)
}

func runTurn(ctx context.Context, prompt string, command, env []string) (string, error) {
	if len(command) == 0 {
		return "", errTurn
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	input, err := json.Marshal(struct {
		Prompt string `json:"prompt"`
	}{prompt})
	if err != nil {
		return "", errTurn
	}
	cmd := exec.CommandContext(ctx, command[0], command[1:]...)
	cmd.Env = append([]string{}, env...)
	cmd.Stdin = bytes.NewReader(append(input, '\n'))
	cmd.Stderr = io.Discard
	output := &turnOutput{cancel: cancel}
	cmd.Stdout = output
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
	cmd.WaitDelay = time.Second
	if err := cmd.Run(); err != nil {
		if ctx.Err() != nil && !output.over {
			return "", ctx.Err()
		}
		return "", errTurn
	}
	data := bytes.TrimSpace(output.Bytes())
	if output.over || bytes.ContainsAny(data, "\r\n") {
		return "", errTurn
	}
	var response struct {
		Text string `json:"text"`
	}
	if err := json.Unmarshal(data, &response); err != nil || strings.TrimSpace(response.Text) == "" {
		return "", errTurn
	}
	return response.Text, nil
}

func standaloneAddress(value string) (string, string, error) {
	host, port, err := net.SplitHostPort(value)
	p, parseErr := strconv.Atoi(port)
	if err != nil || host != "127.0.0.1" || parseErr != nil || p < 1 || p > 65535 {
		return "", "", errors.New("standalone address must be 127.0.0.1 and a valid port")
	}
	return host, port, nil
}

func run() error {
	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	env := childEnvironment(os.Environ())
	if address := os.Getenv("AIL_PI_STANDALONE_ADDR"); address != "" {
		host, port, err := standaloneAddress(address)
		if err != nil {
			return err
		}
		card := a2a.AgentCard{Name: "pi-local", Version: "v1", Capabilities: a2a.AgentCapabilities{Streaming: true}}
		s, err := server.NewA2AServer(card, newExecutor(env), logger, server.ServerConfig{Host: host, Port: port, ShutdownTimeout: 5 * time.Second})
		if err != nil {
			return errors.New("Pi standalone server initialization failed")
		}
		return s.Run()
	}
	if err := config.MaterializeFromBootstrap(context.Background(), "/config"); err != nil {
		return errors.New("Pi bootstrap failed")
	}
	compiled, card, err := config.LoadAgentConfigs("/config")
	if err != nil {
		return errors.New("Pi configuration failed")
	}
	runtime := config.ProcessConfig(compiled)
	env = append(env, "AIL_PI_CONFIG_FILE=/config/config.json")
	application, err := app.New(app.AppConfig{
		ControlPlaneURL: runtime.ControlPlaneUrl, MaxContentLength: runtime.MaxContentLength,
		AgentCard: *card, Host: runtime.Host, Port: fmt.Sprint(cmp.Or(runtime.GetPort(), 80)),
		AppName: cmp.Or(runtime.Name, "pi"), Logger: logger,
	}, newExecutor(env))
	if err != nil {
		return errors.New("Pi A2A server initialization failed")
	}
	return application.Run()
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
