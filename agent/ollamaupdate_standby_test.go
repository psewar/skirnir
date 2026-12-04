package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// ADR-0158: the standby Ollama of tunnel.upstream_fallback is the updater's child; the reasons it is not are facts.

func standbyTunnel() TunnelCfg {
	return TunnelCfg{Upstream: "http://127.0.0.1:8080", UpstreamAPI: upstreamOpenAI, UpstreamChild: "strata",
		UpstreamFallback: &FallbackCfg{Child: "ollama", Upstream: "http://127.0.0.1:11434"}}
}

func windowsArchive() (string, error) { return "ollama-windows-amd64.zip", nil }

func TestOllamaUpdaterChildAndReason(t *testing.T) {
	off := false
	strata := ChildSpec{Name: "strata", Cmd: `C:\S\strata.exe`}
	standby := ChildSpec{Name: "ollama", Cmd: `C:\O\ollama.exe`}
	other := ChildSpec{Name: "other-ollama", Cmd: `C:\X\ollama.exe`}
	cases := []struct {
		name          string
		cfg           OllamaUpdateCfg
		specs         []ChildSpec
		tun           TunnelCfg
		archiveFails  bool
		child, role   string
		reason        string
		versionTarget string
	}{
		{name: "standby is the child", specs: []ChildSpec{strata, standby}, tun: standbyTunnel(), child: "ollama", role: ollamaRoleStandby,
			versionTarget: "http://127.0.0.1:11434"},
		{name: "standby wins over another Ollama child", specs: []ChildSpec{other, strata, standby}, tun: standbyTunnel(), child: "ollama",
			role: ollamaRoleStandby, versionTarget: "http://127.0.0.1:11434"},
		{name: "main Ollama as before", specs: []ChildSpec{standby}, tun: TunnelCfg{Upstream: "http://127.0.0.1:11434"}, child: "ollama",
			role: ollamaRoleMain, versionTarget: "http://127.0.0.1:11434"},
		{name: "Ollama not a child", specs: []ChildSpec{{Name: "stt", Cmd: "/x/python"}}, tun: TunnelCfg{Upstream: "http://127.0.0.1:11434"},
			reason: unmanagedNotAChild},
		{name: "disabled Ollama child", specs: []ChildSpec{{Name: "ollama", Cmd: `C:\O\ollama.exe`, Enabled: &off}},
			tun: TunnelCfg{Upstream: "http://127.0.0.1:11434"}, reason: unmanagedNotAChild},
		{name: "server without standby", specs: []ChildSpec{strata, other}, tun: TunnelCfg{Upstream: "http://127.0.0.1:8080", UpstreamAPI: upstreamOpenAI},
			reason: unmanagedNoOllama},
		{name: "updates switched off", cfg: OllamaUpdateCfg{Enabled: &off}, specs: []ChildSpec{strata, standby}, tun: standbyTunnel(),
			child: "ollama", role: ollamaRoleStandby, reason: unmanagedDisabled, versionTarget: "http://127.0.0.1:11434"},
		{name: "no archive for this platform", specs: []ChildSpec{standby}, tun: TunnelCfg{Upstream: "http://127.0.0.1:11434"},
			archiveFails: true, child: "ollama", role: ollamaRoleMain, reason: unmanagedPlatform, versionTarget: "http://127.0.0.1:11434"},
	}
	for _, c := range cases {
		u := newOllamaUpdater(c.cfg, c.specs, c.tun, nil, quietLogger())
		u.archive = windowsArchive
		if c.archiveFails {
			u.archive = func() (string, error) { return "", errors.New("no archive for linux/amd64") }
		}
		if u.child != c.child || u.role != c.role {
			t.Errorf("%s: child %q role %q, want %q %q", c.name, u.child, u.role, c.child, c.role)
		}
		if got := u.UnmanagedReason(); got != c.reason {
			t.Errorf("%s: reason %q, want %q", c.name, got, c.reason)
		}
		if u.Managed() != (c.reason == "") || u.SwapGate() != (c.reason == "") {
			t.Errorf("%s: managed %v swap gate %v with reason %q", c.name, u.Managed(), u.SwapGate(), c.reason)
		}
		if c.child != "" && u.upstream != c.versionTarget {
			t.Errorf("%s: version checked at %q, want %q", c.name, u.upstream, c.versionTarget)
		}
	}
	if (*OllamaUpdater)(nil).UnmanagedReason() != unmanagedNotAChild || (*OllamaUpdater)(nil).Managed() {
		t.Fatal("a missing updater manages nothing")
	}
	// Without the upstream hold wired in, an order for the standby is refused (it could start it next to the server).
	u := newOllamaUpdater(OllamaUpdateCfg{}, []ChildSpec{strata, standby}, standbyTunnel(), nil, quietLogger())
	u.archive = windowsArchive
	err := u.verifyOrder(OllamaUpdateOrder{Version: "0.34.4", File: "ollama-windows-amd64.zip", Sha256: strings.Repeat("a", 64)})
	if err == nil || !strings.Contains(err.Error(), "without the upstream hold") {
		t.Fatalf("standby without gate: %v", err)
	}
}

