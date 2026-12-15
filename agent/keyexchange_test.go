package main

import (
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

// ADR-0207/0208/0209: the agent's links to the router prefer a hybrid post-quantum key exchange and fall back to a
// classical one; router.key_exchange hybrid_required refuses a router without ML-KEM; the tunnel's key exchange is
// reported to the router as facts.tunnel_key_exchange.

var classicalOnly = []tls.CurveID{tls.X25519, tls.CurveP256, tls.CurveP384}

// keyExchangeRouter: a TLS router stand-in whose key exchange groups are `groups` (nil = Go's default, which has the
// hybrid groups). It answers the tunnel's login with `status`, sends each hello it reads to the channel, and records the
// group the server side negotiated.
func keyExchangeRouter(t *testing.T, groups []tls.CurveID) (srv *httptest.Server, hellos <-chan []byte, negotiated <-chan tls.CurveID) {
	t.Helper()
	hello := make(chan []byte, 1)
	curve := make(chan tls.CurveID, 4)
	up := websocket.Upgrader{}
	srv = httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS != nil {
			curve <- r.TLS.CurveID
		}
		c, err := up.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer c.Close()
		_ = c.WriteJSON(map[string]any{"t": "challenge", "nonce": base64.StdEncoding.EncodeToString(make([]byte, 32)), "router": "test"})
		_ = c.SetReadDeadline(time.Now().Add(5 * time.Second))
		mt, data, err := c.ReadMessage()
		if err != nil || mt != websocket.TextMessage {
			return
		}
		hello <- data
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "revoked", "node": "synthetic-node", "message": "test"})
		_, _, _ = c.ReadMessage()
	}))
	srv.TLS = &tls.Config{CurvePreferences: groups}
	srv.StartTLS()
	t.Cleanup(srv.Close)
	return srv, hello, curve
}

func wssURL(srv *httptest.Server) string {
	return strings.Replace(srv.URL, "https://", "wss://", 1) + "/v1/tunnel"
}

func TestRouterTLSConfigKeyExchangeModes(t *testing.T) {
	if _, err := routerTLSConfig("", "hybrid_only"); err == nil || !strings.Contains(err.Error(), "router.key_exchange") {
		t.Fatalf("an unknown key exchange must be refused, got %v", err)
	}
	for _, mode := range []string{"", keyExchangePreferred} {
		if cfg, err := routerTLSConfig("", mode); cfg != nil || err != nil {
			t.Fatalf("%q without ca_file must keep Go's defaults (nil), got %v %v", mode, cfg, err)
		}
	}
	cfg, err := routerTLSConfig("", keyExchangeRequired)
	if err != nil || cfg == nil {
		t.Fatalf("hybrid_required: %v %v", cfg, err)
	}
	if cfg.MinVersion != tls.VersionTLS13 || !slices.Equal(cfg.CurvePreferences, hybridGroups) || cfg.RootCAs != nil {
		t.Fatalf("hybrid_required must offer the hybrid groups only, TLS 1.3, system roots: %+v", cfg)
	}
	for _, c := range cfg.CurvePreferences {
		if !postQuantum(c) {
			t.Fatalf("hybrid_required offers the classical group %v", c)
		}
	}
	srv, _, _ := keyExchangeRouter(t, nil)
	cfg, err = routerTLSConfig(writeServerCA(t, srv), keyExchangeRequired)
	if err != nil || cfg.RootCAs == nil || !slices.Equal(cfg.CurvePreferences, hybridGroups) {
		t.Fatalf("ca_file and hybrid_required must combine: %+v %v", cfg, err)
	}
	if err := (&Config{Node: "n", Router: RouterCfg{URL: "https://router.example.net:11435", KeyExchange: "pq"}}).validate(); err == nil ||
		!strings.Contains(err.Error(), "router.key_exchange") {
		t.Fatalf("validate must refuse an unknown router.key_exchange, got %v", err)
	}
	path := filepath.Join(t.TempDir(), "config.yaml")
	plain := "node: example-node\nrouter:\n  url: http://127.0.0.1:11435\n  allow_plain_http: router on loopback for a local test\n"
	_ = os.WriteFile(path, []byte(plain), 0o600)
	if _, err := loadConfig(path); err != nil {
		t.Fatalf("a stated plain-http router with the default key exchange stays accepted: %v", err)
	}
	_ = os.WriteFile(path, []byte(plain+"  key_exchange: hybrid_required\n"), 0o600)
	if _, err := loadConfig(path); err == nil || !strings.Contains(err.Error(), "https://") {
		t.Fatalf("hybrid_required over plain http has no key exchange at all and must be refused, got %v", err)
	}
}

