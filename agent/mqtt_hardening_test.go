package main

import (
	"context"
	"math"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// Agent 0.43.2 (ADR-0190): the MQTT module's Ollama poller and ticker survive any configuration, and a panic in the module
// stops the service in order instead of killing the process with its children.

func TestMQTTIntervalIsNeverZeroOrLess(t *testing.T) {
	for _, s := range []float64{0, 1e-10, 0.999, -1, 3600.5, 1e300, math.Inf(1), math.Inf(-1), math.NaN()} {
		if d := mqttInterval(s); d != 30*time.Second {
			t.Fatalf("interval_s %v: ticker interval %v, want the default 30s", s, d)
		}
	}
	for s, want := range map[float64]time.Duration{1: time.Second, 30: 30 * time.Second, 3600: time.Hour} {
		if d := mqttInterval(s); d != want {
			t.Fatalf("interval_s %v: %v, want %v", s, d, want)
		}
	}
}

// TestMQTTOllamaPollerRefusesBadURLsRedirectsAndHugeAnswers: an unusable URL is an error (no nil request), a redirect is
// the answer (never followed to another address), and an answer beyond the limit does not decode.
func TestMQTTOllamaPollerRefusesBadURLsRedirectsAndHugeAnswers(t *testing.T) {
	m := testModule(t)
	m.cfg.OllamaURL = "http://x%zz"
	var ps struct{}
	if err := m.ollama(context.Background(), "/api/ps", nil, &ps); err == nil {
		t.Fatal("an unparsable ollama_url must be an error")
	}
	if err := m.ollama(context.Background(), "/api/show", map[string]string{"model": "x"}, &ps); err == nil {
		t.Fatal("an unparsable ollama_url must be an error (POST)")
	}

	elsewhere := &countingServer{reply: `{"models":[]}`}
	esrv := httptest.NewServer(elsewhere)
	defer esrv.Close()
	redirect := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, esrv.URL+r.URL.Path, http.StatusFound)
	}))
	defer redirect.Close()
	m.cfg.OllamaURL = redirect.URL
	if err := m.ollama(context.Background(), "/api/ps", nil, &ps); !isStatus(err, http.StatusFound) {
		t.Fatalf("redirect: %v, want HTTP 302 as the answer", err)
	}
	if len(elsewhere.calls()) != 0 {
		t.Fatalf("the poller followed the redirect: %v", elsewhere.calls())
	}

	huge := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"models":[],"pad":"`))
		chunk := []byte(strings.Repeat("x", 1<<20))
		for i := 0; i < mqttOllamaMaxBody>>20+2; i++ {
			if _, err := w.Write(chunk); err != nil {
				return
			}
		}
		w.Write([]byte(`"}`))
	}))
	defer huge.Close()
	m.cfg.OllamaURL = huge.URL
	var out struct {
		Models []any `json:"models"`
	}
	if err := m.ollama(context.Background(), "/api/ps", nil, &out); err == nil {
		t.Fatal("an answer beyond the limit must not decode")
	}
}

// TestMQTTPanicStopsTheServiceInsteadOfTheProcess: the MQTT module runs through the same recover path as every other
// module. Without it this test binary would die with the panic.
func TestMQTTPanicStopsTheServiceInsteadOfTheProcess(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	a := &App{cfg: &Config{Node: "synthetic-node"}, log: testLogger(t), rootCtx: ctx, stop: cancel}
	a.mqRun = func(*MQTTModule, context.Context) { panic("synthetic fault in the MQTT module") }
	a.startMQTT(&MQTTCfg{Host: "broker.example.org", Port: 1883, IntervalS: 30})
	select {
	case <-ctx.Done():
	case <-time.After(5 * time.Second):
		t.Fatal("a panic in the MQTT module did not stop the service")
	}
	a.mu.Lock()
	crashed := a.crashed
	a.mu.Unlock()
	if crashed != "mqtt" {
		t.Fatalf("crashed %q, want mqtt", crashed)
	}
}
