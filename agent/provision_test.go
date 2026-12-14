package main

import (
	"math"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"
)

// Agent 0.44.1 (ADR-0190, TM-14): the configuration bundle carries exactly what the router sends. A field the router does
// not send is ignored, a value out of range is dropped with a warning, and neither can reach the MQTT module or the
// heartbeat - before, a hostile bundle crashed the agent and, saved to provisioned.json, again after every restart.

// bundleApp: an app with a tunnel whose status messages reach onTunnelStatus, as in newApp, without network or modules.
func bundleApp(t *testing.T, local MQTTCfg) (*App, *Tunnel) {
	t.Helper()
	log := testLogger(t)
	cfg := &Config{Node: "synthetic-node", MQTT: local}
	cfg.Identity.Dir = t.TempDir()
	a := &App{cfg: cfg, log: log}
	tun := newTunnel("https://router.example.org", "http://127.0.0.1:11434", nil, newHeartbeat("synthetic-node", nil, log), nil, log)
	tun.onStatus = a.onTunnelStatus
	a.tunnel = tun
	return a, tun
}

func sendBundle(tun *Tunnel, raw string) {
	tun.applyStatus(ctlMsg{T: "config", Config: []byte(raw)})
}

func (t *Tunnel) heartbeatEvery() time.Duration { t.mu.Lock(); defer t.mu.Unlock(); return t.hbEvery }

func TestBundleHeartbeatOutsideOneToSixtySecondsIsIgnored(t *testing.T) {
	for _, hb := range []string{"1e-10", "0.5", "-3", "61", "1e300"} {
		a, tun := bundleApp(t, MQTTCfg{})
		sendBundle(tun, `{"heartbeat_interval_s":`+hb+`,"node":"synthetic-node"}`)
		if d := tun.heartbeatEvery(); d != 3*time.Second {
			t.Fatalf("heartbeat_interval_s %s: tunnel interval %v, want the start value 3s", hb, d)
		}
		if a.prov == nil || a.prov.HeartbeatIntervalS != 0 {
			t.Fatalf("heartbeat_interval_s %s kept in the provision: %+v", hb, a.prov)
		}
	}
	for _, hb := range []float64{1, 2.5, 60} {
		_, tun := bundleApp(t, MQTTCfg{})
		sendBundle(tun, `{"heartbeat_interval_s":`+strconv.FormatFloat(hb, 'g', -1, 64)+`}`)
		if d, want := tun.heartbeatEvery(), time.Duration(hb*float64(time.Second)); d != want {
			t.Fatalf("heartbeat_interval_s %v: tunnel interval %v, want %v", hb, d, want)
		}
	}
	p := &Provision{HeartbeatIntervalS: math.NaN()}
	p.sanitize(testLogger(t), "test")
	if p.HeartbeatIntervalS != 0 {
		t.Fatalf("NaN heartbeat kept: %v", p.HeartbeatIntervalS)
	}
}

// TestBundleNodeLocalMQTTFieldsAreIgnored: interval, Ollama URL, STT port and the other node-local keys in the bundle's
// mqtt block never reach the MQTT configuration; the local file or the defaults decide.
func TestBundleNodeLocalMQTTFieldsAreIgnored(t *testing.T) {
	hostile := `{"heartbeat_interval_s":2,"node":"synthetic-node","mqtt":{"host":"broker.example.org","port":8883,"tls":true,` +
		`"username":"synthetic","password":"example-only","device_id":"synthetic_node","device_name":"SYNTHETIC",` +
		`"manufacturer":"Example Systems","model":"Tower 1",` +
		`"interval_s":1e-10,"ollama_url":"http://x%zz","stt_fallback_port":22,"discovery_prefix":"elsewhere",` +
		`"alias_model":"other:latest","stt_child":"ollama","entity_language":"en","enabled":false,"password_secret":"X"}}`
	for _, interval := range []string{"1e-10", "1e300", "-1"} {
		a, tun := bundleApp(t, MQTTCfg{})
		sendBundle(tun, strings.Replace(hostile, `"interval_s":1e-10`, `"interval_s":`+interval, 1))
		c := a.effectiveMQTT()
		if c == nil {
			t.Fatal("a valid broker block must give an MQTT configuration")
		}
		want := MQTTCfg{Host: "broker.example.org", Port: 8883, TLS: true, Username: "synthetic", Password: "example-only",
			DeviceID: "synthetic_node", DeviceName: "SYNTHETIC", Manufacturer: "Example Systems", Model: "Tower 1",
			DiscoveryPrefix: "homeassistant", IntervalS: 30, OllamaURL: "http://127.0.0.1:11434", SttChild: "stt", SttFallbackPort: 10300}
		if *c != want {
			t.Fatalf("interval_s %s: MQTT configuration\n got %+v\nwant %+v", interval, *c, want)
		}
		if d := mqttInterval(c.IntervalS); d != 30*time.Second {
			t.Fatalf("interval_s %s: ticker interval %v", interval, d)
		}
	}
	// the local file's node-local settings apply with the provisioned broker
	local := MQTTCfg{IntervalS: 10, OllamaURL: "http://127.0.0.1:11500", DiscoveryPrefix: "ha", AliasModel: "assist:latest",
		SttChild: "whisper", SttFallbackPort: 10301, EntityLanguage: entityLanguageEN}
	a, tun := bundleApp(t, local)
	sendBundle(tun, hostile)
	c := a.effectiveMQTT()
	if c.IntervalS != 10 || c.OllamaURL != local.OllamaURL || c.DiscoveryPrefix != "ha" || c.AliasModel != "assist:latest" ||
		c.SttChild != "whisper" || c.SttFallbackPort != 10301 || c.EntityLanguage != entityLanguageEN || c.Host != "broker.example.org" {
		t.Fatalf("local node settings not applied: %+v", *c)
	}
}

