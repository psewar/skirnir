package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

// Tunnel: the agent establishes and maintains an outgoing WebSocket connection to the router. The router sends
// its Ollama calls as streams back through this connection; the agent executes them against local Ollama.
// This means a node needs no inbound firewall rule, no own certificate, and no static IP.
//
// Anmeldung (Textrahmen, JSON):
//
//	Router->Agent {"t":"challenge","nonce":base64}
//	Agent->Router {"t":"hello","node":..,"pubkey":base64,"sig":base64(sign(nonce|node|pubkey)),"facts":{...}}
//	Router->Agent {"t":"status","state":"pending|approved|revoked","node":..,"config":{...}}   (later also "config")
//
// Data frame (binary): type(1) | stream_id(4, big endian) | payload
//
//	REQ    Router->Agent  JSON {method,path,headers} + "\n" + Body
//	RESP   Agent->Router  JSON {status,headers}
//	DATA   Agent->Router  Response bytes (streamed, one frame per chunk)
//	END    Agent->Router  Response complete
//	ERR    Agent->Router  Text (Upstream error)
//	CANCEL Router->Agent  Abort request
//	OLLAMA Agent->Router  Ollama state (JSON OllamaState, stream 0): on every change and at least every 30 s (0.14.0)
//	HB     Agent->Router  Heartbeat (JSON, stream 0)
//	HBACK  Router->Agent  Heartbeat response (JSON {state,busy_reason}, stream 0)
const (
	tunReq    byte = 1
	tunResp   byte = 2
	tunData   byte = 3
	tunEnd    byte = 4
	tunErr    byte = 5
	tunCancel byte = 6
	tunHB     byte = 7
	tunHBAck  byte = 8
	tunOllama byte = 9
	tunPower  byte = 10 // Agent -> Router: sleep/wake-up (power.go, 0.24.0); routers before 0.14.0 ignore it
)

// ollamaResync: how often the Ollama state is sent fully even without changes (Router keeps it fresh for 45 s).
const ollamaResync = 30 * time.Second

// tunnelMaxRequests and tunnelMaxHeldBytes (agent 0.44.2, ADR-0191, TM-14): every REQ frame used to start its own
// goroutine, holding the whole frame (up to the 64 MiB read limit) until the upstream answered, so a router could make the
// node hold any number of requests and any amount of memory. The agent now carries at most tunnelMaxRequests requests at a
// time whose frames hold at most tunnelMaxHeldBytes together; another REQ gets 503 request_limit_on_node, which the
// router treats like any 5xx before the first byte: the next candidate. Both lie far above what the router's admission
// sends a node (max_inflight, default 2) plus its polls; docs/protocol/index.json lists them.
const (
	tunnelMaxRequests   = 128
	tunnelMaxHeldBytes  = 256 << 20
	tunnelMaxFrameBytes = 64 << 20 // read limit of one frame: a request body travels in one REQ frame
)

type Tunnel struct {
	url            string
	tls            *tls.Config // router.ca_file (ADR-0070); nil = system trust store
	upstream       string
	upstreamAPI    string // tunnel.upstream_api: llama-server widens the passthrough allowlist (passthrough.go, ADR-0187)
	log            *Logger
	http           *http.Client
	id             *Identity
	facts          func(context.Context) Facts
	hb             *Heartbeat
	onStatus       func(state, node string, p *Provision)
	onUpdate       func(UpdateOrder)       // Task {"t":"update"} from Router
	onOllamaUpdate func(OllamaUpdateOrder) // Task {"t":"ollama-update"} from Router (0.12.0)
	onOllamaSwap   func(version string)    // Release {"t":"ollama-swap"} from Router (0.15.0)
	onUpstream     func(hold bool)         // {"t":"upstream-hold"} / {"t":"upstream-release"} from Router (0.22.0, upstream_hold.go)
	ollama         *OllamaWatcher          // lokaler Ollama-Zustand, geht als Rahmen OLLAMA raus (0.14.0); nil = Router pollt
	ollamaKick     chan struct{}           // send fully immediately (Release: Router discards the frame beforehand)
	routes         *Routes                 // tunnel.routes: Paths for other local services (routes.go); nil = everything to upstream
	upSwitch       *upstreamSwitch         // tunnel.upstream_fallback: upstream or standby Ollama (upstream_hold.go, 0.23.0); nil = upstream

	mu        sync.Mutex
	conn      *websocket.Conn
	connected bool
	state     string // connecting | pending | approved | revoked
	nodeName  string
	since     time.Time
	requests  int
	lastErr   string
	hbEvery   time.Duration
	lastPower *PowerEvent // latest sleep/wake-up, repeated at the start of each session (power.go)

	wmu     sync.Mutex // gorilla allows only one writer at a time
	smu     sync.Mutex
	streams map[uint32]context.CancelFunc

	// Request limit (ADR-0191), under smu: requests carried, bytes their frames hold, requests refused at the limit.
	maxRequests  int
	maxHeldBytes int64
	carried      int
	heldBytes    int64
	refused      int
}

