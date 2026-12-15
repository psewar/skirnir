package main

import (
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"net"
	"os"
)

// Key exchange of the agent's links to the router (ADR-0207, ADR-0208): router.key_exchange.
const (
	keyExchangePreferred = "hybrid_preferred" // Go's default: hybrid post-quantum first, classical fallback (the default)
	keyExchangeRequired  = "hybrid_required"  // hybrid groups only: a router without ML-KEM fails the handshake
)

// hybridGroups: the hybrid post-quantum key exchanges Go's TLS implements, each a classical ECDH share combined with
// ML-KEM, so the session key stays secret as long as either part holds. Go negotiates them in TLS 1.3 only.
var hybridGroups = []tls.CurveID{tls.X25519MLKEM768, tls.SecP256r1MLKEM768, tls.SecP384r1MLKEM1024}

// postQuantum: the key exchanges that include ML-KEM (Go 1.27 also implements pure MLKEM1024, never offered here).
func postQuantum(c tls.CurveID) bool {
	switch c {
	case tls.X25519MLKEM768, tls.SecP256r1MLKEM768, tls.SecP384r1MLKEM1024, tls.MLKEM1024:
		return true
	}
	return false
}

func validKeyExchange(v string) bool {
	return v == "" || v == keyExchangePreferred || v == keyExchangeRequired
}

// routerTLSConfig: TLS settings for the agent's connections to the router (tunnel, update downloads) - ADR-0070,
// ADR-0208. Without router.ca_file and with the default key exchange nil: Go's defaults, which offer X25519MLKEM768 first
// and fall back to classical groups for a router without ML-KEM, with the operating system's trust store, as before.
// router.ca_file adds the certificates in that PEM file to the system roots, for a router whose certificate comes from a
// private CA (a homelab without a public DNS name); hostname verification stays on. An unreadable file or one without a
// certificate is an error, so `check-config` and the start refuse it instead of silently falling back to the system roots.
// keyExchange hybrid_required offers only the hybrid groups and therefore TLS 1.3 only: the tunnel to a router (or a
// reverse proxy in front of it) without ML-KEM is refused in the handshake instead of carrying prompts and answers under
// a key exchange a future quantum computer could break.
func routerTLSConfig(caFile, keyExchange string) (*tls.Config, error) {
	if !validKeyExchange(keyExchange) {
		return nil, fmt.Errorf("router.key_exchange: %q is not %s or %s", keyExchange, keyExchangePreferred, keyExchangeRequired)
	}
	if caFile == "" && keyExchange != keyExchangeRequired {
		return nil, nil
	}
	cfg := &tls.Config{MinVersion: tls.VersionTLS12}
	if caFile != "" {
		pemData, err := os.ReadFile(caFile)
		if err != nil {
			return nil, fmt.Errorf("router.ca_file: %w", err)
		}
		pool, err := x509.SystemCertPool()
		if err != nil || pool == nil { // no system store on this platform: only the operator's CA
			pool = x509.NewCertPool()
		}
		if !pool.AppendCertsFromPEM(pemData) {
			return nil, fmt.Errorf("router.ca_file %s: no PEM certificate found", caFile)
		}
		cfg.RootCAs = pool
	}
	if keyExchange == keyExchangeRequired {
		cfg.MinVersion = tls.VersionTLS13
		cfg.CurvePreferences = hybridGroups
	}
	return cfg, nil
}

// Values of facts.tunnel_key_exchange besides a group name (ADR-0209).
const (
	keyExchangeNoTLS = "none" // a plain ws:// tunnel (router.allow_plain_http)
	keyExchangeRSA   = "rsa"  // a legacy RSA key exchange (TLS 1.2): Go reports no group for it
)

// keyExchangeOf names the key exchange the tunnel's connection negotiated, as the agent reports it to the router
// (facts.tunnel_key_exchange, ADR-0209): Go's name of the group (X25519MLKEM768, X25519, CurveP384, ...), "none" for a
// connection without TLS. The agent knows it from its own handshake, so the router learns it whatever Python it runs on
// and also when a reverse proxy terminates the TLS.
func keyExchangeOf(conn net.Conn) string {
	tc, ok := conn.(*tls.Conn)
	if !ok {
		return keyExchangeNoTLS
	}
	id := tc.ConnectionState().CurveID
	if id == 0 {
		return keyExchangeRSA
	}
	return id.String()
}
