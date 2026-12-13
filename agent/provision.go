package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
)

// Provision: the configuration package the router sends through the tunnel after release (and pushes
// on changes). The agent thus only needs the router URL locally; MQTT access and the heartbeat interval come from the router.
// Stored DPAPI-protected (Windows) at <identity_dir>/provisioned.json so the agent starts even if
// the router is currently unreachable.
//
// It holds exactly what the router sends (config-bundle.schema.json) and nothing else (agent 0.43.2, ADR-0190): a field the
// router does not send cannot be set by it, so node-local settings (mqtt.interval_s, ollama_url, discovery_prefix,
// alias_model, stt_child, stt_fallback_port, entity_language) come only from the local file or the defaults. Unknown fields,
// in a bundle or in a provisioned.json an older agent wrote, are ignored.
type Provision struct {
	HeartbeatIntervalS float64        `json:"heartbeat_interval_s,omitempty"`
	MQTT               *ProvisionMQTT `json:"mqtt,omitempty"`
	Node               string         `json:"node,omitempty"` // Name under which the router manages the node
}

// ProvisionMQTT: the MQTT block of the bundle - broker access and the Home Assistant device, the nine fields the router sends.
type ProvisionMQTT struct {
	Host         string `json:"host"`
	Port         int    `json:"port"`
	TLS          bool   `json:"tls"`
	Username     string `json:"username"`
	Password     string `json:"password"`
	DeviceID     string `json:"device_id"`
	DeviceName   string `json:"device_name"`
	Manufacturer string `json:"manufacturer"`
	Model        string `json:"model"`
}

// Range of heartbeat_interval_s the agent accepts from the router (the web UI's range for router.heartbeat_interval_s).
const (
	provisionHeartbeatMinS = 1
	provisionHeartbeatMaxS = 60
)

// decodeProvision reads a bundle (from the router or from provisioned.json) and keeps only values within their ranges. A
// bundle that is no JSON object of the documented types is refused as a whole (nil and the reason); a value out of range is
// dropped with a warning and the rest applies.
func decodeProvision(raw []byte, log *Logger, source string) (*Provision, error) {
	var p Provision
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, err
	}
	p.sanitize(log, source)
	return &p, nil
}

// sanitize drops what the agent must not use: a heartbeat interval outside 1-60 s (0 = not set, keeps the current interval)
// and an MQTT block without a host or with a port outside 1-65535. Each drop is one warning.
func (p *Provision) sanitize(log *Logger, source string) {
	if s := p.HeartbeatIntervalS; s != 0 && !(s >= provisionHeartbeatMinS && s <= provisionHeartbeatMaxS) {
		log.Warnf("provision (%s): heartbeat_interval_s %v ignored - only %d to %d s are accepted; the current interval stays",
			source, s, provisionHeartbeatMinS, provisionHeartbeatMaxS)
		p.HeartbeatIntervalS = 0
	}
	if m := p.MQTT; m != nil {
		switch {
		case strings.TrimSpace(m.Host) == "":
			log.Warnf("provision (%s): mqtt block ignored - host missing", source)
			p.MQTT = nil
		case m.Port < 1 || m.Port > 65535:
			log.Warnf("provision (%s): mqtt block ignored - port %d is not 1 to 65535", source, m.Port)
			p.MQTT = nil
		}
	}
}

// mqttCfg: the MQTT configuration from the bundle's broker access and device, and the node-local settings of the local
// file (or their defaults).
func (m *ProvisionMQTT) mqttCfg(local MQTTCfg, node string) MQTTCfg {
	c := MQTTCfg{
		Host: m.Host, Port: m.Port, TLS: m.TLS, Username: m.Username, Password: m.Password,
		DeviceID: m.DeviceID, DeviceName: m.DeviceName, Manufacturer: m.Manufacturer, Model: m.Model,
		// node-local: only this machine knows them, and the router cannot set them (ADR-0190)
		DiscoveryPrefix: local.DiscoveryPrefix, IntervalS: local.IntervalS, OllamaURL: local.OllamaURL,
		AliasModel: local.AliasModel, SttChild: local.SttChild, SttFallbackPort: local.SttFallbackPort,
		EntityLanguage: local.EntityLanguage,
	}
	mqttDefaults(&c, node)
	return c
}

func provisionPath(dir string) string { return filepath.Join(dir, "provisioned.json") }

func loadProvision(dir string, log *Logger) (*Provision, error) {
	raw, err := os.ReadFile(provisionPath(dir))
	if err != nil {
		return nil, err
	}
	plain, err := unprotectBytes(raw)
	if err != nil {
		return nil, err
	}
	return decodeProvision(plain, log, "provisioned.json")
}

func saveProvision(dir string, p *Provision) error {
	plain, err := json.Marshal(p)
	if err != nil {
		return err
	}
	blob, err := protectBytes(plain)
	if err != nil {
		return err
	}
	return os.WriteFile(provisionPath(dir), blob, 0o600)
}

func (p *Provision) equal(o *Provision) bool {
	a, _ := json.Marshal(p)
	b, _ := json.Marshal(o)
	return string(a) == string(b)
}