func newTunnel(routerURL, upstream string, id *Identity, hb *Heartbeat, facts func(context.Context) Facts, log *Logger) *Tunnel {
	u := strings.TrimRight(routerURL, "/")
	u = strings.Replace(u, "https://", "wss://", 1)
	u = strings.Replace(u, "http://", "ws://", 1)
	return &Tunnel{url: u + "/v1/tunnel", upstream: strings.TrimRight(upstream, "/"), log: log, id: id, hb: hb, facts: facts,
		http: &http.Client{Timeout: 0, Transport: &http.Transport{
			MaxIdleConns: 64, MaxIdleConnsPerHost: 32, IdleConnTimeout: 90 * time.Second, // Streams run parallel to Ollama; Default keeps only 2 idle connections
			DisableCompression: true, ForceAttemptHTTP2: false, ResponseHeaderTimeout: 0}},
		streams: map[uint32]context.CancelFunc{}, state: "connecting", hbEvery: 3 * time.Second, ollamaKick: make(chan struct{}, 1),
		maxRequests: tunnelMaxRequests, maxHeldBytes: tunnelMaxHeldBytes}
}

// admit reserves room for a request whose frame holds size bytes: false when the tunnel already carries maxRequests
// requests or their frames together would hold more than maxHeldBytes (ADR-0191).
func (t *Tunnel) admit(size int) bool {
	t.smu.Lock()
	defer t.smu.Unlock()
	if t.carried >= t.maxRequests || t.heldBytes+int64(size) > t.maxHeldBytes {
		t.refused++
		return false
	}
	t.carried++
	t.heldBytes += int64(size)
	return true
}

// release returns the room admit reserved, once the request's handler has returned.
func (t *Tunnel) release(size int) {
	t.smu.Lock()
	t.carried--
	t.heldBytes -= int64(size)
	t.smu.Unlock()
}

func (t *Tunnel) SetHeartbeatInterval(d time.Duration) {
	if d > 0 {
		t.mu.Lock()
		t.hbEvery = d
		t.mu.Unlock()
		t.hb.SetInterval(d)
	}
}

func (t *Tunnel) Run(ctx context.Context) {
	backoff := []time.Duration{time.Second, 2 * time.Second, 5 * time.Second, 10 * time.Second, 30 * time.Second}
	attempt := 0
	for {
		if ctx.Err() != nil {
			return
		}
		dur, err := t.session(ctx)
		if ctx.Err() != nil {
			return
		}
		d := backoff[min(attempt, len(backoff)-1)]
		if dur > time.Minute {
			attempt = 0
		}
		attempt++
		if t.getState() == "revoked" {
			d = 5 * time.Minute // locked: do not hammer, but return automatically after release
		}
		t.mu.Lock()
		t.lastErr = err.Error()
		t.mu.Unlock()
		// quoted: the error can carry the router's text (a close reason, a revocation message); the backoff bounds the rate
		t.log.Warnf("tunnel: %q, retrying in %s", peerText(err.Error()), d)
		select {
		case <-ctx.Done():
			return
		case <-time.After(d):
		}
	}
}

