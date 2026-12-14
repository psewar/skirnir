package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"
)

// Ollama state from the agent (0.14.0; Router poll.apply_ollama_push). Until 0.13, the Router polled Ollama every 5 s via the
// tunnel for /api/tags and /api/ps and inferred "offline" from failed requests. Now the agent observes its
// local Ollama itself and reports the state as a fact: installed models, loaded models, reachable yes/no. The
// report goes through the tunnel (frame OLLAMA) immediately on any change and at least every 30 s in full; while it
// is fresh, the Router no longer polls this node.

// OllamaState is the payload of the OLLAMA frame. tags/ps are the entries from Ollama's responses, unchanged.
type OllamaState struct {
	Up    bool              `json:"up"`
	Error string            `json:"error,omitempty"`
	Rev   uint64            `json:"rev"`
	TS    int64             `json:"ts"`
	Tags  []json.RawMessage `json:"tags"`
	PS    []json.RawMessage `json:"ps"`
	// UpstreamState (OpenAI-compatible upstream only, agent 0.22.0): "held" = stopped on the router's order to free the GPU,
	// "starting" = started again (or at agent start) and not answering yet. Both come with up=true and nothing loaded:
	// the node is there, its model is not. Empty = the server answers normally.
	UpstreamState string `json:"upstream_state,omitempty"`
	// Serving (agent 0.23.0, tunnel.upstream_fallback): "ollama" while the upstream is held and the standby Ollama answers
	// in its place. Then tags/ps are Ollama's (sizes as Ollama reports them) plus the held upstream's models in tags, so
	// the router can still release it for a request. Empty = the upstream serves (or nothing does while held).
	Serving string `json:"serving,omitempty"`
	// UpstreamBlocked (agent 0.26.0): the agent did not start the held upstream on a release order and keeps it held,
	// with the reason and its numbers. Cleared once the reason is gone (upstream_hold.go). nil = nothing blocks it.
	UpstreamBlocked *UpstreamBlocked `json:"upstream_blocked,omitempty"`
	// ModelLoadAPI (agent 0.44.0, ADR-0187): the answering upstream loads and unloads single models on request, and with
	// which API. "llama-server" = POST /models/load and POST /models/unload with {"model": id}, which the agent forwards
	// only for tunnel.upstream_api llama-server (passthrough.go). Set while such an upstream answers and every model it
	// lists carries a status (llama-server's router mode; single-model mode has none); empty otherwise, also while it is
	// held, starting, down or replaced by the standby Ollama. The router frees the card model by model instead of
	// stopping the server.
	ModelLoadAPI string `json:"model_load_api,omitempty"`
}

// modelLoadLlamaServer: value of OllamaState.ModelLoadAPI for a llama-server in router mode.
const modelLoadLlamaServer = upstreamLlamaServer

// UpstreamBlocked: why the agent does not start the held upstream. Reason "memory": the RAM in use plus the upstream's
// remembered need would exceed limit_percent of the RAM.
type UpstreamBlocked struct {
	Reason          string  `json:"reason"`
	RAMAvailableGiB float64 `json:"ram_available_gib"`
	RAMTotalGiB     float64 `json:"ram_total_gib"`
	NeedGiB         float64 `json:"need_gib"`
	LimitPercent    int     `json:"limit_percent"`
}

const blockedMemory = "memory"

// Values of OllamaState.UpstreamState.
const (
	upstreamHeld     = "held"
	upstreamStarting = "starting"
)

// servingOllama: value of OllamaState.Serving while the standby Ollama stands in for the held upstream.
const servingOllama = "ollama"

// fallbackStartGrace: how long a freshly started standby Ollama may not answer before the watcher counts failures.
// Ollama answers within seconds; it loads models only on request.
const fallbackStartGrace = time.Minute

// upstreamStartGrace: how long a starting OpenAI-compatible server may not answer before it counts as down. A large model
// takes about a minute to load (Strata, 2026-10-23: 25-60 s).
const upstreamStartGrace = 3 * time.Minute

// unsetKey: comparison key before the first response; psKey/rawKey never produce it (empty or lines with trailing newline).
const unsetKey = "\x00unset"

