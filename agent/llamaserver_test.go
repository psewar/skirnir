package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// llama-server as upstream (agent 0.44.0, ADR-0187): configuration, facts, the watcher's model_load_api and the
// passthrough of exactly POST /models/load and POST /models/unload.

func TestConfigUpstreamAPILlamaServer(t *testing.T) {
	base := "router:\n  url: https://r.example.net\nchildren:\n  - name: llama\n    cmd: llama-server.exe\n"
	c, err := loadConfig(writeCfg(t, base+"tunnel:\n  upstream: http://127.0.0.1:8080\n  upstream_api: llama-server\n"))
	if err != nil || c.Tunnel.UpstreamAPI != upstreamLlamaServer {
		t.Fatalf("llama-server must be accepted: %v", err)
	}
	if !openAICompatible(c.Tunnel.UpstreamAPI) || openAICompatible(upstreamOllama) || !openAICompatible(upstreamOpenAI) {
		t.Fatal("llama-server and openai are OpenAI-compatible, ollama is not")
	}
	// optionally as upstream_child, like an openai server (with a standby too)
	child := base + "tunnel:\n  upstream: http://127.0.0.1:8080\n  upstream_api: llama-server\n  upstream_child: llama\n"
	if _, err := loadConfig(writeCfg(t, child)); err != nil {
		t.Fatalf("upstream_child with llama-server refused: %v", err)
	}
	// rejected: other spellings are not aliases; they are refused at load, not discovered at runtime
	for _, bad := range []string{"llama_server", "llamaserver", "Llama-Server", "llama.cpp"} {
		_, err := loadConfig(writeCfg(t, base+"tunnel:\n  upstream_api: "+bad+"\n"))
		if err == nil || !strings.Contains(err.Error(), "llama-server") {
			t.Fatalf("upstream_api %q accepted or error without the allowed values: %v", bad, err)
		}
	}
}

// The facts name the chat API: a llama-server is "openai", so a router that does not know llama-server still sends it
// chat in OpenAI form and never asks it for /api/version.
func TestFactsLlamaServerIsOpenAI(t *testing.T) {
	g, _ := newGPU(gpuProbeNone)
	f := collectFacts(context.Background(), "", "http://127.0.0.1:1", upstreamLlamaServer, g)
	if f.UpstreamAPI != upstreamOpenAI || f.OllamaVersion != "" {
		t.Fatalf("llama-server facts: upstream_api %q, ollama_version %q", f.UpstreamAPI, f.OllamaVersion)
	}
}

func TestModelLoadAPI(t *testing.T) {
	st := func(v string) *struct {
		Value string `json:"value"`
	} {
		return &struct {
			Value string `json:"value"`
		}{Value: v}
	}
	router := []openAIModel{{ID: "big", Status: st("loaded")}, {ID: "small", Status: st("unloaded")}}
	cases := []struct {
		name   string
		api    string
		models []openAIModel
		want   string
	}{
		{"router mode: every model with a status", upstreamLlamaServer, router, modelLoadLlamaServer},
		{"empty ids are skipped like in openAIEntries", upstreamLlamaServer, append([]openAIModel{{ID: ""}}, router...), modelLoadLlamaServer},
		{"single-model mode: no status", upstreamLlamaServer, []openAIModel{{ID: "one"}}, ""},
		{"one model without a status", upstreamLlamaServer, []openAIModel{{ID: "a", Status: st("loaded")}, {ID: "b"}}, ""},
		{"nothing listed says nothing", upstreamLlamaServer, nil, ""},
		{"a status alone is not enough: openai (Strata) has no /models/load", upstreamOpenAI, router, ""},
		{"ollama never", upstreamOllama, router, ""},
	}
	for _, c := range cases {
		if got := modelLoadAPI(c.api, c.models); got != c.want {
			t.Errorf("%s: %q, want %q", c.name, got, c.want)
		}
	}
}

