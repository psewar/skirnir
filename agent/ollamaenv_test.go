package main

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

// ADR-0162: the agent reports a fixed list of Ollama settings from the environment its Ollama child starts with.

func TestOllamaEnvOfTakesOnlyTheAllowlist(t *testing.T) {
	env := []string{
		"=C:=C:\\synthetic", // Windows' per-drive entry: no name
		"OLLAMA_NUM_PARALLEL=4",
		"OLLAMA_HOST=127.0.0.1:11434",
		"OLLAMA_MODELS=C:\\synthetic\\models",
		"SYNTHETIC_TOKEN=synthetic-secret-value",
		"OLLAMA_FLASH_ATTENTION=1",
		"OLLAMA_KV_CACHE_TYPE=", // set empty = unset for Ollama
		"OLLAMA_NUM_PARALLEL=2", // a later entry wins, as os/exec passes it on
		"NOVALUE",
	}
	got := ollamaEnvOf(env, false)
	if want := (OllamaEnv{NumParallel: "2", FlashAttention: "1"}); got != want {
		t.Fatalf("ollamaEnvOf = %+v, want %+v", got, want)
	}
	b, _ := json.Marshal(got)
	if string(b) != `{"OLLAMA_NUM_PARALLEL":"2","OLLAMA_FLASH_ATTENTION":"1"}` {
		t.Fatalf("wire form %s", b)
	}
	for _, leak := range []string{"OLLAMA_HOST", "OLLAMA_MODELS", "synthetic-secret-value", "KV_CACHE"} {
		if strings.Contains(string(b), leak) {
			t.Errorf("wire form carries %s: %s", leak, b)
		}
	}
	if b, _ := json.Marshal(ollamaEnvOf(nil, false)); string(b) != `{}` {
		t.Fatalf("nothing set must be {} (Ollama's defaults), got %s", b)
	}
}

func TestOllamaEnvNamesFoldOnlyWhereThePlatformDoes(t *testing.T) {
	env := []string{"ollama_num_parallel=3", "Ollama_Context_Length=8192"}
	if got := ollamaEnvOf(env, true); got != (OllamaEnv{NumParallel: "3", ContextLength: "8192"}) {
		t.Fatalf("case-insensitive names (Windows): %+v", got)
	}
	if got := ollamaEnvOf(env, false); got != (OllamaEnv{}) {
		t.Fatalf("case-sensitive names (Linux) must not match: %+v", got)
	}
}

func TestOllamaEnvValuesAreCutToTheSchemaLength(t *testing.T) {
	long := strings.Repeat("ä", 100)
	got := ollamaEnvOf([]string{"OLLAMA_KV_CACHE_TYPE=" + long}, false).KVCacheType
	if n := len([]rune(got)); n != ollamaEnvMaxLen || !strings.HasPrefix(long, got) {
		t.Fatalf("cut to %d characters, want %d of the value", n, ollamaEnvMaxLen)
	}
}

const ollamaEnvHelper = "SKIRNIR_TEST_OLLAMA_ENV_HELPER"

// TestOllamaEnvHelperProcess is not a test: started as the stand-in "ollama" child, it exits at once.
func TestOllamaEnvHelperProcess(t *testing.T) {
	if os.Getenv(ollamaEnvHelper) == "" {
		t.Skip("only as a child process")
	}
	os.Exit(0)
}

// copyTestBinary puts this test binary under `name` (+ .exe on Windows) in a temporary folder.
func copyTestBinary(t *testing.T, name string) string {
	t.Helper()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	dst := filepath.Join(t.TempDir(), name)
	src, err := os.Open(exe)
	if err != nil {
		t.Fatal(err)
	}
	defer src.Close()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY, 0o755)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := io.Copy(out, src); err != nil {
		t.Fatal(err)
	}
	if err := out.Close(); err != nil {
		t.Fatal(err)
	}
	return dst
}