type ctlMsg struct {
	T       string          `json:"t"`
	Nonce   string          `json:"nonce,omitempty"`
	State   string          `json:"state,omitempty"`
	Node    string          `json:"node,omitempty"`
	Message string          `json:"message,omitempty"`
	Config  json.RawMessage `json:"config,omitempty"`
	// t == "update" (updater.go)
	Version   string `json:"version,omitempty"`
	File      string `json:"file,omitempty"`
	URL       string `json:"url,omitempty"`
	Sha256    string `json:"sha256,omitempty"`
	Size      int64  `json:"size,omitempty"`
	Token     string `json:"token,omitempty"`
	Manifest  string `json:"manifest,omitempty"`
	Signature string `json:"signature,omitempty"`
	// SignatureMLDSA65 (0.46.0, ADR-0213): the post-quantum half of the hybrid update signature, standard base64
	SignatureMLDSA65 string `json:"signature_mldsa65,omitempty"`
}

func (t *Tunnel) session(ctx context.Context) (time.Duration, error) {
	start := time.Now()
	d := websocket.Dialer{HandshakeTimeout: 10 * time.Second, TLSClientConfig: t.tls}
	conn, resp, err := d.DialContext(ctx, t.url, nil)
	if err != nil {
		if resp != nil {
			return 0, fmt.Errorf("dial %s: %v (HTTP %d)", t.url, err, resp.StatusCode)
		}
		return 0, fmt.Errorf("dial %s: %w", t.url, err)
	}
	defer conn.Close()
	done := make(chan struct{})
	defer close(done)
	go func() {
		select {
		case <-ctx.Done():
			_ = conn.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, "shutdown"), time.Now().Add(2*time.Second))
			conn.Close()
		case <-done:
		}
	}()
	conn.SetReadLimit(tunnelMaxFrameBytes)

	// --- Anmeldung: Challenge lesen, signieren, Status abwarten
	_ = conn.SetReadDeadline(time.Now().Add(15 * time.Second))
	var ch ctlMsg
	if err := conn.ReadJSON(&ch); err != nil || ch.T != "challenge" {
		return time.Since(start), fmt.Errorf("login: no challenge (%v)", err)
	}
	nonce, err := base64.StdEncoding.DecodeString(ch.Nonce)
	if err != nil || len(nonce) < 16 {
		return time.Since(start), fmt.Errorf("login: invalid challenge")
	}
	facts := t.facts(ctx)
	facts.TunnelKeyExchange = keyExchangeOf(conn.NetConn()) // ADR-0209: what this handshake negotiated, as a fact
	node := t.hb.node
	msg := append(append(append([]byte{}, nonce...), []byte(node)...), t.id.pub...)
	hello := map[string]any{"t": "hello", "node": node, "pubkey": t.id.PublicB64(), "sig": t.id.Sign(msg), "facts": facts, "agent": version}
	t.wmu.Lock()
	err = conn.WriteJSON(hello)
	t.wmu.Unlock()
	if err != nil {
		return time.Since(start), fmt.Errorf("send login: %w", err)
	}
	var st ctlMsg
	if err := conn.ReadJSON(&st); err != nil || st.T != "status" {
		return time.Since(start), fmt.Errorf("login: no status answer (%v)", err)
	}
	t.applyStatus(st)
	if st.State == "revoked" {
		return time.Since(start), fmt.Errorf("blocked by the router (%q)", peerText(st.Message))
	}
	t.mu.Lock()
	t.conn, t.connected, t.since, t.lastErr = conn, true, time.Now(), ""
	t.mu.Unlock()
	defer t.endSession() // every way out from here: read error, revocation, shutdown
	t.log.Infof("tunnel: connected to %s, status %q (node %q, fingerprint %s, key exchange %s)", t.url, peerText(st.State),
		peerText(t.getNode()), t.id.Fingerprint()[:16], facts.TunnelKeyExchange)

	// Heartbeat through the Tunnel
	hbCtx, hbCancel := context.WithCancel(ctx)
	defer hbCancel()
	t.replayPower(conn) // before the first heartbeat: the router then sees resume and the running agent in order
	go t.heartbeatLoop(hbCtx, conn)
	go t.ollamaLoop(hbCtx, conn)

	_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
	conn.SetPingHandler(func(data string) error { // Router pingt alle 20 s
		_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
		return conn.WriteControl(websocket.PongMessage, []byte(data), time.Now().Add(5*time.Second))
	})
	for {
		mt, data, err := conn.ReadMessage()
		if err != nil {
			return time.Since(start), fmt.Errorf("connection: %w", err)
		}
		_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
		if mt == websocket.TextMessage {
			var m ctlMsg
			if json.Unmarshal(data, &m) == nil {
				t.applyStatus(m)
				if m.State == "revoked" {
					return time.Since(start), fmt.Errorf("blocked by the router (%q)", peerText(m.Message))
				}
			}
			continue
		}
		if mt != websocket.BinaryMessage || len(data) < 5 {
			continue
		}
		typ, sid, payload := data[0], binary.BigEndian.Uint32(data[1:5]), data[5:]
		switch typ {
		case tunReq:
			if !t.admit(len(payload)) {
				// Answered here, in the read loop: while the router does not take the refusal, it cannot send more frames.
				t.log.PeerWarnf("request_limit", "tunnel: request refused - %d requests or %d MiB of request frames in flight (ADR-0191)",
					t.maxRequests, t.maxHeldBytes>>20)
				t.refuse(conn, sid, http.StatusServiceUnavailable, refusalRequestLimit, nil)
				continue
			}
			go func() {
				defer t.release(len(payload))
				t.handle(ctx, conn, sid, payload)
			}()
		case tunCancel:
			t.cancelStream(sid)
		case tunHBAck:
			var r hbResponse
			if json.Unmarshal(payload, &r) == nil {
				t.hb.ack(r)
			}
		}
	}
}

