package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/pem"
	"fmt"
	"math/big"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// OllamaProxy is the TLS front-end for the local Ollama (which does not support TLS itself).
// The router speaks https://<node>:11443 with a pinned certificate (SHA-256, reported via Heartbeat) and
// router token; without a token, it returns 401. This restricts GPU access to the router only, not the LAN. Like the tunnel
// it forwards only the passthrough allowlist (passthrough.go); anything else gets 403 (agent 0.44.1, ADR-0190).
type OllamaProxy struct {
	cfg   ProxyCfg
	token string
	log   *Logger
	cert  tls.Certificate
	fp    string // SHA-256 hex of the DER certificate

	mu       sync.Mutex
	requests int
	lastErr  string
}

func newOllamaProxy(cfg ProxyCfg, token, node string, log *Logger) (*OllamaProxy, error) {
	cert, fp, created, err := loadOrCreateCert(cfg.CertDir, node)
	if err != nil {
		return nil, fmt.Errorf("ollama-proxy certificate: %w", err)
	}
	if created {
		log.Infof("ollama-proxy: new certificate created in %s", cfg.CertDir)
	}
	return &OllamaProxy{cfg: cfg, token: token, log: log, cert: cert, fp: fp}, nil
}

// loadOrCreateCert loads ollama-proxy.crt/.key or generates a self-signed ECDSA-P256 certificate (10 years).
// No CA: the router pins the fingerprint reported by the agent in the Heartbeat.
func loadOrCreateCert(dir, node string) (tls.Certificate, string, bool, error) {
	crt, key := filepath.Join(dir, "ollama-proxy.crt"), filepath.Join(dir, "ollama-proxy.key")
	if _, err := os.Stat(crt); err == nil {
		c, err := tls.LoadX509KeyPair(crt, key)
		if err != nil {
			return tls.Certificate{}, "", false, err
		}
		sum := sha256.Sum256(c.Certificate[0])
		return c, hex.EncodeToString(sum[:]), false, nil
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return tls.Certificate{}, "", false, err
	}
	priv, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	serial, _ := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 127))
	tmpl := &x509.Certificate{
		SerialNumber:          serial,
		Subject:               pkix.Name{CommonName: node, Organization: []string{"skirnir-agent"}},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().AddDate(10, 0, 0),
		KeyUsage:              x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true,
		DNSNames:              []string{node, "localhost"},
		IPAddresses:           []net.IP{net.ParseIP("127.0.0.1")},
	}
	if addrs, err := net.InterfaceAddrs(); err == nil {
		for _, a := range addrs {
			if ipn, ok := a.(*net.IPNet); ok && ipn.IP.To4() != nil && !ipn.IP.IsLoopback() {
				tmpl.IPAddresses = append(tmpl.IPAddresses, ipn.IP)
			}
		}
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &priv.PublicKey, priv)
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	keyDER, err := x509.MarshalECPrivateKey(priv)
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER})
	if err := os.WriteFile(crt, certPEM, 0o644); err != nil {
		return tls.Certificate{}, "", false, err
	}
	if err := os.WriteFile(key, keyPEM, 0o600); err != nil {
		return tls.Certificate{}, "", false, err
	}
	c, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return tls.Certificate{}, "", false, err
	}
	sum := sha256.Sum256(der)
	return c, hex.EncodeToString(sum[:]), true, nil
}

func (p *OllamaProxy) Run(ctx context.Context) {
	up, err := url.Parse(p.cfg.Upstream)
	if err != nil {
		p.log.Errorf("ollama-proxy: upstream %q: %v", p.cfg.Upstream, err)
		return
	}
	srv := p.server(p.handler(up))
	go func() {
		<-ctx.Done()
		c, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		srv.Shutdown(c)
	}()
	p.log.Infof("ollama-proxy: https://%s -> %s, certificate sha256:%s, token required=%v", p.cfg.Listen, p.cfg.Upstream, p.fp[:16], p.cfg.requireToken())
	if err := srv.ListenAndServeTLS("", ""); err != nil && err != http.ErrServerClosed {
		p.log.Errorf("ollama-proxy: %v", err)
	}
}

