package main

import (
	"encoding/json"
	"net/http"
	"strings"

	"github.com/gorilla/websocket"
)

// passthroughAllowed: the paths and methods the router sends through the tunnel to the node's upstream (Ollama or an
// OpenAI-compatible server) - inference, model listing and versions (ADR-0073, TM-14). Everything else, above all model
// management (/api/pull, /api/push, /api/create, /api/copy, /api/delete), blob uploads (/api/blobs/...) and paths a later
// Ollama adds, is answered 403 by the agent without reaching the upstream. The router already refuses these paths for its
// clients (FORBIDDEN_PATHS); this is the node's own check, so a compromised router cannot use them against an Ollama that
// runs with the agent's service rights. Configured routes (routes:) are checked before and are not affected. A
// llama-server upstream adds passthroughLlamaServer (below).
var passthroughAllowed = map[string][]string{
	"/api/chat":            {http.MethodPost},
	"/api/generate":        {http.MethodPost},
	"/api/embed":           {http.MethodPost},
	"/api/embeddings":      {http.MethodPost},
	"/api/show":            {http.MethodPost},
	"/api/tags":            {http.MethodGet},
	"/api/ps":              {http.MethodGet},
	"/api/version":         {http.MethodGet},
	"/v1/chat/completions": {http.MethodPost},
	"/v1/embeddings":       {http.MethodPost},
	"/v1/models":           {http.MethodGet},
}

// passthroughLlamaServer (agent 0.44.0, ADR-0187): what the agent additionally forwards when tunnel.upstream_api is
// llama-server. In router mode llama-server loads and unloads single models on these two calls ({"model": id}), so the
// router can free the card model by model when the node turns busy instead of stopping the whole server. Only POST and
// only these two paths: POST /models downloads a model and DELETE /models deletes one, so /models itself, with any
// method, stays refused like Ollama's model management. Not for ollama or openai, whose servers have no such call.
var passthroughLlamaServer = map[string][]string{
	"/models/load":   {http.MethodPost},
	"/models/unload": {http.MethodPost},
}

// passthroughAllows compares the path without query exactly (no prefix, no case folding, no cleaning), so "/api/chat/../pull"
// or "/API/PULL" are refused as well. api is tunnel.upstream_api: only llama-server adds passthroughLlamaServer. The query
// is not compared: llama-server's /models/unload?wait=1 answers once the model's process has exited.
func passthroughAllows(api, method, path string) bool {
	if i := strings.IndexAny(path, "?#"); i >= 0 {
		path = path[:i]
	}
	if methodListed(passthroughAllowed[path], method) {
		return true
	}
	return api == upstreamLlamaServer && methodListed(passthroughLlamaServer[path], method)
}

func methodListed(methods []string, method string) bool {
	for _, m := range methods {
		if m == method {
			return true
		}
	}
	return false
}

// Reasons of the agent's own refusals (docs/protocol/node-refusal.schema.json). protocol_conformance_test.go compares
// refusalReasons with the schema's list.
const (
	refusalPathNotAllowed   = "path_not_allowed_on_node" // 403: not on the passthrough allowlist (ADR-0073)
	refusalMethodNotAllowed = "method_not_allowed"       // 405 with Allow: a configured route, another method
	refusalRequestLimit     = "request_limit_on_node"    // 503: the tunnel's request limit is reached (ADR-0191)
)

var refusalReasons = []string{refusalPathNotAllowed, refusalMethodNotAllowed, refusalRequestLimit}

// pathNotAllowed answers a refused passthrough request with 403 and the reason, like methodNotAllowed for routes.
func (t *Tunnel) pathNotAllowed(conn *websocket.Conn, sid uint32, method, path string) {
	if i := strings.IndexAny(path, "?#"); i >= 0 {
		path = path[:i]
	}
	t.log.PeerWarnf("path_refused", "tunnel: %q %q refused - not an inference path the agent forwards (ADR-0073)", peerText(method), peerText(path))
	t.refuse(conn, sid, http.StatusForbidden, refusalPathNotAllowed, nil)
}

// refuse answers a request stream itself, without asking the upstream: a RESP with the status (and headers), one DATA
// frame with {"error":{"reason":...}} and END (docs/protocol.md, "Request streams").
func (t *Tunnel) refuse(conn *websocket.Conn, sid uint32, status int, reason string, headers map[string]string) {
	h := map[string]string{"Content-Type": "application/json"}
	for k, v := range headers {
		h[k] = v
	}
	hb, _ := json.Marshal(map[string]any{"status": status, "headers": h})
	if t.write(conn, tunResp, sid, hb) != nil {
		return
	}
	b, _ := json.Marshal(map[string]any{"error": map[string]string{"reason": reason}})
	if t.write(conn, tunData, sid, b) != nil {
		return
	}
	_ = t.write(conn, tunEnd, sid, nil)
}