// standbyRig: an updater for the standby with the real upstream hold on a supervisor without processes.
type standbyRig struct {
	u    *OllamaUpdater
	hold *upstreamHold
	sup  *Supervisor
	dir  string
	root string
	ver  string
	o    OllamaUpdateOrder
}

func newStandbyRig(t *testing.T) *standbyRig {
	t.Helper()
	const ver, archive = "0.34.4", "ollama-windows-amd64.zip"
	srv, sum, size := releaseServer(t, ver, archive)
	root := t.TempDir()
	dir := filepath.Join(root, "Ollama")
	writeFile(t, filepath.Join(dir, "ollama.exe"), "alt")
	writeFile(t, filepath.Join(dir, "lib", "ollama", "a.dll"), "alt")
	sup := &Supervisor{children: map[string]*childState{"strata": {}, "ollama": {}}}
	sup.Park("ollama")
	tun := standbyTunnel()
	specs := []ChildSpec{{Name: "strata", Cmd: `C:\S\strata.exe`}, {Name: "ollama", Cmd: filepath.Join(dir, "ollama.exe")}}
	u := newOllamaUpdater(OllamaUpdateCfg{Source: srv.URL + "/"}, specs, tun, sup, quietLogger())
	u.archive = windowsArchive
	u.free = func(string) (uint64, error) { return 1 << 40, nil }
	u.trusted = func() bool { return true } // a protected install: the binary may be asked for its version
	u.probe = func(p string) (string, error) { return strings.TrimPrefix(readFile(t, p), "neu "), nil }
	u.verifyWait, u.verifyPoll = time.Second, 50*time.Millisecond
	u.swapWait = 5 * time.Second
	sw := newUpstreamSwitch(tun.UpstreamFallback)
	w := newOllamaWatcher("http://127.0.0.1:9", upstreamOpenAI, quietLogger())
	h := newUpstreamHold(sup, "strata", tun.UpstreamFallback, sw, w, quietLogger())
	u.standby, h.onStandbyStart = h, u.standbyStarted
	return &standbyRig{u: u, hold: h, sup: sup, dir: dir, root: root, ver: ver,
		o: OllamaUpdateOrder{Version: ver, File: archive, Sha256: sum, Size: size}}
}

// running reports what the standby's ollama.exe says, but only while the supervisor lets it run.
func (r *standbyRig) liveWhileRunning(t *testing.T) func(context.Context) string {
	return func(context.Context) string {
		if r.sup.isHeld("ollama") {
			return ""
		}
		return strings.TrimPrefix(readFile(t, filepath.Join(r.dir, "ollama.exe")), "neu ")
	}
}

func (r *standbyRig) staging() string { return filepath.Join(r.root, ".skirnir-ollama-update") }