type OllamaWatcher struct {
	upstream  string
	api       string // tunnel.upstream_api: upstreamOllama, upstreamOpenAI or upstreamLlamaServer
	log       *Logger
	client    *http.Client
	every     time.Duration // Interval for /api/ps (loaded models change with every request)
	tagsEvery time.Duration // Interval for /api/tags (installed models rarely change)
	downAfter int           // number of consecutive failures before reporting "unreachable"

	mu       sync.Mutex
	st       OllamaState
	have     bool // there is a reportable state (first success or downAfter failures)
	haveTags bool
	lastTags time.Time
	fails    int
	psKey    string
	tagsKey  string
	held     bool      // upstream stopped on the router's order (SetHeld): no polling, state "held"
	startEnd time.Time // until then a non-answering OpenAI upstream is "starting", not down

	fallback  string            // standby Ollama (tunnel.upstream_fallback.upstream) while it stands in
	fbOn      bool              // standby Ollama started (SetFallback): polled instead of the held upstream
	fbEnd     time.Time         // until then a non-answering standby Ollama is still starting
	fbFails   int               // consecutive failures of the standby Ollama
	heldTags  []json.RawMessage // the upstream's models at the hold, reported with the standby's so the router can release it
	fbPSKey   string
	fbTagsKey string
}

func newOllamaWatcher(upstream, api string, log *Logger) *OllamaWatcher {
	if upstream == "" {
		return nil
	}
	// Empty lists instead of nil (otherwise `null` is sent) and comparison keys that no real response yields: the first response
	// always counts as a change, even if nothing is loaded. 0.14.0 sent `ps: null` for empty /api/ps, the Router
	// discarded the report and left the node offline (2026-09-30).
	w := &OllamaWatcher{upstream: strings.TrimRight(upstream, "/"), api: api, log: log, client: &http.Client{Timeout: 3 * time.Second},
		every: time.Second, tagsEvery: 5 * time.Second, downAfter: 3, psKey: unsetKey, tagsKey: unsetKey,
		st: OllamaState{Tags: []json.RawMessage{}, PS: []json.RawMessage{}}}
	if openAICompatible(api) {
		// An OpenAI-compatible server keeps its model loaded for as long as it runs, so its list changes rarely. A slower
		// poll with a longer timeout keeps a server that is busy reading a long prompt from being reported unreachable.
		w.every, w.client.Timeout = 5*time.Second, 10*time.Second
		w.startEnd = time.Now().Add(upstreamStartGrace) // it starts with the agent and needs a while to load
	}
	if api == upstreamLlamaServer {
		// In router mode the router loads and unloads its models and waits for this report to see a model loaded or
		// gone (ADR-0187). The list comes from llama-server's own router process, not from a model instance busy with a
		// prompt, and does not wake a sleeping model; a shorter interval keeps a cold load from waiting on the report.
		w.every = 2 * time.Second
	}
	return w
}

// SetHeld records that the OpenAI-compatible upstream was stopped (held) or started again (released) on the router's
// order (upstream_hold.go). Held: reported at once as up with nothing loaded, state "held", and not polled. Released:
// "starting" until the server answers, for at most upstreamStartGrace.
func (w *OllamaWatcher) SetHeld(held bool, now time.Time) {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	w.held = held
	w.fails = 0
	if held {
		w.startEnd = time.Time{}
		if w.st.Serving == "" {
			w.heldTags = w.st.Tags
		}
		w.setUpstreamState(upstreamHeld)
		return
	}
	w.fbOn = false
	w.startEnd = now.Add(upstreamStartGrace)
	w.setUpstreamState(upstreamStarting)
}

// StartHeld: the agent starts with the upstream held (agent 0.26.0, upstreamHold.startHeld). Reported at once as held,
// with the remembered models of the upstream, which stay listed next to the standby's so the router can release it.
func (w *OllamaWatcher) StartHeld(tags []json.RawMessage, now time.Time) {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	w.held, w.fails, w.startEnd = true, 0, time.Time{}
	w.heldTags = append([]json.RawMessage{}, tags...)
	w.st.Tags = w.heldTags
	w.setUpstreamState(upstreamHeld)
}