// applyStatus processes status/config messages from the Router (release, lock, config package).
func (t *Tunnel) applyStatus(m ctlMsg) {
	if m.T == "update" {
		if t.onUpdate != nil {
			t.onUpdate(UpdateOrder{Version: m.Version, File: m.File, URL: m.URL, Sha256: m.Sha256, Size: m.Size, Token: m.Token, Manifest: m.Manifest,
				Signature: m.Signature, SignatureMLDSA65: m.SignatureMLDSA65})
		}
		return
	}
	if m.T == "ollama-update" {
		if t.onOllamaUpdate != nil {
			t.onOllamaUpdate(OllamaUpdateOrder{Version: m.Version, File: m.File, Sha256: m.Sha256, Size: m.Size})
		}
		return
	}
	if m.T == "ollama-swap" {
		if t.onOllamaSwap != nil {
			t.onOllamaSwap(m.Version)
		}
		return
	}
	if m.T == "upstream-hold" || m.T == "upstream-release" {
		if t.onUpstream != nil {
			t.onUpstream(m.T == "upstream-hold")
		}
		return
	}
	if m.T != "status" && m.T != "config" {
		return
	}
	var p *Provision
	if len(m.Config) > 0 {
		var err error
		if p, err = decodeProvision(m.Config, t.log, "router"); err != nil {
			t.log.PeerWarnf("bundle_unreadable", "tunnel: configuration package unreadable: %q", peerText(err.Error()))
		}
	}
	t.mu.Lock()
	if m.State != "" {
		t.state = m.State
	}
	if m.Node != "" {
		t.nodeName = m.Node
	}
	if p != nil && p.HeartbeatIntervalS > 0 { // decodeProvision kept it only within 1-60 s
		t.hbEvery = time.Duration(p.HeartbeatIntervalS * float64(time.Second))
		t.hb.SetInterval(t.hbEvery)
	}
	st, nd := t.state, t.nodeName
	t.mu.Unlock()
	if m.State == "approved" {
		select {
		case t.ollamaKick <- struct{}{}:
		default:
		}
	}
	if m.State != "" {
		why := ""
		if m.Message != "" {
			why = fmt.Sprintf(" (%q)", peerText(m.Message))
		}
		t.log.PeerInfof("status", "tunnel: status %q%s", peerText(st), why)
	}
	if t.onStatus != nil {
		t.onStatus(st, nd, p)
	}
}

