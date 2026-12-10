package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// ADR-0184: a tunnel route may declare the service it offers; the agent validates it and reports it next to the health.

const routeServiceCfg = routeCfgOK + "      service:\n        kind: tts\n        compat: zonos3-voice-a\n"

func TestRouteServiceConfig(t *testing.T) {
	c, err := loadConfig(writeCfg(t, routeServiceCfg))
	if err != nil {
		t.Fatalf("valid service refused: %v", err)
	}
	if sv := c.Tunnel.Routes[0].Service; sv == nil || sv.Kind != "tts" || sv.Compat != "zonos3-voice-a" {
		t.Fatalf("service not read: %+v", sv)
	}
	if c, err = loadConfig(writeCfg(t, routeCfgOK)); err != nil || c.Tunnel.Routes[0].Service != nil {
		t.Fatalf("route without service: %v %+v", err, c.Tunnel.Routes[0].Service)
	}
	bad := map[string][2]string{
		"kind missing":         {"kind: tts\n", "kind: \"\"\n"},
		"kind upper case":      {"kind: tts", "kind: TTS"},
		"kind digit first":     {"kind: tts", "kind: 1tts"},
		"kind too long":        {"kind: tts", "kind: " + strings.Repeat("t", 33)},
		"compat missing":       {"compat: zonos3-voice-a", "compat: \"\""},
		"compat with space":    {"compat: zonos3-voice-a", "compat: \"zonos3 voice\""},
		"compat with slash":    {"compat: zonos3-voice-a", "compat: a/b"},
		"compat too long":      {"compat: zonos3-voice-a", "compat: " + strings.Repeat("c", 65)},
		"compat control char":  {"compat: zonos3-voice-a", "compat: \"a\\x00\""},
		"compat leading point": {"compat: zonos3-voice-a", "compat: .hidden"},
	}
	for what, rep := range bad {
		body := strings.Replace(routeServiceCfg, rep[0], rep[1], 1)
		if body == routeServiceCfg {
			t.Fatalf("%s: replacement did not apply", what)
		}
		if _, err := loadConfig(writeCfg(t, body)); err == nil || !strings.Contains(err.Error(), "service.") {
			t.Errorf("%s: accepted or wrong message: %v", what, err)
		}
	}
	// the longest allowed values pass
	ok := strings.Replace(strings.Replace(routeServiceCfg, "kind: tts", "kind: "+strings.Repeat("t", 32), 1),
		"compat: zonos3-voice-a", "compat: "+strings.Repeat("c", 64), 1)
	if _, err := loadConfig(writeCfg(t, ok)); err != nil {
		t.Fatalf("longest values refused: %v", err)
	}
}

func TestRouteServiceReported(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusOK) }))
	defer srv.Close()
	sv := &RouteService{Kind: "tts", Compat: "zonos3-voice-a"}
	r := newRoutes([]RouteCfg{
		{Name: "tts", Path: "/v2/generate", Methods: []string{"POST"}, Upstream: srv.URL, Health: "/h", Service: sv},
		{Name: "tts-voices", Path: "/v2/speakers", Methods: []string{"GET"}, Upstream: srv.URL, Health: "/h"},
	}, quietLogger())
	if got := r.Report()["tts"]; got.Up || got.Reason != routeStarting || got.Service == nil || *got.Service != *sv {
		t.Fatalf("before the first check: %+v", got)
	}
	r.checkAll(context.Background())
	rep := r.Report()
	if got := rep["tts"]; !got.Up || got.Service == nil || *got.Service != *sv {
		t.Fatalf("after the check: %+v", got)
	}
	if got := rep["tts-voices"]; !got.Up || got.Service != nil {
		t.Fatalf("plain route got a service: %+v", got)
	}
	rep["tts"].Service.Kind = "changed" // the report is a copy, also of the service
	if r.Report()["tts"].Service.Kind != "tts" || sv.Kind != "tts" {
		t.Fatal("Report hands out the configured service")
	}
	b, _ := json.Marshal(r.Report())
	want := `{"tts":{"up":true,"reason":"","service":{"kind":"tts","compat":"zonos3-voice-a"}},"tts-voices":{"up":true,"reason":""}}`
	if string(b) != want {
		t.Fatalf("wire form:\n%s\nwant\n%s", b, want)
	}
}
