package main

import (
	"strings"
	"testing"
)

// ADR-0183: a child with ha_entity gets a binary_sensor in Home Assistant.

func TestChildEntityObjID(t *testing.T) {
	for in, want := range map[string]string{
		"tts":        "child_tts",
		"TTS-Bridge": "child_tts_bridge",
		"tts bridge": "child_tts_bridge",
		"tts_2":      "child_tts_2",
		// MQTT wildcards and level separators never reach the discovery topic (rejected case)
		"a/b+#":   "child_a_b__",
		"tts\x00": "child_tts_",
	} {
		if got := childEntityObjID(in); got != want {
			t.Errorf("childEntityObjID(%q) = %q, want %q", in, got, want)
		}
	}
}

func childEntityModule(t *testing.T, children []ChildSpec) *MQTTModule {
	t.Helper()
	log, err := newLogger(LogCfg{Dir: t.TempDir()}, "test", false)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { log.file.Close() })
	return newMQTT(MQTTCfg{DeviceID: "testnode", DeviceName: "Testnode", DiscoveryPrefix: "homeassistant", EntityLanguage: entityLanguageEN},
		SecretStoreCfg{}, "testnode", log, nil, nil, nil, nil, children)
}

func TestChildEntityDiscovery(t *testing.T) {
	m := childEntityModule(t, []ChildSpec{
		{Name: "tts", Cmd: "tts.exe", HAEntity: &ChildEntityCfg{Name: "TTS service", Icon: "mdi:account-voice"}},
		{Name: "tts-bridge", Cmd: "python.exe", HAEntity: &ChildEntityCfg{Name: "TTS bridge"}},
		{Name: "other", Cmd: "other.exe"},
	})
	c := &fakeClient{}
	m.syncDiscovery(c)
	p, ok := c.last("child_tts")
	if !ok || p == "" {
		t.Fatal("child_tts: no discovery config")
	}
	for _, want := range []string{`"name":"TTS service"`, `"unique_id":"testnode_child_tts"`,
		`"default_entity_id":"binary_sensor.testnode_child_tts"`, `"icon":"mdi:account-voice"`, `"payload_on":"ON"`,
		`"value_template":"{{ value_json.child_tts }}"`} {
		if !strings.Contains(p, want) {
			t.Errorf("child_tts config lacks %s: %s", want, p)
		}
	}
	if p, _ := c.last("child_tts_bridge"); !strings.Contains(p, `"icon":"`+childEntityDefaultIcon+`"`) {
		t.Errorf("child_tts_bridge: default icon missing: %s", p)
	}
	if _, ok := c.last("child_other"); ok {
		t.Error("child_other has no ha_entity but got a discovery config")
	}
}

func TestChildEntityState(t *testing.T) {
	children := []ChildSpec{
		{Name: "up", Cmd: "a.exe", HAEntity: &ChildEntityCfg{Name: "Up"}},
		{Name: "starting", Cmd: "b.exe", HAEntity: &ChildEntityCfg{Name: "Starting"}},
		{Name: "stopped", Cmd: "c.exe", HAEntity: &ChildEntityCfg{Name: "Stopped"}},
	}
	m := childEntityModule(t, children)

	st := map[string]any{}
	m.childEntityState(st) // no supervisor (verbs, tests): every entity OFF
	for _, id := range []string{"child_up", "child_starting", "child_stopped"} {
		if st[id] != "OFF" {
			t.Errorf("without supervisor %s = %v, want OFF", id, st[id])
		}
	}

	m.sup = &Supervisor{children: map[string]*childState{
		"up":       {spec: children[0], Running: true, Healthy: true},
		"starting": {spec: children[1], Running: true, Healthy: false},
		"stopped":  {spec: children[2]},
	}}
	st = map[string]any{}
	m.childEntityState(st)
	want := map[string]string{"child_up": "ON", "child_starting": "OFF", "child_stopped": "OFF"}
	for id, w := range want {
		if st[id] != w {
			t.Errorf("%s = %v, want %s", id, st[id], w)
		}
	}
}

func TestValidateChildEntity(t *testing.T) {
	entityOf := map[string]string{}
	if err := validateChildEntity(ChildSpec{Name: "plain"}, entityOf); err != nil {
		t.Fatalf("child without ha_entity refused: %v", err)
	}
	if err := validateChildEntity(ChildSpec{Name: "tts", HAEntity: &ChildEntityCfg{Name: " "}}, entityOf); err == nil {
		t.Fatal("ha_entity without a name accepted")
	}
	if err := validateChildEntity(ChildSpec{Name: "tts-a", HAEntity: &ChildEntityCfg{Name: "A"}}, entityOf); err != nil {
		t.Fatalf("first entity refused: %v", err)
	}
	if err := validateChildEntity(ChildSpec{Name: "tts_a", HAEntity: &ChildEntityCfg{Name: "B"}}, entityOf); err == nil {
		t.Fatal("tts_a maps to the same entity as tts-a but was accepted")
	}
}