func (t *Tunnel) heartbeatLoop(ctx context.Context, conn *websocket.Conn) {
	for {
		payload, err := t.hb.payload(ctx)
		if err != nil {
			t.hb.fail(err.Error())
		} else {
			b, _ := json.Marshal(payload)
			if err := t.write(conn, tunHB, 0, b); err != nil {
				return
			}
			t.hb.markSent()
		}
		t.mu.Lock()
		d := t.hbEvery
		t.mu.Unlock()
		select {
		case <-ctx.Done():
			return
		case <-time.After(d):
		}
	}
}

// ollamaLoop reports Ollama state: at the start of each session, on every new revision, after release and at least
// every ollamaResync. Checking the revision every 250 ms is a memory access, not a query to Ollama.
func (t *Tunnel) ollamaLoop(ctx context.Context, conn *websocket.Conn) {
	if t.ollama == nil {
		return
	}
	var sentRev uint64
	var sentAt time.Time
	force := true
	tick := time.NewTicker(250 * time.Millisecond)
	defer tick.Stop()
	for {
		st, have := t.ollama.Snapshot()
		if have && (force || st.Rev != sentRev || time.Since(sentAt) >= ollamaResync) {
			st.TS = time.Now().Unix()
			b, _ := json.Marshal(st)
			if err := t.write(conn, tunOllama, 0, b); err != nil {
				return
			}
			sentRev, sentAt, force = st.Rev, time.Now(), false
		}
		select {
		case <-ctx.Done():
			return
		case <-t.ollamaKick:
			force = true
		case <-tick.C:
		}
	}
}

func (t *Tunnel) handle(ctx context.Context, conn *websocket.Conn, sid uint32, payload []byte) {
	i := bytes.IndexByte(payload, '\n')
	if i < 0 {
		_ = t.write(conn, tunErr, sid, []byte("bad request frame"))
		return
	}
	var head struct {
		Method  string            `json:"method"`
		Path    string            `json:"path"`
		Headers map[string]string `json:"headers"`
	}
	if err := json.Unmarshal(payload[:i], &head); err != nil {
		_ = t.write(conn, tunErr, sid, []byte("bad request header: "+err.Error()))
		return
	}
	body := payload[i+1:]
	rctx, cancel := context.WithCancel(ctx)
	t.smu.Lock()
	t.streams[sid] = cancel
	t.smu.Unlock()
	t.mu.Lock()
	t.requests++
	t.mu.Unlock()
	defer func() {
		cancel()
		t.smu.Lock()
		delete(t.streams, sid)
		t.smu.Unlock()
	}()
	var target string
	if rc, ok := t.routes.Lookup(head.Path); ok {
		if !rc.allows(head.Method) {
			t.methodNotAllowed(conn, sid, rc)
			return
		}
		target = rc.Upstream
	} else {
		if !passthroughAllows(t.upstreamAPI, head.Method, head.Path) {
			t.pathNotAllowed(conn, sid, head.Method, head.Path)
			return
		}
		var done func()
		target, done = t.upSwitch.acquire(t.upstream)
		defer done()
	}
	req, err := http.NewRequestWithContext(rctx, head.Method, target+head.Path, bytes.NewReader(body))
	if err != nil {
		_ = t.write(conn, tunErr, sid, []byte(err.Error()))
		return
	}
	for k, v := range head.Headers {
		req.Header.Set(k, v)
	}
	resp, err := t.http.Do(req)
	if err != nil {
		if rctx.Err() == nil {
			_ = t.write(conn, tunErr, sid, []byte(err.Error()))
		}
		return
	}
	defer resp.Body.Close()
	hh := map[string]string{}
	for k := range resp.Header {
		hh[k] = resp.Header.Get(k)
	}
	hb, _ := json.Marshal(map[string]any{"status": resp.StatusCode, "headers": hh})
	if err := t.write(conn, tunResp, sid, hb); err != nil {
		return
	}
	buf := make([]byte, 32*1024)
	for {
		n, err := resp.Body.Read(buf)
		if n > 0 {
			if werr := t.write(conn, tunData, sid, buf[:n]); werr != nil {
				return
			}
		}
		if err == io.EOF {
			_ = t.write(conn, tunEnd, sid, nil)
			return
		}
		if err != nil {
			if rctx.Err() == nil {
				_ = t.write(conn, tunErr, sid, []byte(err.Error()))
			}
			return
		}
	}
}