// dialKeyExchange dials the router stand-in the way the tunnel does and returns what each side negotiated.
func dialKeyExchange(t *testing.T, srv *httptest.Server, negotiated <-chan tls.CurveID, mode string) (string, tls.CurveID, error) {
	t.Helper()
	cfg, err := routerTLSConfig(writeServerCA(t, srv), mode)
	if err != nil {
		t.Fatal(err)
	}
	conn, _, err := (&websocket.Dialer{TLSClientConfig: cfg, HandshakeTimeout: 5 * time.Second}).Dial(wssURL(srv), nil)
	if err != nil {
		return "", 0, err
	}
	defer conn.Close()
	return keyExchangeOf(conn.NetConn()), <-negotiated, nil
}

func TestTunnelPrefersHybridKeyExchange(t *testing.T) {
	srv, _, negotiated := keyExchangeRouter(t, nil)
	for _, mode := range []string{keyExchangePreferred, keyExchangeRequired} {
		agent, router, err := dialKeyExchange(t, srv, negotiated, mode)
		if err != nil {
			t.Fatalf("%s against a router with ML-KEM: %v", mode, err)
		}
		if agent != tls.X25519MLKEM768.String() || router != tls.X25519MLKEM768 {
			t.Fatalf("%s: agent saw %s, router %v; want %v on both sides", mode, agent, router, tls.X25519MLKEM768)
		}
	}
}

func TestTunnelFallsBackToClassicalKeyExchangeByDefault(t *testing.T) {
	srv, _, negotiated := keyExchangeRouter(t, classicalOnly)
	agent, router, err := dialKeyExchange(t, srv, negotiated, keyExchangePreferred)
	if err != nil {
		t.Fatalf("hybrid_preferred must still reach a router without ML-KEM: %v", err)
	}
	if postQuantum(router) || agent != router.String() {
		t.Fatalf("fallback: agent saw %s, router %v; want the same classical group", agent, router)
	}
}

func TestTunnelRequiredRefusesClassicalRouter(t *testing.T) {
	srv, hellos, negotiated := keyExchangeRouter(t, classicalOnly)
	_, _, err := dialKeyExchange(t, srv, negotiated, keyExchangeRequired)
	if err == nil {
		t.Fatal("hybrid_required must refuse a router without a hybrid group")
	}
	// the refusal happens in the handshake: nothing of the login (signed hello, facts) reaches that router
	select {
	case h := <-hellos:
		t.Fatalf("a hello reached the refused router: %s", h)
	default:
	}
}

func TestTunnelHelloReportsKeyExchange(t *testing.T) {
	s := loadProtocolSchemas(t)
	for _, tc := range []struct {
		groups []tls.CurveID
		want   string
	}{{nil, tls.X25519MLKEM768.String()}, {[]tls.CurveID{tls.X25519}, tls.X25519.String()}} {
		srv, hellos, _ := keyExchangeRouter(t, tc.groups)
		tun := loginTunnel(t, srv.URL, Facts{Hostname: "SYNTHETIC", OS: "linux", Arch: "amd64", AgentVersion: version})
		cfg, err := routerTLSConfig(writeServerCA(t, srv), "")
		if err != nil {
			t.Fatal(err)
		}
		tun.tls = cfg
		if _, err := tun.session(t.Context()); err == nil {
			t.Fatal("a revoked login must end the session")
		}
		raw := <-hellos
		var hello struct {
			Facts map[string]any `json:"facts"`
		}
		if err := json.Unmarshal(raw, &hello); err != nil {
			t.Fatal(err)
		}
		if got := hello.Facts["tunnel_key_exchange"]; got != tc.want {
			t.Fatalf("facts.tunnel_key_exchange = %v, want %s", got, tc.want)
		}
		var v any
		_ = json.Unmarshal(raw, &v)
		if errs := s.validate("hello.schema.json", s.root("hello.schema.json"), v, "$"); len(errs) > 0 {
			t.Fatalf("hello with tunnel_key_exchange does not conform: %v", errs)
		}
	}
}

func TestKeyExchangeOfPlainConnection(t *testing.T) {
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	if got := keyExchangeOf(a); got != keyExchangeNoTLS {
		t.Fatalf("a connection without TLS must be reported as %q, got %q", keyExchangeNoTLS, got)
	}
}