// proxyIdleTimeout: how long the proxy keeps an idle keep-alive connection open.
const proxyIdleTimeout = 2 * time.Minute

// server: the TLS server of the proxy. ReadHeaderTimeout bounds a slow request head and IdleTimeout an idle keep-alive
// connection. No ReadTimeout and no WriteTimeout: both run for the whole request from its head on, so they would cut a
// streamed answer that takes longer (model loading alone can take minutes), and net/http cancels the request when the read
// deadline passes while the answer still streams.
func (p *OllamaProxy) server(h http.Handler) *http.Server {
	return &http.Server{
		Addr:              p.cfg.Listen,
		Handler:           h,
		TLSConfig:         &tls.Config{Certificates: []tls.Certificate{p.cert}, MinVersion: tls.VersionTLS12},
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       proxyIdleTimeout,
	}
}

// handler: token check, then the tunnel's passthrough allowlist (ADR-0073, ADR-0190), then Ollama. The proxy forwards the
// same inference, listing and version paths as the tunnel and nothing else, so model management (/api/pull, /api/delete,
// /api/create, /api/push, blobs) is refused with 403 here too. The tunnel's routes (tunnel.routes) do not apply: they lead
// to other local services, and the proxy only fronts Ollama.
func (p *OllamaProxy) handler(up *url.URL) http.Handler {
	rp := httputil.NewSingleHostReverseProxy(up)
	rp.FlushInterval = -1 // Ollama streamt ndjson: jeden Chunk sofort weiterreichen
	rp.Transport = &http.Transport{
		DialContext:           (&net.Dialer{Timeout: 5 * time.Second}).DialContext,
		ResponseHeaderTimeout: 0, // Model loading can take minutes
		IdleConnTimeout:       90 * time.Second,
		MaxIdleConns:          32,
	}
	director := rp.Director
	rp.Director = func(r *http.Request) {
		director(r)
		r.Host = up.Host
		r.Header.Del("X-Router-Token")
	}
	rp.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		p.mu.Lock()
		p.lastErr = err.Error()
		p.mu.Unlock()
		p.log.Warnf("ollama-proxy: %s %s: %v", r.Method, r.URL.Path, err)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadGateway)
		fmt.Fprintf(w, `{"error":"ollama upstream: %s"}`, err.Error())
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if p.cfg.requireToken() && !p.tokenMatches(r.Header.Get("X-Router-Token")) {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusUnauthorized)
			w.Write([]byte(`{"error":"unauthorized"}`))
			return
		}
		// EscapedPath is the path the proxy sends on; compared exactly like the tunnel's, so "/api/%70ull" is refused too.
		// The proxy fronts Ollama, so it checks Ollama's list: llama-server's model calls (ADR-0187) never pass it.
		if path := r.URL.EscapedPath(); !passthroughAllows(upstreamOllama, r.Method, path) {
			p.log.PeerWarnf("proxy_path_refused", "ollama-proxy: %q %q refused - not an inference path the agent forwards (ADR-0073)", peerText(r.Method), peerText(path))
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusForbidden)
			w.Write([]byte(`{"error":{"reason":"` + refusalPathNotAllowed + `"}}`))
			return
		}
		p.mu.Lock()
		p.requests++
		p.mu.Unlock()
		rp.ServeHTTP(w, r)
	})
}

// tokenMatches compares the router token in constant time. An empty configured token matches nothing: refuse everything,
// never let everything through.
func (p *OllamaProxy) tokenMatches(got string) bool {
	return p.token != "" && subtle.ConstantTimeCompare([]byte(got), []byte(p.token)) == 1
}

type ProxyStatus struct {
	Listen      string `json:"listen"`
	Upstream    string `json:"upstream"`
	Fingerprint string `json:"tls_sha256"`
	Requests    int    `json:"requests"`
	LastError   string `json:"last_error,omitempty"`
}

func (p *OllamaProxy) Status() ProxyStatus {
	p.mu.Lock()
	defer p.mu.Unlock()
	return ProxyStatus{Listen: p.cfg.Listen, Upstream: p.cfg.Upstream, Fingerprint: p.fp, Requests: p.requests, LastError: p.lastErr}
}