func TestOllamaWatcherLlamaServerRouterMode(t *testing.T) {
	f := &fakeOpenAI{}
	srv := httptest.NewServer(f)
	defer srv.Close()
	w := newOllamaWatcher(srv.URL, upstreamLlamaServer, quietLogger())
	if w.every != 2*time.Second || w.client.Timeout != 10*time.Second {
		t.Fatalf("llama-server: 2 s poll, 10 s timeout expected, got %v / %v", w.every, w.client.Timeout)
	}
	ctx := context.Background()

	// Router mode: installed = every listed model, loaded = only status loaded (not loading, not sleeping)
	f.set(`{"id":"big","status":{"value":"loaded"}},{"id":"small","status":{"value":"loaded"}},` +
		`{"id":"cold","status":{"value":"unloaded"}},{"id":"warming","status":{"value":"loading"}},` +
		`{"id":"idle","status":{"value":"sleeping"}},{"id":"broken","status":{"value":"unloaded","failed":true,"exit_code":1}}`)
	w.poll(ctx, time.Now())
	st, have := w.Snapshot()
	if !have || !st.Up || len(st.Tags) != 6 || len(st.PS) != 2 {
		t.Fatalf("router mode: %d tags, %d loaded, %+v", len(st.Tags), len(st.PS), st)
	}
	for i, want := range []string{"big", "small"} {
		if e := entry(t, st.PS[i]); e["name"] != want || e["size"] != float64(0) {
			t.Fatalf("loaded entry %d: %v", i, e)
		}
	}
	if st.ModelLoadAPI != modelLoadLlamaServer {
		t.Fatalf("router mode -> model_load_api llama-server, got %q", st.ModelLoadAPI)
	}
	b, _ := json.Marshal(st)
	if !strings.Contains(string(b), `"model_load_api":"llama-server"`) {
		t.Fatalf("the fact travels in the OLLAMA frame: %s", b)
	}
	rev := st.Rev

	// The same server restarted in single-model mode: the fact goes away, with a new revision
	f.set(`{"id":"one","object":"model"}`)
	w.poll(ctx, time.Now())
	if st, _ = w.Snapshot(); st.ModelLoadAPI != "" || st.Rev == rev || len(st.PS) != 1 {
		t.Fatalf("single-model mode: no model_load_api, new revision: %+v", st)
	}
	b, _ = json.Marshal(st)
	if strings.Contains(string(b), "model_load_api") {
		t.Fatalf("absent, not empty, without the fact: %s", b)
	}

	// Back in router mode, then held: a held server loads nothing on request, the fact is cleared at once
	f.set(`{"id":"big","status":{"value":"loaded"}}`)
	w.poll(ctx, time.Now())
	if st, _ = w.Snapshot(); st.ModelLoadAPI != modelLoadLlamaServer {
		t.Fatalf("router mode again: %+v", st)
	}
	w.SetHeld(true, time.Now())
	if st, _ = w.Snapshot(); st.ModelLoadAPI != "" || st.UpstreamState != upstreamHeld {
		t.Fatalf("held: no model_load_api: %+v", st)
	}
	w.SetHeld(false, time.Now())
	if st, _ = w.Snapshot(); st.ModelLoadAPI != "" || st.UpstreamState != upstreamStarting {
		t.Fatalf("starting: no model_load_api: %+v", st)
	}
	w.poll(ctx, time.Now())
	if st, _ = w.Snapshot(); st.ModelLoadAPI != modelLoadLlamaServer || st.UpstreamState != "" {
		t.Fatalf("answering again: model_load_api back: %+v", st)
	}

	// Down: the fact goes with the server
	srv.Close()
	w.startEnd = time.Time{}
	for range w.downAfter {
		w.poll(ctx, time.Now())
	}
	if st, _ = w.Snapshot(); st.Up || st.ModelLoadAPI != "" {
		t.Fatalf("down: up false, no model_load_api: %+v", st)
	}
}

// An openai upstream that lists statuses (Strata) never reports model_load_api: the agent would refuse the calls.
func TestOllamaWatcherOpenAIStatusIsNoModelLoadAPI(t *testing.T) {
	f := &fakeOpenAI{}
	srv := httptest.NewServer(f)
	defer srv.Close()
	w := newOllamaWatcher(srv.URL, upstreamOpenAI, quietLogger())
	f.set(`{"id":"big-moe","status":{"value":"loaded"}},{"id":"other","status":{"value":"unloaded"}}`)
	w.poll(context.Background(), time.Now())
	if st, _ := w.Snapshot(); !st.Up || st.ModelLoadAPI != "" || len(st.PS) != 1 {
		t.Fatalf("openai with statuses: %+v", st)
	}
}