// UpstreamTags: the upstream's models while it answers itself (not held, no standby), for upstream.json. false = not now.
func (w *OllamaWatcher) UpstreamTags() ([]json.RawMessage, bool) {
	if w == nil {
		return nil, false
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.held || !w.have || !w.st.Up || w.st.UpstreamState != "" || w.st.Serving != "" || len(w.st.Tags) == 0 {
		return nil, false
	}
	return append([]json.RawMessage{}, w.st.Tags...), true
}

// SetBlocked reports (b != nil) or clears that the agent keeps the held upstream from starting. A new revision only on
// a real change, so a repeated check does not flood the tunnel.
func (w *OllamaWatcher) SetBlocked(b *UpstreamBlocked) {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	cur := w.st.UpstreamBlocked
	if (cur == nil && b == nil) || (cur != nil && b != nil && *cur == *b) {
		return
	}
	w.st.UpstreamBlocked = b
	w.st.Rev++
}

// SetFallback records that the standby Ollama at base was started in place of the held upstream: from now on the
// watcher polls it and reports its models (state "held", serving "ollama" once it answers). Call after SetHeld(true).
func (w *OllamaWatcher) SetFallback(base string, now time.Time) {
	if w == nil {
		return
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	w.fallback, w.fbOn, w.fbEnd, w.fbFails = strings.TrimRight(base, "/"), true, now.Add(fallbackStartGrace), 0
	w.fbPSKey, w.fbTagsKey = unsetKey, unsetKey
}

// setUpstreamState: up with nothing loaded and the given state; a new revision only on a change. Caller holds w.mu.
func (w *OllamaWatcher) setUpstreamState(s string) {
	if w.have && w.st.Up && w.st.UpstreamState == s && len(w.st.PS) == 0 && w.st.Serving == "" && w.st.ModelLoadAPI == "" {
		return
	}
	if w.st.Serving != "" { // the standby's models leave with it; the upstream's stay known
		w.st.Tags, w.st.Serving, w.tagsKey = w.heldTags, "", unsetKey
	}
	// a held or starting server loads nothing on request; the next answer reports it again
	w.st.Up, w.st.Error, w.st.UpstreamState, w.st.ModelLoadAPI = true, "", s, ""
	w.st.PS, w.psKey = []json.RawMessage{}, unsetKey // the next real answer counts as a change
	w.st.Rev++
	w.have = true
}

// Run polls the local Ollama at the interval until ctx ends.
func (w *OllamaWatcher) Run(ctx context.Context) {
	for {
		w.poll(ctx, time.Now())
		select {
		case <-ctx.Done():
			return
		case <-time.After(w.every):
		}
	}
}

// Snapshot: current state and whether a reportable one exists yet.
func (w *OllamaWatcher) Snapshot() (OllamaState, bool) {
	if w == nil {
		return OllamaState{}, false
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.st, w.have
}

// getJSON decodes the JSON answer of a GET on base (the upstream or the standby Ollama) into v.
func (w *OllamaWatcher) getJSON(ctx context.Context, base, path string, v any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+path, nil)
	if err != nil {
		return err
	}
	resp, err := w.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 200))
		return fmt.Errorf("%s: HTTP %d %s", path, resp.StatusCode, strings.TrimSpace(string(b)))
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 8<<20)).Decode(v); err != nil {
		return fmt.Errorf("%s: %w", path, err)
	}
	return nil
}

// get returns the `models` list from an Ollama response.
func (w *OllamaWatcher) get(ctx context.Context, base, path string) ([]json.RawMessage, error) {
	var v struct {
		Models []json.RawMessage `json:"models"`
	}
	if err := w.getJSON(ctx, base, path, &v); err != nil {
		return nil, err
	}
	if v.Models == nil {
		v.Models = []json.RawMessage{}
	}
	return v.Models, nil
}

// openAIModel is one entry of an OpenAI-compatible /v1/models answer. `status` and `meta.n_ctx` are extras some servers
// add (Strata: {"value": "loaded"} and the context length; llama-server in router mode: unloaded, loading, loaded,
// sleeping, downloading or incomplete for every model it knows); a plain OpenAI server leaves them out.
type openAIModel struct {
	ID     string `json:"id"`
	Status *struct {
		Value string `json:"value"`
	} `json:"status"`
	Meta struct {
		NCtx int `json:"n_ctx"`
	} `json:"meta"`
}