func TestBundleMQTTBlockNeedsHostAndPort(t *testing.T) {
	for _, m := range []string{
		`{"host":"","port":1883}`, `{"host":"  ","port":1883}`, `{"port":1883}`, `{"host":"broker.example.org","port":0}`,
		`{"host":"broker.example.org"}`, `{"host":"broker.example.org","port":-1}`, `{"host":"broker.example.org","port":65536}`,
	} {
		a, tun := bundleApp(t, MQTTCfg{})
		sendBundle(tun, `{"heartbeat_interval_s":2,"mqtt":`+m+`}`)
		if a.prov == nil || a.prov.MQTT != nil || a.effectiveMQTT() != nil {
			t.Fatalf("mqtt %s: block kept (%+v)", m, a.prov)
		}
		if tun.heartbeatEvery() != 2*time.Second {
			t.Fatalf("mqtt %s: the rest of the bundle must still apply", m)
		}
	}
	// a value of the wrong type refuses the bundle as a whole (the agent keeps what it had)
	for _, raw := range []string{`{"mqtt":{"host":"broker.example.org","port":1.5}}`, `{"heartbeat_interval_s":NaN}`, `[]`, `{"mqtt":"x"}`} {
		a, tun := bundleApp(t, MQTTCfg{})
		sendBundle(tun, raw)
		if a.prov != nil {
			t.Fatalf("%s: unreadable bundle applied: %+v", raw, a.prov)
		}
	}
}

// TestProvisionedFileOfAnOlderAgentStillLoads: an older agent saved the whole MQTT configuration; its extra fields are
// ignored, a heartbeat out of range is dropped, and the rest applies.
func TestProvisionedFileOfAnOlderAgentStillLoads(t *testing.T) {
	dir := t.TempDir()
	old := `{"heartbeat_interval_s":0.001,"node":"synthetic-node","mqtt":{"enabled":true,"host":"broker.example.org","port":8883,` +
		`"tls":true,"username":"synthetic","password":"example-only","device_id":"synthetic_node","device_name":"SYNTHETIC",` +
		`"manufacturer":"","model":"","discovery_prefix":"homeassistant","interval_s":1e-10,"ollama_url":"http://x%zz",` +
		`"alias_model":"","stt_child":"stt","stt_fallback_port":22},"future_field":{"x":1}}`
	blob, err := protectBytes([]byte(old))
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(provisionPath(dir), blob, 0o600); err != nil {
		t.Fatal(err)
	}
	p, err := loadProvision(dir, testLogger(t))
	if err != nil {
		t.Fatalf("provisioned.json of an older agent refused: %v", err)
	}
	if p.HeartbeatIntervalS != 0 || p.Node != "synthetic-node" || p.MQTT == nil || p.MQTT.Host != "broker.example.org" || p.MQTT.Port != 8883 {
		t.Fatalf("loaded %+v / %+v", p, p.MQTT)
	}
	c := p.MQTT.mqttCfg(MQTTCfg{}, "synthetic-node")
	if c.IntervalS != 30 || c.OllamaURL != "http://127.0.0.1:11434" || c.SttFallbackPort != 10300 {
		t.Fatalf("node-local values from the old file used: %+v", c)
	}
	// saved again, the file holds only the documented fields
	if err := saveProvision(dir, p); err != nil {
		t.Fatal(err)
	}
	again, err := loadProvision(dir, testLogger(t))
	if err != nil || !again.equal(p) {
		t.Fatalf("round trip: %+v %v", again, err)
	}
}