// runChildOnce starts the spec once through the supervisor's real start path with a base environment as the child's
// account would give it, and waits until it exits.
func runChildOnce(t *testing.T, s *Supervisor, sp ChildSpec, base []string) {
	t.Helper()
	l := &childLaunch{runAs: "test", attr: childProcAttr(), env: base, release: func() {}}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	msg, err := s.runOnce(ctx, sp, s.children[sp.Name], newChildWriter(LogCfg{Dir: t.TempDir()}, sp.Name), l)
	if err != nil {
		t.Fatalf("%s: %s (%v)", sp.Name, msg, err)
	}
}

func TestSupervisorRecordsTheSettingsItsOllamaChildStartedWith(t *testing.T) {
	args := []string{"-test.run=^TestOllamaEnvHelperProcess$"}
	ollama := ChildSpec{Name: "ollama", Cmd: copyTestBinary(t, "ollama"), Args: args,
		Env: []string{ollamaEnvHelper + "=1", "OLLAMA_NUM_PARALLEL=2", "SYNTHETIC_TOKEN=synthetic-secret-value"}}
	stt := ChildSpec{Name: "stt", Cmd: copyTestBinary(t, "stt"), Args: args, Env: []string{ollamaEnvHelper + "=1", "OLLAMA_NUM_PARALLEL=8"}}
	s, err := newSupervisor([]ChildSpec{ollama, stt}, LogCfg{Dir: t.TempDir()}, quietLogger(), childDirsFor(t.TempDir(), ""))
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := s.ollamaEnv("ollama"); ok {
		t.Fatal("before its first start the agent cannot tell the settings")
	}
	// the account's environment sets 4 and a context; the child's own env (configuration) overrides the 4
	base := append(os.Environ(), "OLLAMA_NUM_PARALLEL=4", "OLLAMA_CONTEXT_LENGTH=8192")
	runChildOnce(t, s, ollama, base)
	runChildOnce(t, s, stt, base)
	got, ok := s.ollamaEnv("ollama")
	if !ok || got.NumParallel != "2" || got.ContextLength != "8192" {
		t.Fatalf("settings of the Ollama child = %+v %v, want NUM_PARALLEL 2 (its env over the account's) and CONTEXT_LENGTH 8192", got, ok)
	}
	if _, ok := s.ollamaEnv("stt"); ok {
		t.Fatal("a child that is not Ollama has no Ollama settings")
	}
	if _, ok := s.ollamaEnv(""); ok {
		t.Fatal("no Ollama child (tray app): the agent cannot tell")
	}
	if _, ok := (*Supervisor)(nil).ollamaEnv("ollama"); ok {
		t.Fatal("no supervisor: the agent cannot tell")
	}
}

func TestHeartbeatCarriesTheOllamaSettingsOnlyWhenKnown(t *testing.T) {
	g, _ := newGPU(gpuProbeNone)
	h := newHeartbeat("synthetic-node", g, quietLogger())
	h.sup = &Supervisor{children: map[string]*childState{
		"ollama": {spec: ChildSpec{Name: "ollama", Cmd: `C:\synthetic\ollama.exe`}, ollamaEnv: &OllamaEnv{NumParallel: "2"}}}}
	h.ollamaUp = newOllamaUpdater(OllamaUpdateCfg{}, []ChildSpec{{Name: "ollama", Cmd: `C:\synthetic\ollama.exe`}}, TunnelCfg{}, nil, quietLogger())
	p, err := h.payload(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	b, _ := json.Marshal(p["ollama_env"])
	if string(b) != `{"OLLAMA_NUM_PARALLEL":"2"}` {
		t.Fatalf("heartbeat ollama_env = %s", b)
	}
	// rejected: Ollama is not a child of this agent (tray app) - the field is absent, not {}
	h.ollamaUp = newOllamaUpdater(OllamaUpdateCfg{}, []ChildSpec{{Name: "stt", Cmd: "/synthetic/python"}}, TunnelCfg{}, nil, quietLogger())
	if p, _ = h.payload(context.Background()); p["ollama_env"] != nil {
		t.Fatalf("without an Ollama child the heartbeat must not carry ollama_env: %v", p["ollama_env"])
	}
	h.ollamaUp = nil
	if p, _ = h.payload(context.Background()); p["ollama_env"] != nil {
		t.Fatalf("without an updater the heartbeat must not carry ollama_env: %v", p["ollama_env"])
	}
}