// openAIEntries turns the models of an OpenAI-compatible server into the Ollama-shaped tags/ps entries the router reads
// (poll.apply_ollama_state). Sizes stay 0 on purpose: the server's GPU memory is counted once, as this agent's child
// (children_vram_mib), and a size of 0 keeps the router's busy unload (/api/generate keep_alive 0) away from a server that
// has no such call. A model without a status counts as loaded, because the server answers for it.
func openAIEntries(models []openAIModel) (tags, ps []json.RawMessage) {
	tags, ps = []json.RawMessage{}, []json.RawMessage{}
	for _, m := range models {
		if m.ID == "" {
			continue
		}
		digest := "openai:" + m.ID
		t, _ := json.Marshal(map[string]any{"name": m.ID, "model": m.ID, "size": 0, "digest": digest,
			"details": map[string]any{"format": "openai"}})
		tags = append(tags, t)
		if m.Status != nil && m.Status.Value != "loaded" {
			continue
		}
		e := map[string]any{"name": m.ID, "model": m.ID, "size": 0, "size_vram": 0, "digest": digest}
		if m.Meta.NCtx > 0 {
			e["context_length"] = m.Meta.NCtx
		}
		p, _ := json.Marshal(e)
		ps = append(ps, p)
	}
	return tags, ps
}

// modelLoadAPI: the value of OllamaState.ModelLoadAPI for the models an upstream of kind api lists. A llama-server in
// router mode lists every model it knows with a status (unloaded, loading, loaded, sleeping, ...); in single-model mode
// it lists its one model without one. Only tunnel.upstream_api llama-server counts: another server that adds a status
// (Strata) has no /models/load, and the agent forwards it only for llama-server. "" = no single-model loading.
func modelLoadAPI(api string, models []openAIModel) string {
	if api != upstreamLlamaServer {
		return ""
	}
	n := 0
	for _, m := range models {
		if m.ID == "" {
			continue // openAIEntries skips it as well
		}
		if m.Status == nil {
			return ""
		}
		n++
	}
	if n == 0 {
		return "" // nothing listed: nothing says it is a router
	}
	return modelLoadLlamaServer
}

// fetch returns the loaded (ps) and, with needTags, the installed (tags) models, and for an OpenAI-compatible server
// whether it loads and unloads single models (modelLoadAPI). Such a server has one list for both (/v1/models): it serves
// what it has loaded.
func (w *OllamaWatcher) fetch(ctx context.Context, needTags bool) (ps, tags []json.RawMessage, loadAPI string, err error) {
	if openAICompatible(w.api) {
		var v struct {
			Data []openAIModel `json:"data"`
		}
		if err := w.getJSON(ctx, w.upstream, "/v1/models", &v); err != nil {
			return nil, nil, "", err
		}
		tags, ps = openAIEntries(v.Data)
		return ps, tags, modelLoadAPI(w.api, v.Data), nil
	}
	ps, tags, err = w.fetchOllama(ctx, w.upstream, needTags)
	return ps, tags, "", err
}

// fetchOllama: /api/ps and, with needTags, /api/tags of the Ollama at base.
func (w *OllamaWatcher) fetchOllama(ctx context.Context, base string, needTags bool) (ps, tags []json.RawMessage, err error) {
	ps, err = w.get(ctx, base, "/api/ps")
	if err == nil && needTags {
		tags, err = w.get(ctx, base, "/api/tags")
	}
	return ps, tags, err
}

// psKey: comparison key for /api/ps without `expires_at` - the timestamp shifts with every request, the Router
// doesn't need it, and otherwise a report would go out during every request.
func psKey(models []json.RawMessage) string {
	var b strings.Builder
	for _, m := range models {
		var e map[string]any
		if json.Unmarshal(m, &e) == nil {
			delete(e, "expires_at")
			k, _ := json.Marshal(e) // Map-Schluessel sortiert: stabil
			b.Write(k)
		} else {
			b.Write(m)
		}
		b.WriteByte('\n')
	}
	return b.String()
}

func rawKey(models []json.RawMessage) string {
	var b strings.Builder
	for _, m := range models {
		b.Write(m)
		b.WriteByte('\n')
	}
	return b.String()
}