func waitFor(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// The server runs, the standby is stopped: the files are swapped in that gap without starting the standby; its next
// start proves the version and only then the backup goes.
func TestOllamaStandbyUpdateInTheGap(t *testing.T) {
	r := newStandbyRig(t)
	r.u.live = r.liveWhileRunning(t)
	if !r.u.Managed() || !r.u.Standby() {
		t.Fatalf("the standby must be offered for updates: reason %q", r.u.UnmanagedReason())
	}
	if v := r.u.installedVersion(context.Background()); v != "alt" {
		t.Fatalf("stopped standby: version from its binary, got %q", v)
	}
	err, ready := runWithRelease(t, r.u, r.o, r.dir)
	if err != nil || !ready {
		t.Fatalf("run: %v ready=%v", err, ready)
	}
	if !r.sup.isHeld("ollama") || r.sup.isHeld("strata") {
		t.Fatal("an update in the gap must neither start the standby nor stop the server")
	}
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "neu "+r.ver {
		t.Fatal("files not swapped in the gap")
	}
	if rep := r.u.Report(); rep == nil || rep.State != "applied" || !strings.Contains(rep.Message, "next start") {
		t.Fatalf("report: %+v", rep)
	}
	if _, err := os.Stat(filepath.Join(r.staging(), "old", "ollama.exe")); err != nil {
		t.Fatal("the backup must stay until the standby's start proved the version")
	}
	if v := r.u.installedVersion(context.Background()); v != r.ver {
		t.Fatalf("heartbeat version after the swap: %q", v)
	}
	r.hold.apply(true, time.Now()) // the router holds the server: the standby starts and proves the version
	waitFor(t, "the proof", func() bool {
		_, err := os.Stat(r.staging())
		return os.IsNotExist(err)
	})
	if rep := r.u.Report(); rep.State != "applied" {
		t.Fatalf("a passed proof keeps the report: %+v", rep)
	}
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "neu "+r.ver || r.sup.isHeld("ollama") {
		t.Fatal("after the proof the new standby runs")
	}
}

// The standby's first start after a swap in the gap does not report the version: back to the backup.
func TestOllamaStandbyProofFailsRollsBack(t *testing.T) {
	r := newStandbyRig(t)
	r.u.live = func(context.Context) string { return "" } // the new standby never answers
	if err, _ := runWithRelease(t, r.u, r.o, r.dir); err != nil {
		t.Fatalf("run: %v", err)
	}
	r.hold.apply(true, time.Now())
	waitFor(t, "the rollback", func() bool { rep := r.u.Report(); return rep != nil && rep.State == "failed" })
	if rep := r.u.Report(); !strings.Contains(rep.Message, "rolled back (true)") {
		t.Fatalf("report: %+v", rep)
	}
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "alt" || readFile(t, filepath.Join(r.dir, "lib", "ollama", "a.dll")) != "alt" {
		t.Fatal("backup not restored")
	}
	if r.sup.isHeld("ollama") {
		t.Fatal("the standby serves again after the rollback")
	}
}

// The standby serves (the server is held): after the router's release it is stopped, swapped, started and checked at its
// own URL, like a main Ollama. A switch the router orders meanwhile waits until the swap and its check are done.
func TestOllamaStandbyUpdateWhileServing(t *testing.T) {
	r := newStandbyRig(t)
	r.hold.apply(true, time.Now())
	if r.sup.isHeld("ollama") {
		t.Fatal("setup: the standby must serve")
	}
	var checks atomic.Int32
	var verified atomic.Bool
	verifying := make(chan struct{})
	live := r.liveWhileRunning(t)
	r.u.live = func(ctx context.Context) string {
		if checks.Add(1) == 2 { // the first check is the downgrade check before the download
			close(verifying)
			time.Sleep(300 * time.Millisecond)
			v := live(ctx)
			verified.Store(true)
			return v
		}
		return live(ctx)
	}
	done := make(chan error, 1)
	go func() { err, _ := runWithRelease(t, r.u, r.o, r.dir); done <- err }()
	<-verifying
	released := make(chan bool, 1)
	go func() { r.hold.apply(false, time.Now()); released <- verified.Load() }()
	if err := <-done; err != nil {
		t.Fatalf("run: %v", err)
	}
	if !<-released {
		t.Fatal("a release must wait until the standby's update is swapped and checked")
	}
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "neu "+r.ver {
		t.Fatal("files not swapped")
	}
	if _, err := os.Stat(r.staging()); !os.IsNotExist(err) {
		t.Fatal("a proven swap removes the staging folder")
	}
	if !r.sup.isHeld("ollama") || r.sup.isHeld("strata") {
		t.Fatal("after the update the waiting release ran: server started, standby stopped")
	}
}

// A switch in progress: the swap waits for it and says so; nothing is touched until the switch has finished.
func TestOllamaStandbyUpdateWaitsForSwitch(t *testing.T) {
	r := newStandbyRig(t)
	r.u.live = r.liveWhileRunning(t)
	r.hold.mu.Lock() // a hold or release in progress
	done := make(chan error, 1)
	go func() { err, _ := runWithRelease(t, r.u, r.o, r.dir); done <- err }()
	waitFor(t, "the waiting report", func() bool {
		rep := r.u.Report()
		return rep != nil && rep.State == "swapping" && strings.Contains(rep.Message, "switch")
	})
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "alt" {
		t.Fatal("swapped during a switch")
	}
	r.hold.mu.Unlock()
	if err := <-done; err != nil {
		t.Fatalf("run: %v", err)
	}
	if readFile(t, filepath.Join(r.dir, "ollama.exe")) != "neu "+r.ver {
		t.Fatal("not swapped after the switch")
	}
}

// A new order replaces a proof still pending from the previous one.
func TestOllamaStandbyNewOrderReplacesProof(t *testing.T) {
	r := newStandbyRig(t)
	r.u.live = r.liveWhileRunning(t)
	if err, _ := runWithRelease(t, r.u, r.o, r.dir); err != nil {
		t.Fatalf("run: %v", err)
	}
	if r.u.proof == nil {
		t.Fatal("proof pending after a swap in the gap")
	}
	r.u.swapWait = 100 * time.Millisecond
	_ = r.u.run(r.o) // same version again: passes the checks and then waits in vain for the router
	if r.u.proof != nil {
		t.Fatal("a new order must drop the pending proof")
	}
}

// The heartbeat reports the standby's version: from its URL while it runs, else from its binary.
func TestHeartbeatStandbyVersion(t *testing.T) {
	r := newStandbyRig(t)
	r.u.live = r.liveWhileRunning(t)
	h := newHeartbeat("n", nil, quietLogger())
	h.ollamaUp = r.u // h.upstream stays "" as for every OpenAI-compatible upstream
	if v := h.ollamaVersionCached(context.Background()); v != "alt" {
		t.Fatalf("stopped standby: %q", v)
	}
	h2 := newHeartbeat("n", nil, quietLogger())
	if v := h2.ollamaVersionCached(context.Background()); v != "" {
		t.Fatalf("without upstream and standby no version: %q", v)
	}
}

// TM-14: a binary someone else could change (user_writable_reason accepted it for the child) is never run by the agent
// to ask its version; the version comes from the running standby and is remembered while it is stopped.
func TestStandbyVersionDoesNotRunAnUntrustedBinary(t *testing.T) {
	r := newStandbyRig(t)
	r.u.trusted = func() bool { return false }
	probed := 0
	r.u.probe = func(string) (string, error) { probed++; return "alt", nil }
	running := false
	r.u.live = func(context.Context) string {
		if running {
			return "0.34.0"
		}
		return ""
	}
	if v := r.u.installedVersion(context.Background()); v != "" || probed != 0 {
		t.Fatalf("untrusted, stopped, never seen: no version and no run, got %q after %d runs", v, probed)
	}
	running = true
	if v := r.u.installedVersion(context.Background()); v != "0.34.0" {
		t.Fatalf("running: %q", v)
	}
	running = false
	if v := r.u.installedVersion(context.Background()); v != "0.34.0" || probed != 0 {
		t.Fatalf("stopped again: the remembered version, got %q after %d runs", v, probed)
	}
}
