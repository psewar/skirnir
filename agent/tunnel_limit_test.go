package main

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

// limitRig: a router that hands its end of the tunnel to the test, and an Ollama that holds every request until released.
type limitRig struct {
	t       *testing.T
	c       *websocket.Conn
	tun     *Tunnel
	started chan string
	release func()
	answers map[uint32]*streamAnswer
}

func newLimitRig(t *testing.T, maxRequests int, maxHeldBytes int64) *limitRig {
	t.Helper()
	r := &limitRig{t: t, started: make(chan string, 16)}
	hold := make(chan struct{})
	var once sync.Once
	r.release = func() { once.Do(func() { close(hold) }) }
	ollama := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		_, _ = io.ReadAll(req.Body)
		r.started <- req.Header.Get("X-Test-Stream")
		select {
		case <-hold:
		case <-req.Context().Done():
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"done":true}`))
	}))
	t.Cleanup(ollama.Close)
	t.Cleanup(r.release) // runs before ollama.Close, which waits for the held handlers

	conns, done := make(chan *websocket.Conn, 1), make(chan struct{})
	up := websocket.Upgrader{}
	router := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		c, err := up.Upgrade(w, req, nil)
		if err != nil {
			return
		}
		defer c.Close()
		_ = c.WriteJSON(map[string]any{"t": "challenge", "nonce": base64.StdEncoding.EncodeToString(make([]byte, 32))})
		if _, _, err := c.ReadMessage(); err != nil {
			return
		}
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "approved", "node": "synthetic-node"})
		conns <- c
		<-done
	}))
	t.Cleanup(router.Close)

	log := testLogger(t)
	gpu, err := newGPU(gpuProbeNone)
	if err != nil {
		t.Fatal(err)
	}
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	r.tun = newTunnel(router.URL, ollama.URL, &Identity{priv: priv, pub: pub}, newHeartbeat("synthetic-node", gpu, log),
		func(context.Context) Facts { return Facts{} }, log)
	r.tun.maxRequests, r.tun.maxHeldBytes = maxRequests, maxHeldBytes
	ctx, cancel := context.WithCancel(t.Context())
	ended := make(chan struct{})
	go func() { _, _ = r.tun.session(ctx); close(ended) }()
	t.Cleanup(func() { close(done); cancel(); <-ended })
	select {
	case r.c = <-conns:
	case <-time.After(5 * time.Second):
		t.Fatal("the agent did not log in")
	}
	return r
}

// send writes a REQ frame for /api/chat whose body has the given size.
func (r *limitRig) send(sid uint32, bodySize int) {
	r.t.Helper()
	head, _ := json.Marshal(map[string]any{"method": "POST", "path": "/api/chat", "headers": map[string]string{"X-Test-Stream": string(rune('0' + sid))}})
	payload := append(append(head, '\n'), strings.Repeat("x", bodySize)...)
	frame := make([]byte, 5+len(payload))
	frame[0] = tunReq
	binary.BigEndian.PutUint32(frame[1:5], sid)
	copy(frame[5:], payload)
	if err := r.c.WriteMessage(websocket.BinaryMessage, frame); err != nil {
		r.t.Fatal(err)
	}
}

// streamAnswer: what the agent sent on one stream so far.
type streamAnswer struct {
	status int
	body   string
	ended  bool
}

// answer reads the agent's frames until stream sid ends and returns its status and body. Frames of other streams are
// kept for their own answer call; the stream-0 frames (heartbeat, Ollama state) are skipped.
func (r *limitRig) answer(sid uint32) (int, string) {
	r.t.Helper()
	if r.answers == nil {
		r.answers = map[uint32]*streamAnswer{}
	}
	_ = r.c.SetReadDeadline(time.Now().Add(10 * time.Second))
	for {
		if a := r.answers[sid]; a != nil && a.ended {
			return a.status, a.body
		}
		_, data, err := r.c.ReadMessage()
		if err != nil {
			r.t.Fatalf("stream %d: no answer (%v)", sid, err)
		}
		s := uint32(0)
		if len(data) >= 5 {
			s = binary.BigEndian.Uint32(data[1:5])
		}
		if s == 0 {
			continue
		}
		a := r.answers[s]
		if a == nil {
			a = &streamAnswer{}
			r.answers[s] = a
		}
		switch data[0] {
		case tunResp:
			var h struct {
				Status int `json:"status"`
			}
			_ = json.Unmarshal(data[5:], &h)
			a.status = h.Status
		case tunData:
			a.body += string(data[5:])
		case tunEnd:
			a.ended = true
		case tunErr:
			r.t.Fatalf("stream %d: ERR %q", s, data[5:])
		}
	}
}

func (r *limitRig) waitStarted(n int) {
	r.t.Helper()
	for i := 0; i < n; i++ {
		select {
		case <-r.started:
		case <-time.After(5 * time.Second):
			r.t.Fatalf("only %d of %d requests reached Ollama", i, n)
		}
	}
}

func (r *limitRig) carried() (int, int64) {
	r.tun.smu.Lock()
	defer r.tun.smu.Unlock()
	return r.tun.carried, r.tun.heldBytes
}

// TestTunnelRefusesRequestsBeyondItsLimit (agent 0.44.2, ADR-0191, TM-14): before, every REQ frame started a goroutine
// that held its frame until Ollama answered, without any limit. Now a request beyond the limit is answered 503
// request_limit_on_node at once, without reaching Ollama, and the room comes back when a request ends.
func TestTunnelRefusesRequestsBeyondItsLimit(t *testing.T) {
	r := newLimitRig(t, 2, 1<<20)
	r.send(1, 10)
	r.send(2, 10)
	r.waitStarted(2)
	r.send(3, 10)
	if st, body := r.answer(3); st != http.StatusServiceUnavailable || !strings.Contains(body, `"reason":"`+refusalRequestLimit+`"`) {
		t.Fatalf("third request: %d %q, want 503 %s", st, body, refusalRequestLimit)
	}
	if got := r.tun.Status().RefusedAtLimit; got != 1 {
		t.Fatalf("refused_at_limit %d, want 1", got)
	}
	select {
	case s := <-r.started:
		t.Fatalf("the refused request reached Ollama (stream %s)", s)
	case <-time.After(100 * time.Millisecond):
	}

	r.release()
	for _, sid := range []uint32{1, 2} {
		if st, _ := r.answer(sid); st != http.StatusOK {
			t.Fatalf("stream %d: %d after the release", sid, st)
		}
	}
	waitFor(t, "the room of the finished requests", func() bool { n, b := r.carried(); return n == 0 && b == 0 })
	r.send(4, 10)
	if st, _ := r.answer(4); st != http.StatusOK {
		t.Fatalf("a request after the others ended: %d", st)
	}
	r.waitStarted(1)
}

// TestTunnelRefusesRequestsBeyondItsByteBudget: the frames of the carried requests together hold at most maxHeldBytes; a
// frame that would exceed it is refused even while fewer than maxRequests run.
func TestTunnelRefusesRequestsBeyondItsByteBudget(t *testing.T) {
	r := newLimitRig(t, 100, 64<<10)
	r.send(1, 40<<10)
	r.waitStarted(1)
	r.send(2, 40<<10) // 80 KiB together > 64 KiB
	if st, body := r.answer(2); st != http.StatusServiceUnavailable || !strings.Contains(body, refusalRequestLimit) {
		t.Fatalf("second large request: %d %q, want 503 %s", st, body, refusalRequestLimit)
	}
	r.send(3, 10) // a small one still fits
	r.waitStarted(1)
	if n, b := r.carried(); n != 2 || b > 64<<10 {
		t.Fatalf("carried %d requests holding %d bytes", n, b)
	}
	r.release()
	for _, sid := range []uint32{1, 3} {
		if st, _ := r.answer(sid); st != http.StatusOK {
			t.Fatalf("stream %d: %d", sid, st)
		}
	}
}

// TestTunnelLimitsAreTheDocumentedOnes: the defaults a new tunnel starts with.
func TestTunnelLimitsAreTheDocumentedOnes(t *testing.T) {
	tun := newTunnel("https://router.example.org", "http://127.0.0.1:11434", nil, nil, nil, quietLogger())
	if tun.maxRequests != tunnelMaxRequests || tun.maxHeldBytes != tunnelMaxHeldBytes {
		t.Fatalf("limits %d / %d", tun.maxRequests, tun.maxHeldBytes)
	}
	if tunnelMaxHeldBytes < 64<<20 {
		t.Fatal("the byte budget must hold at least one frame of the 64 MiB read limit")
	}
}