// poll: one request; Revision increases only on a real change (models, reachability).
func (w *OllamaWatcher) poll(ctx context.Context, now time.Time) {
	w.mu.Lock()
	if w.held && w.fbOn { // the standby Ollama stands in: it is what there is to ask
		w.mu.Unlock()
		w.pollFallback(ctx, now)
		return
	}
	if w.held { // stopped on purpose (SetHeld): the state is already reported, there is nothing to ask
		w.mu.Unlock()
		return
	}
	// OpenAI-compatible: the one list carries both, so the installed models are taken on every poll.
	needTags := !w.haveTags || now.Sub(w.lastTags) >= w.tagsEvery || openAICompatible(w.api)
	w.mu.Unlock()
	ps, tags, loadAPI, err := w.fetch(ctx, needTags)
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.held { // held while the request ran: keep "held"
		return
	}
	if err != nil && now.Before(w.startEnd) {
		w.setUpstreamState(upstreamStarting) // a starting server does not answer yet; that is not "down"
		return
	}
	if err != nil {
		w.fails++
		if w.fails >= w.downAfter && (w.st.Up || !w.have) {
			w.st.Up, w.st.Error, w.st.ModelLoadAPI = false, err.Error(), ""
			w.st.Rev++
			w.have = true
			w.log.Warnf("ollama-watch: Ollama not answering (%v)", err)
		}
		return
	}
	w.fails = 0
	changed := !w.st.Up || !w.have || w.st.UpstreamState != ""
	w.st.UpstreamState, w.startEnd = "", time.Time{} // answering: neither held nor starting any more
	if k := psKey(ps); k != w.psKey {
		w.psKey, w.st.PS, changed = k, ps, true
	}
	if needTags {
		w.lastTags, w.haveTags = now, true
		if k := rawKey(tags); k != w.tagsKey {
			w.tagsKey, w.st.Tags, changed = k, tags, true
		}
	}
	if loadAPI != w.st.ModelLoadAPI { // e.g. the server restarted in another mode
		w.st.ModelLoadAPI, changed = loadAPI, true
	}
	if changed {
		if !w.st.Up && w.have {
			w.log.Infof("ollama-watch: Ollama answering again")
		}
		w.st.Up, w.st.Error = true, ""
		w.st.Rev++
		w.have = true
	}
}

// pollFallback: the upstream is held and the standby Ollama runs in its place. Its models are reported with state
// "held" and serving "ollama"; the held upstream's models stay in tags. A standby that does not answer is never
// reported as down: the node is still there, only without a stand-in (serving empty), as with a plain hold.
func (w *OllamaWatcher) pollFallback(ctx context.Context, now time.Time) {
	w.mu.Lock()
	base := w.fallback
	w.mu.Unlock()
	ps, tags, err := w.fetchOllama(ctx, base, true)
	w.mu.Lock()
	defer w.mu.Unlock()
	if !w.held || !w.fbOn || w.fallback != base { // released while the request ran
		return
	}
	if err != nil {
		if now.Before(w.fbEnd) {
			return // still starting
		}
		w.fbFails++
		if w.fbFails < w.downAfter {
			return
		}
		if w.st.Serving != "" {
			w.st.Serving, w.st.Tags, w.st.PS = "", w.heldTags, []json.RawMessage{}
			w.fbPSKey, w.fbTagsKey = unsetKey, unsetKey
			w.st.Rev++
		}
		if w.fbFails == w.downAfter {
			w.log.Warnf("ollama-watch: standby Ollama not answering (%v); node held without a stand-in", err)
		}
		return
	}
	w.fbFails = 0
	changed := w.st.Serving != servingOllama
	if k := psKey(ps); k != w.fbPSKey {
		w.fbPSKey, w.st.PS, changed = k, ps, true
	}
	if k := rawKey(tags); k != w.fbTagsKey {
		w.fbTagsKey, changed = k, true
	}
	if !changed {
		return
	}
	if w.st.Serving != servingOllama {
		w.log.Infof("ollama-watch: standby Ollama answering in place of the held upstream")
	}
	w.st.Tags = append(append([]json.RawMessage{}, tags...), w.heldTags...)
	w.st.Up, w.st.Error, w.st.UpstreamState, w.st.Serving = true, "", upstreamHeld, servingOllama
	w.st.ModelLoadAPI = "" // the standby is an Ollama: no /models/load there
	w.st.Rev++
	w.have = true
}
