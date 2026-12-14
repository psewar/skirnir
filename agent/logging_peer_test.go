package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/binary"
	"log"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
	"unicode/utf8"

	"github.com/gorilla/websocket"
)

// syncBuffer: a log target the test reads while the tunnel's goroutines write.
type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}
func (b *syncBuffer) String() string { b.mu.Lock(); defer b.mu.Unlock(); return b.buf.String() }

func bufferLogger() (*Logger, *syncBuffer) {
	b := &syncBuffer{}
	return &Logger{Logger: log.New(b, "", 0)}, b
}

// TestPeerLinesAreLimitedPerKind (agent 0.44.2, ADR-0194): a line whose cause the router controls is written at most
// peerLogBurst times per kind and minute; other kinds are not affected, and the first line of the next minute says how
// many were withheld.
func TestPeerLinesAreLimitedPerKind(t *testing.T) {
	l, b := bufferLogger()
	now := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	l.now = func() time.Time { return now }
	for i := 0; i < 1000; i++ {
		l.PeerWarnf("path_refused", "refused %d", i)
	}
	l.PeerInfof("status", "status line")
	lines := strings.Split(strings.TrimSpace(b.String()), "\n")
	if len(lines) != peerLogBurst+1 || !strings.Contains(lines[peerLogBurst], "status line") {
		t.Fatalf("1000 refusals and one status line wrote %d lines:\n%s", len(lines), b.String())
	}
	now = now.Add(peerLogWindow)
	l.PeerWarnf("path_refused", "refused again")
	last := strings.TrimSpace(b.String())
	last = last[strings.LastIndex(last, "\n")+1:]
	if !strings.Contains(last, "refused again") || !strings.Contains(last, "(990 similar lines withheld)") {
		t.Fatalf("the next minute's line must report the withheld lines: %q", last)
	}
	if len(l.gates) != 2 {
		t.Fatalf("one gate per kind, got %d", len(l.gates))
	}
}

// TestPeerTextIsQuotedAndClipped: text from the router cannot start a log line of its own, and a huge value is clipped on
// a character boundary.
func TestPeerTextIsQuotedAndClipped(t *testing.T) {
	l, b := bufferLogger()
	forged := "/api/pull\n2026-01-01 00:00:00 ERROR forged line"
	l.PeerWarnf("path_refused", "tunnel: %q refused", peerText(forged))
	if out := b.String(); strings.Count(out, "\n") != 1 || !strings.Contains(out, `\n2026-01-01`) {
		t.Fatalf("a line break from the router reached the log unescaped: %q", out)
	}
	long := strings.Repeat("ä", 10<<20) // 20 MiB of two-byte characters
	clipped := peerText(long)
	if len(clipped) > peerTextMax+3 || !utf8.ValidString(clipped) || !strings.HasSuffix(clipped, "...") {
		t.Fatalf("clipped to %d bytes, valid UTF-8 %v", len(clipped), utf8.ValidString(clipped))
	}
	if peerText("short") != "short" {
		t.Fatal("short text must stay as it is")
	}
}

// TestRefusedPathsDoNotFloodTheLog: through a real session, a router repeating a refused request with a line break in
// its path writes a bounded number of single, quoted lines; before, every frame wrote a line with the raw path.
func TestRefusedPathsDoNotFloodTheLog(t *testing.T) {
	const frames = 200
	up := websocket.Upgrader{}
	router := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := up.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer c.Close()
		_ = c.WriteJSON(map[string]any{"t": "challenge", "nonce": base64.StdEncoding.EncodeToString(make([]byte, 32))})
		if _, _, err := c.ReadMessage(); err != nil {
			return
		}
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "approved", "node": "synthetic-node"})
		payload := []byte(`{"method":"POST","path":"/api/pull\n2026-01-01 00:00:00 ERROR forged","headers":{}}` + "\n{}")
		for sid := uint32(1); sid <= frames; sid++ {
			frame := make([]byte, 5+len(payload))
			frame[0] = tunReq
			binary.BigEndian.PutUint32(frame[1:5], sid)
			copy(frame[5:], payload)
			_ = c.WriteMessage(websocket.BinaryMessage, frame)
		}
		ends := 0
		for ends < frames { // every refusal is still answered: RESP 403, DATA, END
			_, data, err := c.ReadMessage()
			if err != nil {
				return
			}
			if len(data) >= 5 && data[0] == tunEnd {
				ends++
			}
		}
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "revoked"})
		for {
			if _, _, err := c.ReadMessage(); err != nil {
				return
			}
		}
	}))
	defer router.Close()

	l, b := bufferLogger()
	gpu, err := newGPU(gpuProbeNone)
	if err != nil {
		t.Fatal(err)
	}
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	tun := newTunnel(router.URL, "http://127.0.0.1:9", &Identity{priv: priv, pub: pub}, newHeartbeat("synthetic-node", gpu, l),
		func(context.Context) Facts { return Facts{} }, l)
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	if _, err := tun.session(ctx); err == nil || ctx.Err() != nil {
		t.Fatalf("the session must end with the revocation after all refusals were answered: %v", err)
	}
	out := b.String()
	if n := strings.Count(out, "not an inference path"); n != peerLogBurst {
		t.Fatalf("%d refusals wrote %d lines, want %d:\n%s", frames, n, peerLogBurst, out)
	}
	for _, line := range strings.Split(strings.TrimSpace(out), "\n") {
		if strings.Contains(line, "forged") && !strings.Contains(line, `"/api/pull\n2026-01-01 00:00:00 ERROR forged"`) {
			t.Fatalf("the router's path reached the log unquoted: %q", line)
		}
		if strings.HasPrefix(line, "2026-01-01") {
			t.Fatalf("the router forged a log line: %q", line)
		}
	}
}
