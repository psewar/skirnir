package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// TestOllamaUpdateRefusedWhenTheInstalledVersionIsUnknown (agent 0.44.2, ADR-0193, TM-14): before, an installed version
// the agent did not know (Ollama stopped, its program not asked because others can change it) let every order pass the
// downgrade check, so a router could put any old release on the node. Now the order is refused before any download, with
// the fixed kind installed_unknown in the report, unless ollama_update.allow_downgrade is set.
func TestOllamaUpdateRefusedWhenTheInstalledVersionIsUnknown(t *testing.T) {
	const archive = "ollama-windows-amd64.zip"
	srv, sum, size := releaseServer(t, "0.30.0", archive)
	dir := filepath.Join(t.TempDir(), "Ollama")
	writeFile(t, filepath.Join(dir, "ollama.exe"), "neu 0.34.4")
	u := testUpdater(t, srv, dir)
	u.trusted = func() bool { return false } // others can change the program: the agent does not run it to ask
	probed := 0
	u.probe = func(string) (string, error) { probed++; return "0.34.4", nil }
	u.live = func(context.Context) string { return "" } // stopped
	if v := u.installedVersion(context.Background()); v != "" {
		t.Fatalf("stopped and untrusted: the version must be unknown, got %q", v)
	}

	u.Handle(OllamaUpdateOrder{Version: "0.30.0", File: archive, Sha256: sum, Size: size})
	waitFor(t, "the refusal in the report", func() bool { r := u.Report(); return r != nil && r.State == "failed" })
	if r := u.Report(); r.Kind != updateKindInstalledUnknown || r.Version != "0.30.0" {
		t.Fatalf("report %+v, want state failed with kind %q", r, updateKindInstalledUnknown)
	}
	if probed != 0 || readFile(t, filepath.Join(dir, "ollama.exe")) != "neu 0.34.4" {
		t.Fatalf("a refused order ran the program (%d) or touched it (%q)", probed, readFile(t, filepath.Join(dir, "ollama.exe")))
	}
	if _, err := os.Stat(filepath.Join(filepath.Dir(dir), ".skirnir-ollama-update")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("a refused order created the staging folder: %v", err)
	}

	// The operator's explicit switch still lets it through (here it then waits for the router's release, which never comes).
	u.cfg.AllowDowngrade = true
	u.swapWait = 200 * time.Millisecond
	if err := u.run(OllamaUpdateOrder{Version: "0.30.0", File: archive, Sha256: sum, Size: size}); err == nil || ollamaUpdateKind(err) != "" {
		t.Fatalf("with allow_downgrade the order must get past the check: %v", err)
	}
}

// TestOllamaDowngradeRefusalKinds: the rule itself, with the fixed kinds the report carries.
func TestOllamaDowngradeRefusalKinds(t *testing.T) {
	cases := []struct {
		installed, want string
		allow           bool
		kind            string // "" = accepted
	}{
		{"", "0.30.0", false, updateKindInstalledUnknown},
		{"", "0.99.0", false, updateKindInstalledUnknown}, // newer or not: unknown is no basis to judge
		{"", "0.30.0", true, ""},
		{"0.34.4", "0.34.0", false, updateKindDowngrade},
		{"0.34.4", "0.35.0-rc1", false, updateKindDowngrade}, // an order for a pre-release over a release
		{"0.34.4", "0.34.4", false, ""},
		{"0.34.4", "0.35.0", false, ""},
		{"0.14.0-rc2", "0.14.0", false, ""}, // a pre-release compares by its release part
		{"0.14.0-rc2", "0.13.9", false, updateKindDowngrade},
		{"0.14.0+cuda", "0.13.9", false, updateKindDowngrade},
		{"custom-build", "0.10.0", false, ""}, // a local build has no order to protect (ADR-0054)
	}
	for _, c := range cases {
		err := ollamaDowngradeRefusal(c.installed, c.want, c.allow)
		if got := ollamaUpdateKind(err); got != c.kind || (c.kind == "") != (err == nil) {
			t.Errorf("installed %q, order %q, allow %v: kind %q (%v), want %q", c.installed, c.want, c.allow, got, err, c.kind)
		}
	}
	if k := ollamaUpdateKind(errors.New("download failed")); k != "" {
		t.Fatalf("another failure has no fixed kind: %q", k)
	}
}