// methodNotAllowed answers a request to a routed path with an unlisted method itself: 405 with Allow,
// without calling the service or Ollama.
func (t *Tunnel) methodNotAllowed(conn *websocket.Conn, sid uint32, rc RouteCfg) {
	t.refuse(conn, sid, http.StatusMethodNotAllowed, refusalMethodNotAllowed, map[string]string{"Allow": strings.Join(rc.Methods, ", ")})
}

func (t *Tunnel) write(conn *websocket.Conn, typ byte, sid uint32, payload []byte) error {
	return t.writeWithin(conn, typ, sid, payload, 30*time.Second)
}

func (t *Tunnel) writeWithin(conn *websocket.Conn, typ byte, sid uint32, payload []byte, within time.Duration) error {
	frame := make([]byte, 5+len(payload))
	frame[0] = typ
	binary.BigEndian.PutUint32(frame[1:5], sid)
	copy(frame[5:], payload)
	t.wmu.Lock()
	defer t.wmu.Unlock()
	_ = conn.SetWriteDeadline(time.Now().Add(within))
	return conn.WriteMessage(websocket.BinaryMessage, frame)
}

func (t *Tunnel) cancelStream(sid uint32) {
	t.smu.Lock()
	c := t.streams[sid]
	t.smu.Unlock()
	if c != nil {
		c()
	}
}

// endSession: the one cleanup for a connected session, however it ends: the tunnel no longer counts as connected and every
// request it carried is cancelled, so no upstream call keeps running for a router that is gone or has revoked the node.
func (t *Tunnel) endSession() {
	t.mu.Lock()
	t.connected, t.conn = false, nil
	t.mu.Unlock()
	t.cancelAll()
}

func (t *Tunnel) cancelAll() {
	t.smu.Lock()
	defer t.smu.Unlock()
	for sid, c := range t.streams {
		c()
		delete(t.streams, sid)
	}
}

func (t *Tunnel) getState() string { t.mu.Lock(); defer t.mu.Unlock(); return t.state }
func (t *Tunnel) getNode() string  { t.mu.Lock(); defer t.mu.Unlock(); return t.nodeName }

type TunnelStatus struct {
	URL       string `json:"url"`
	Connected bool   `json:"connected"`
	State     string `json:"state"`
	Node      string `json:"node,omitempty"`
	Since     string `json:"since,omitempty"`
	Requests  int    `json:"requests"`
	// RefusedAtLimit: requests answered 503 request_limit_on_node since the start (ADR-0191); the log limits its lines.
	RefusedAtLimit int    `json:"refused_at_limit"`
	LastError      string `json:"last_error,omitempty"`
}

func (t *Tunnel) Status() TunnelStatus {
	t.smu.Lock()
	refused := t.refused
	t.smu.Unlock()
	t.mu.Lock()
	defer t.mu.Unlock()
	s := TunnelStatus{URL: t.url, Connected: t.connected, State: t.state, Node: t.nodeName, Requests: t.requests,
		RefusedAtLimit: refused, LastError: t.lastErr}
	if t.connected {
		s.Since = t.since.Format(time.RFC3339)
	}
	return s
}
