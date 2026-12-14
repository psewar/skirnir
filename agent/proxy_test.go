package main

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

// Agent 0.44.1 (ADR-0190, ADR-0073, TM-14): the TLS proxy in front of Ollama forwards the tunnel's passthrough allowlist
// and nothing else, and compares the router token in constant time.

func testProxy(t *testing.T, tok string) (*OllamaProxy, *countingServer, string) {
	t.Helper()
	ollama := &countingServer{reply: `{"ok":true}`}
	osrv := httptest.NewServer(ollama)
	t.Cleanup(osrv.Close)
	up, err := url.Parse(osrv.URL)
	if err != nil {
		t.Fatal(err)
	}
	p := &OllamaProxy{cfg: ProxyCfg{Upstream: osrv.URL}, token: tok, log: quietLogger()}
	psrv := httptest.NewServer(p.handler(up))
	t.Cleanup(psrv.Close)
	return p, ollama, psrv.URL
}

func proxyCall(t *testing.T, base, method, path, tok string) (int, string) {
	t.Helper()
	req, err := http.NewRequest(method, base+path, strings.NewReader(`{"name":"x"}`))
	if err != nil {
		t.Fatal(err)
	}
	if tok != "" {
		req.Header.Set("X-Router-Token", tok)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

func TestProxyForwardsOnlyThePassthroughAllowlist(t *testing.T) {
	const routerToken = "synthetic-router-token-0123456789"
	_, ollama, base := testProxy(t, routerToken)
	n := 0
	for path, methods := range passthroughAllowed {
		for _, m := range methods {
			st, body := proxyCall(t, base, m, path+"?keep=1", routerToken)
			n++
			if st != http.StatusOK || body != ollama.reply || len(ollama.calls()) != n {
				t.Fatalf("%s %s: %d %q, upstream calls %d", m, path, st, body, len(ollama.calls()))
			}
		}
	}
	refused := [][2]string{
		{"POST", "/api/pull"}, {"DELETE", "/api/delete"}, {"POST", "/api/delete"}, {"POST", "/api/create"}, {"POST", "/api/push"},
		{"POST", "/api/copy"}, {"POST", "/api/blobs/sha256:00"}, {"HEAD", "/api/blobs/sha256:00"}, {"DELETE", "/api/chat"},
		{"DELETE", "/api/tags"}, {"GET", "/api/chat"}, {"POST", "/api/chat/../pull"}, {"POST", "/API/PULL"},
		{"POST", "/api/%70ull"}, {"POST", "/api/%63hat"}, {"POST", "/api/chat/"}, {"GET", "/"}, {"POST", "/v1/responses"},
		{"POST", "/models/load"}, {"POST", "/models/unload"}, {"POST", "/models"}, {"DELETE", "/models"},
	}
	for _, r := range refused {
		st, body := proxyCall(t, base, r[0], r[1], routerToken)
		if st != http.StatusForbidden || (r[0] != "HEAD" && !strings.Contains(body, "path_not_allowed_on_node")) {
			t.Fatalf("%s %s: %d %q, want 403 path_not_allowed_on_node", r[0], r[1], st, body)
		}
	}
	if len(ollama.calls()) != n {
		t.Fatalf("a refused request reached Ollama: %v", ollama.calls()[n:])
	}
}

func TestProxyRefusesAWrongOrMissingToken(t *testing.T) {
	const routerToken = "synthetic-router-token-0123456789"
	p, ollama, base := testProxy(t, routerToken)
	for _, got := range []string{"", "wrong", routerToken[:len(routerToken)-1], routerToken + "x", strings.ToUpper(routerToken)} {
		if st, _ := proxyCall(t, base, "POST", "/api/chat", got); st != http.StatusUnauthorized {
			t.Fatalf("token %q: %d, want 401", got, st)
		}
	}
	if len(ollama.calls()) != 0 {
		t.Fatalf("a request without the token reached Ollama: %v", ollama.calls())
	}
	if st, _ := proxyCall(t, base, "POST", "/api/chat", routerToken); st != http.StatusOK {
		t.Fatalf("right token: %d", st)
	}
	// an empty configured token matches nothing, not even an empty header
	p.token = ""
	if p.tokenMatches("") || p.tokenMatches("x") {
		t.Fatal("an empty configured token must match nothing")
	}
	// The comparison takes constant time, which no answer shows: proxy.go compares the token only through
	// subtle.ConstantTimeCompare, never with == or != against another value.
	f, err := parser.ParseFile(token.NewFileSet(), "proxy.go", nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	constantTime := false
	ast.Inspect(f, func(n ast.Node) bool {
		switch x := n.(type) {
		case *ast.CallExpr:
			if sel, ok := x.Fun.(*ast.SelectorExpr); ok && sel.Sel.Name == "ConstantTimeCompare" {
				constantTime = true
			}
		case *ast.BinaryExpr:
			if x.Op.String() != "==" && x.Op.String() != "!=" {
				return true
			}
			for _, side := range [][2]ast.Expr{{x.X, x.Y}, {x.Y, x.X}} {
				sel, ok := side[0].(*ast.SelectorExpr)
				lit, empty := side[1].(*ast.BasicLit)
				if ok && sel.Sel.Name == "token" && !(empty && lit.Value == `""`) {
					t.Errorf("proxy.go compares the token with %s (not constant time)", x.Op)
				}
			}
		}
		return true
	})
	if !constantTime {
		t.Error("proxy.go does not compare the token with subtle.ConstantTimeCompare")
	}
}

func TestProxyServerClosesIdleConnections(t *testing.T) {
	srv := (&OllamaProxy{cfg: ProxyCfg{Listen: "127.0.0.1:0"}}).server(http.NotFoundHandler())
	if srv.IdleTimeout <= 0 || srv.ReadHeaderTimeout <= 0 {
		t.Fatalf("idle %v, read header %v", srv.IdleTimeout, srv.ReadHeaderTimeout)
	}
	if srv.ReadTimeout != 0 || srv.WriteTimeout != 0 {
		t.Fatalf("read %v / write %v would cut streamed answers", srv.ReadTimeout, srv.WriteTimeout)
	}
}