func newTestTunnelAPI(upstream, api string) *Tunnel {
	tun := newTestTunnel(upstream, nil)
	tun.upstreamAPI = api
	return tun
}

// TM-14, ADR-0073/ADR-0187: with upstream_api llama-server exactly POST /models/load and POST /models/unload pass (query
// stripped, so ?wait=1 passes too); /models with any method (download, delete), other methods and near misses are refused
// without reaching the upstream. For ollama and openai both paths stay refused.
func TestPassthroughLlamaServerModelControl(t *testing.T) {
	up := &countingServer{reply: `{"success":true}`}
	srv := httptest.NewServer(up)
	defer srv.Close()

	tun := newTestTunnelAPI(srv.URL, upstreamLlamaServer)
	allowed := [][2]string{{"POST", "/models/load"}, {"POST", "/models/unload"}, {"POST", "/models/unload?wait=1"},
		{"POST", "/v1/chat/completions"}, {"GET", "/v1/models"}}
	for i, r := range allowed {
		st, _, body := respOf(t, runHandle(t, tun, r[0], r[1], `{"model":"big"}`))
		if st != 200 || body != up.reply || len(up.calls()) != i+1 {
			t.Fatalf("llama-server %s %s: %d %q, upstream calls %v", r[0], r[1], st, body, up.calls())
		}
	}
	if got := up.calls()[2]; got != "POST /models/unload?wait=1" {
		t.Fatalf("the query reaches the server unchanged: %q", got)
	}
	n := len(up.calls())

	refused := [][2]string{
		{"POST", "/models"}, {"DELETE", "/models"}, {"GET", "/models"}, {"PUT", "/models"},
		{"GET", "/models/load"}, {"GET", "/models/unload"}, {"DELETE", "/models/unload"}, {"PUT", "/models/load"},
		{"POST", "/models/unload/../x"}, {"POST", "/models/load/"}, {"POST", "/models/../models/load"},
		{"POST", "/MODELS/LOAD"}, {"POST", "/v1/models/load"}, {"POST", "/models/download"}, {"POST", "/api/pull"},
	}
	for _, r := range refused {
		st, _, body := respOf(t, runHandle(t, tun, r[0], r[1], `{"model":"big"}`))
		if st != http.StatusForbidden || !strings.Contains(body, "path_not_allowed_on_node") {
			t.Fatalf("llama-server %s %s: %d %q", r[0], r[1], st, body)
		}
	}
	for _, api := range []string{upstreamOllama, upstreamOpenAI, ""} {
		other := newTestTunnelAPI(srv.URL, api)
		for _, r := range [][2]string{{"POST", "/models/load"}, {"POST", "/models/unload"}, {"POST", "/models/unload?wait=1"}} {
			st, _, body := respOf(t, runHandle(t, other, r[0], r[1], `{"model":"big"}`))
			if st != http.StatusForbidden || !strings.Contains(body, "path_not_allowed_on_node") {
				t.Fatalf("upstream_api %q %s %s: %d %q", api, r[0], r[1], st, body)
			}
		}
	}
	if len(up.calls()) != n {
		t.Fatalf("a refused request reached the upstream: %v", up.calls()[n:])
	}
}

func TestPassthroughLlamaServerListIsNarrow(t *testing.T) {
	if len(passthroughLlamaServer) != 2 {
		t.Fatalf("exactly two llama-server paths, got %v", passthroughLlamaServer)
	}
	for p, methods := range passthroughLlamaServer {
		if len(methods) != 1 || methods[0] != http.MethodPost || !strings.HasPrefix(p, "/models/") {
			t.Fatalf("unexpected llama-server passthrough entry %q %v", p, methods)
		}
		if _, ok := passthroughAllowed[p]; ok {
			t.Fatalf("%s is in the general list, so every upstream would forward it", p)
		}
	}
	if _, ok := passthroughLlamaServer["/models"]; ok {
		t.Fatal("/models (download, delete) must never be forwarded")
	}
}
