package main

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/binary"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

// TestRevocationMidSessionEndsTheSessionCleanly (agent 0.43.2): a revocation during a session ends it like a broken
// connection does - the tunnel no longer counts as connected and the requests it carried are cancelled, so no upstream
// call keeps running for a node the router has blocked.
func TestRevocationMidSessionEndsTheSessionCleanly(t *testing.T) {
	started, cancelled := make(chan struct{}, 1), make(chan struct{}, 1)
	ollama := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.ReadAll(r.Body) // net/http notices the client going away only after the body is read
		started <- struct{}{}
		select {
		case <-r.Context().Done():
			cancelled <- struct{}{}
		case <-time.After(10 * time.Second):
		}
	}))
	defer ollama.Close()

	up := websocket.Upgrader{}
	router := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := up.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer c.Close()
		_ = c.WriteJSON(map[string]any{"t": "challenge", "nonce": base64.StdEncoding.EncodeToString(make([]byte, 32))})
		if _, _, err := c.ReadMessage(); err != nil { // hello
			return
		}
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "approved", "node": "synthetic-node"})
		payload := append([]byte(`{"method":"POST","path":"/api/chat","headers":{}}`+"\n"), `{}`...)
		frame := make([]byte, 5+len(payload))
		frame[0] = tunReq
		binary.BigEndian.PutUint32(frame[1:5], 1)
		copy(frame[5:], payload)
		_ = c.WriteMessage(websocket.BinaryMessage, frame)
		select {
		case <-started: // the request is in flight at Ollama
		case <-time.After(5 * time.Second):
			return
		}
		_ = c.WriteJSON(map[string]any{"t": "status", "state": "revoked", "message": "synthetic revocation"})
		for {
			if _, _, err := c.ReadMessage(); err != nil {
				return
			}
		}
	}))
	defer router.Close()

	log := testLogger(t)
	gpu, err := newGPU(gpuProbeNone)
	if err != nil {
		t.Fatal(err)
	}
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	tun := newTunnel(router.URL, ollama.URL, &Identity{priv: priv, pub: pub}, newHeartbeat("synthetic-node", gpu, log),
		func(context.Context) Facts { return Facts{} }, log)
	if _, err := tun.session(t.Context()); err == nil {
		t.Fatal("a revocation must end the session with an error")
	}
	if st := tun.Status(); st.Connected || st.State != "revoked" {
		t.Fatalf("after the revocation: connected=%v state=%q", st.Connected, st.State)
	}
	select {
	case <-cancelled:
	case <-time.After(3 * time.Second):
		t.Fatal("the request in flight was not cancelled when the session ended")
	}
	tun.smu.Lock()
	open := len(tun.streams)
	tun.smu.Unlock()
	if open != 0 {
		t.Fatalf("%d streams left after the session ended", open)
	}
}
