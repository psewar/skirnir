package main

import (
	"fmt"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"runtime"
	"sort"
	"strings"

	"gopkg.in/yaml.v3"
)

// Config is the agent's local configuration file (YAML). Since the tunnel with key identity
// a node only needs router.url; the agent reports Name, GPU, MAC itself, and the Router provisions MQTT access and intervals
// after release. Local settings here override the provisioned ones.
type Config struct {
	Node        string `yaml:"node"` // leer = Hostname (klein)
	Router      RouterCfg
	MQTT        MQTTCfg                 // optional: local override (Host set) or enabled: false
	SecretStore SecretStoreCfg          `yaml:"secret_store"` // optional: only for mqtt.password_secret (Universal-Auth-API)
	Health      struct{ Listen string } `yaml:"health"`
	Logging     LogCfg
	Children    []ChildSpec `yaml:"children"`
	// ChildrenDataDir (Windows, agent 0.42.0, ADR-0181): the children's data folder when it is not next to the agent's
	// (<data folder>-children, ADR-0091), e.g. on another drive for the models. Empty = the default.
	ChildrenDataDir string `yaml:"children_data_dir"`
	Install         InstallCfg
	OllamaProxy     ProxyCfg        `yaml:"ollama_proxy"`
	Tunnel          TunnelCfg       `yaml:"tunnel"`
	GPU             GPUCfg          `yaml:"gpu"`           // gpu.probe: auto | nvidia | none (gpu.go, agent 0.36.0, ADR-0102)
	Game            GameCfg         `yaml:"game"`          // game.enabled: game detection (game.go, agent 0.36.0, ADR-0103)
	GPUZ            GPUZCfg         `yaml:"gpuz"`          // GPU-Z-Sensoren als Zusatzquelle (Windows), Standard an
	GPUGuard        GuardCfg        `yaml:"gpu_guard"`     // GPU guard: Power limit, high-load stage, warnings (guard.go), enabled by default
	Update          UpdateCfg       `yaml:"update"`        // Self-update via the Router (updater.go): operator's public_key, enabled
	OllamaUpdate    OllamaUpdateCfg `yaml:"ollama_update"` // Ollama update via the Router (ollamaupdate.go, 0.12.0): enabled, source
	path            string          // Path of the loaded file (for restart after an update)
	Identity        struct {
		Dir string `yaml:"dir"`
	} `yaml:"identity"`
}

// TunnelCfg: outgoing persistent connection to the Router, through which the Router calls Ollama. Since 0.9.1 the only way
// (the HTTP-Heartbeat with token and `tunnel.enabled` are gone).
type TunnelCfg struct {
	Upstream string `yaml:"upstream"`
	// UpstreamAPI: which API the upstream speaks. "ollama" (default) or "openai" for an OpenAI-compatible inference server
	// (/v1/models, /v1/chat/completions) such as Strata. With "openai" the agent reports the server's models from
	// /v1/models in the OLLAMA frame and tells the router in its facts, so the router sends chat requests in OpenAI form.
	// "llama-server" (agent 0.44.0, ADR-0187) is llama.cpp's server: OpenAI-shaped like "openai" everywhere, and in its
	// router mode (started without -m) the agent reports that it loads and unloads single models (OLLAMA model_load_api)
	// and forwards POST /models/load and /models/unload to it, so the router frees the card model by model.
	UpstreamAPI string `yaml:"upstream_api"`
	// UpstreamChild: the child (children[].name) that runs an OpenAI-compatible upstream. With it the router may stop the
	// server to free the GPU while the node is busy (a game) and start it again when the node is free (upstream_hold.go).
	// An OpenAI server cannot unload its model the way Ollama does, so without this a busy node keeps the card full.
	// A llama-server in router mode unloads models itself on the router's request; the router then does not stop it.
	UpstreamChild string `yaml:"upstream_child"`
	// UpstreamFallback (agent 0.23.0): an Ollama child that serves while the upstream is held for a game. Without it the
	// node has nothing to offer during a game; with it the small busy_ok models (voice assistant) keep running.
	UpstreamFallback *FallbackCfg `yaml:"upstream_fallback"`
	// UpstreamProfile (agent 0.40.0, ADR-0172): what the heartbeat reports about the configuration upstream_child was
	// started with - a label, the values of listed start arguments, each of its declared kind (number, flag, listed
	// words), and a keyed digest (upstreamprofile.go). nil = nothing.
	UpstreamProfile *UpstreamProfileCfg `yaml:"upstream_profile"`
	Routes          []RouteCfg          `yaml:"routes"` // optional: additional local services by path (routes.go); empty = all to upstream
}

// FallbackCfg: tunnel.upstream_fallback (upstream_hold.go). The child is stopped while the OpenAI-compatible upstream
// runs and started while it is held, so the two never share the card.
type FallbackCfg struct {
	Child    string `yaml:"child"`    // children[].name of an Ollama child
	Upstream string `yaml:"upstream"` // loopback URL of that Ollama, default http://127.0.0.1:11434
	// MaxRAMPercent (agent 0.26.0): the agent starts the held upstream only if the RAM in use plus the upstream's measured
	// need stays at or below this share of the RAM; otherwise it stays held and reports upstream_blocked. Default 90,
	// 0 = no check. Trigger 2026-10-24: Strata started at 98 % RAM, a bluescreen followed seconds later.
	MaxRAMPercent *int `yaml:"max_ram_percent"`
}

const defaultMaxRAMPercent = 90

// Values of tunnel.upstream_api.
const (
	upstreamOllama      = "ollama"
	upstreamOpenAI      = "openai"
	upstreamLlamaServer = "llama-server" // ADR-0187: OpenAI-shaped; in router mode it loads and unloads single models
)

// openAICompatible: the upstream is an OpenAI-compatible server (chat as /v1/chat/completions, models from /v1/models),
// not Ollama. True for openai and llama-server; every place that treats such a server differently from Ollama asks this.
func openAICompatible(api string) bool {
	return api == upstreamOpenAI || api == upstreamLlamaServer
}

// RouteCfg: a path that the tunnel routes to another local service instead of Ollama (e.g. the Reranker).
type RouteCfg struct {
	Name     string   `yaml:"name"`     // Schluessel im Heartbeat-Feld routes
	Path     string   `yaml:"path"`     // exact match with the request path (without query)
	Methods  []string `yaml:"methods"`  // erlaubte Methoden; andere bekommen 405
	Upstream string   `yaml:"upstream"` // loopback only: http://127.0.0.1:<port> or http://[::1]:<port>
	Health   string   `yaml:"health"`   // Path of the health check on the upstream, every 5 s
	// Service: what this route offers the router as a service (ADR-0184); nil = a plain route (the reranker's until now).
	// The agent reports it next to the route's health in the heartbeat; forwarding does not depend on it.
	Service *RouteService `yaml:"service"`
}

// RouteService: the service a tunnel route offers (ADR-0184). Kind says what it is (tts, stt, rerank, ...); the router knows
// how to use a kind and ignores one it does not know. Compat is the operator's statement "these nodes give the same result"
// (engine, model, voices): the router fails over within a session only between nodes with an equal value (ADR-0185).
type RouteService struct {
	Kind   string `yaml:"kind" json:"kind"`
	Compat string `yaml:"compat" json:"compat"`
}

// GPUZCfg: GPU-Z-Shared-Memory als Zusatzquelle (Speichertemperatur, Hot Spot, Spannung, 16-Pin-Leistung). Standard an;
// if GPU-Z is not running, nothing happens. `enabled: false` disables the reader entirely.
// GPUCfg: which GPU the agent measures (ADR-0102). "auto" (default) looks for an NVIDIA GPU as before and, where none is
// found (no NVML and no nvidia-smi), runs without one and reports gpu_present: false; "nvidia" requires it and refuses to
// start without it (the behaviour before agent 0.36.0); "none" does not look at all.
type GPUCfg struct {
	Probe string `yaml:"probe"`
}

const (
	gpuProbeAuto   = "auto"
	gpuProbeNvidia = "nvidia"
	gpuProbeNone   = "none"
)

// GameCfg: game detection (ADR-0103). Default on where the platform detects games (Windows) and off elsewhere, so an
// existing configuration behaves as before; enabled: false switches it off on a Windows machine that never plays.
type GameCfg struct {
	Enabled *bool `yaml:"enabled"`
}

func (g *GameCfg) on() bool {
	return g.Enabled == nil && gameScanSupported || g.Enabled != nil && *g.Enabled
}

type GPUZCfg struct {
	Enabled *bool `yaml:"enabled"`
}

func (g *GPUZCfg) on() bool { return g.Enabled == nil || *g.Enabled }

// ProxyCfg: TLS front-end before local Ollama (Opt-in, alternative without tunnel).
type ProxyCfg struct {
	Enabled      *bool  `yaml:"enabled"`
	Listen       string `yaml:"listen"`
	Upstream     string `yaml:"upstream"`
	CertDir      string `yaml:"cert_dir"`
	RequireToken *bool  `yaml:"require_token"`
}

func (p *ProxyCfg) on() bool           { return p.Enabled != nil && *p.Enabled }
func (p *ProxyCfg) requireToken() bool { return p.RequireToken == nil || *p.RequireToken }

type RouterCfg struct {
	URL    string `yaml:"url"`
	Token  string `yaml:"token"`   // only for the TLS front-end (ollama_proxy: X-Router-Token)
	CAFile string `yaml:"ca_file"` // PEM with a private CA the router's certificate is issued by (ADR-0070); empty = system trust store
	// AllowPlainHTTP (agent 0.44.2, ADR-0192): why url may be http://, e.g. "router on loopback for a local test". Empty =
	// only https:// is accepted: over http:// the tunnel carries prompts, answers and the node's login unencrypted, and
	// anyone on the path can pose as the router.
	AllowPlainHTTP string `yaml:"allow_plain_http"`
	// KeyExchange (agent 0.45.0, ADR-0208): hybrid_preferred (default, empty) = Go's TLS default, hybrid post-quantum
	// X25519MLKEM768 first with a classical fallback for a router without ML-KEM; hybrid_required = the hybrid groups only,
	// so the tunnel and update downloads refuse a router (or reverse proxy) that cannot do them (routertls.go).
	KeyExchange string `yaml:"key_exchange"`
}

// validateRouterURL (ADR-0192): router.url is https:// with a host; http:// only when router.allow_plain_http states why.
func validateRouterURL(r RouterCfg) error {
	u, err := url.Parse(r.URL)
	if err != nil || u.Opaque != "" || u.Hostname() == "" || (u.Scheme != "https" && u.Scheme != "http") {
		return fmt.Errorf("router.url: %q is not an https:// URL with a host (e.g. https://router.example.net:11435)", r.URL)
	}
	if u.Scheme == "http" && strings.TrimSpace(r.AllowPlainHTTP) == "" {
		return fmt.Errorf("router.url: %q is plain http: the tunnel would carry prompts, answers and the node's login unencrypted, "+
			"and anyone on the path could pose as the router. Use https:// (router.ca_file for a private CA), or state the reason "+
			"in router.allow_plain_http", r.URL)
	}
	return nil
}

// plainHTTP: router.url is http:// (accepted only with router.allow_plain_http).
func (r RouterCfg) plainHTTP() bool {
	u, err := url.Parse(r.URL)
	return err == nil && u.Scheme == "http"
}

// MQTTCfg is the local mqtt block (YAML) and the configuration the MQTT module runs with. The router's bundle is not
// decoded into it: it has its own type with only the fields the router sends (ProvisionMQTT, ADR-0190), and
// ProvisionMQTT.mqttCfg adds the node-local settings from here.
type MQTTCfg struct {
	Enabled         *bool   `yaml:"enabled"`
	Host            string  `yaml:"host"`
	Port            int     `yaml:"port"`
	TLS             bool    `yaml:"tls"`
	Username        string  `yaml:"username"`
	Password        string  `yaml:"password"`
	PasswordSecret  string  `yaml:"password_secret"` // Key in Secret-Store (local only)
	DeviceID        string  `yaml:"device_id"`
	DeviceName      string  `yaml:"device_name"`
	Manufacturer    string  `yaml:"manufacturer"`
	Model           string  `yaml:"model"`
	DiscoveryPrefix string  `yaml:"discovery_prefix"`  // node-local
	IntervalS       float64 `yaml:"interval_s"`        // node-local: 1 to 3600 s, 0 = 30 s
	OllamaURL       string  `yaml:"ollama_url"`        // node-local: http(s) URL with a host
	AliasModel      string  `yaml:"alias_model"`       // node-local
	SttChild        string  `yaml:"stt_child"`         // node-local
	SttFallbackPort int     `yaml:"stt_fallback_port"` // node-local
	// EntityLanguage: language of the Home Assistant entity names, "de" (default, the names before agent 0.36.0) or "en".
	// Only the display names change; unique_id and entity ID stay, so history and automations keep working. Node-local:
	// the router does not provision it.
	EntityLanguage string `yaml:"entity_language"`
}

const (
	entityLanguageDE = "de"
	entityLanguageEN = "en"
)

// SecretStoreCfg: access to a Secret-Store with Universal-Auth-API (Client-ID/-Secret -> Token -> Secret per key).
type SecretStoreCfg struct {
	Domain       string `yaml:"domain"`
	ProjectID    string `yaml:"project_id"`
	Environment  string `yaml:"environment"`
	SecretPath   string `yaml:"secret_path"`
	ClientID     string `yaml:"client_id"`
	ClientSecret string `yaml:"client_secret"`
}

type LogCfg struct {
	Dir        string `yaml:"dir"`
	MaxSizeMB  int    `yaml:"max_size_mb"`
	MaxBackups int    `yaml:"max_backups"`
	Debug      bool   `yaml:"debug"`
}

// ChildSpec describes a monitored child process (e.g. the Wyoming-STT-Server).
type ChildSpec struct {
	Name          string   `yaml:"name"`
	Enabled       *bool    `yaml:"enabled"`
	Cmd           string   `yaml:"cmd"`
	Args          []string `yaml:"args"`
	Cwd           string   `yaml:"cwd"`
	Env           []string `yaml:"env"`
	HealthTCPPort int      `yaml:"health_tcp_port"`
	StartupGraceS float64  `yaml:"startup_grace_s"`
	// UserWritableReason (ADR-0085): the child starts although someone besides the system and the administrators could
	// change its program (childpath.go); the reason stays visible in the status and the log. Empty = such a child is refused.
	UserWritableReason string `yaml:"user_writable_reason"`
	// RunAs (ADR-0088, Windows): the identity the child runs as. "" or "localservice" = NT AUTHORITY\LOCAL SERVICE; "system"
	// = the agent's LocalSystem, only with RunAsReason (it stays visible in the status and the log). Other platforms: the
	// agent's own account (ADR-0084); the key must stay empty there.
	RunAs       string `yaml:"run_as"`
	RunAsReason string `yaml:"run_as_reason"`
	// ReadPaths / WritePaths (ADR-0088, Windows): folders or files the child needs that its command line, cwd and env do
	// not name (for example models listed in a file the child reads). The agent grants them to LOCAL SERVICE before the start.
	ReadPaths  []string `yaml:"read_paths"`
	WritePaths []string `yaml:"write_paths"`
	// HAEntity (agent 0.43.0, ADR-0183): a binary_sensor in Home Assistant, ON while the child runs and its health check
	// passes, so an automation can switch to a fallback when the service is gone. nil = no entity.
	HAEntity *ChildEntityCfg `yaml:"ha_entity"`
}

// ChildEntityCfg: the Home Assistant service entity of one child (ADR-0183).
type ChildEntityCfg struct {
	Name string `yaml:"name"` // display name in Home Assistant (required)
	Icon string `yaml:"icon"` // Material Design icon, default mdi:application-cog
}

// InstallCfg is only read by the install/uninstall/apply-rules verbs (Windows).
type InstallCfg struct {
	ServiceName       string   `yaml:"service_name"`
	DisplayName       string   `yaml:"display_name"`
	Description       string   `yaml:"description"`
	Account           string   `yaml:"account"` // "" = LocalSystem, otherwise e.g. NT SERVICE\SkirnirAgent
	GrantRead         []string `yaml:"grant_read"`
	GrantModify       []string `yaml:"grant_modify"`
	AllowControlUsers []string `yaml:"allow_control_users"`
	Firewall          []struct {
		Name    string   `yaml:"name"`
		Port    int      `yaml:"port"`
		Program string   `yaml:"program"`
		Remote  []string `yaml:"remote"` // erlaubte Quell-IPs (leer = alle)
	} `yaml:"firewall"`
}

// Rename 2026-09-25 (0.11.0): ollama-router-agent -> skirnir-agent. An old installation remains readable until `setup`
// has moved it - even after a self-update under the old filename.
const (
	legacyConfigPathWindows = `C:\ProgramData\ollama-router-agent\config.yaml`
	legacyConfigPathOther   = "/etc/ollama-router-agent/config.yaml"
	legacyServiceName       = "OllamaRouterAgent"
)

// defaultConfigPath: Windows ProgramData, otherwise /etc; if the new file is missing and the old one exists, the old one applies.
var defaultConfigPath = func() string {
	p, legacy := "/etc/skirnir-agent/config.yaml", legacyConfigPathOther
	if runtime.GOOS == "windows" {
		p, legacy = `C:\ProgramData\skirnir-agent\config.yaml`, legacyConfigPathWindows
	}
	if _, err := os.Stat(p); err != nil {
		if _, err := os.Stat(legacy); err == nil || os.IsPermission(err) { // "no access" means: present (Control users must not read)
			return legacy
		}
	}
	return p
}()

func loadConfig(path string) (*Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var c Config
	if err := yaml.Unmarshal(raw, &c); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	unknown, err := unknownTopLevelKeys(raw)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	if len(unknown) > 0 {
		return nil, fmt.Errorf("%s: unknown top-level key(s) %s: not read by this agent (misspelt, or retired in an earlier version); known keys: %s",
			path, strings.Join(unknown, ", "), strings.Join(sortedKeys(knownTopLevelKeys()), ", "))
	}
	c.path = path
	c.applyDefaults()
	if err := c.validate(); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return &c, nil
}

// knownTopLevelKeys: the YAML names of Config's fields, derived from the struct so that a new block needs no second
// list.
func knownTopLevelKeys() map[string]bool { return yamlKeys(reflect.TypeOf(Config{})) }

// yamlKeys: the YAML names of a struct's fields. yaml.v3 names a field without a tag by its lower-cased Go name.
func yamlKeys(t reflect.Type) map[string]bool {
	keys := map[string]bool{}
	for i := 0; i < t.NumField(); i++ {
		f := t.Field(i)
		if !f.IsExported() {
			continue
		}
		name, _, _ := strings.Cut(f.Tag.Get("yaml"), ",")
		if name == "-" {
			continue
		}
		if name == "" {
			name = strings.ToLower(f.Name)
		}
		keys[name] = true
	}
	return keys
}

// unknownTopLevelKeys: keys of the file's top-level mapping that no Config field reads, in file order. yaml.v3 ignores
// them silently, so a misspelt or retired block would leave its settings unused without a word (ADR-0051). Nested
// keys are not checked: retired nested keys such as tunnel.enabled stay harmless leftovers.
func unknownTopLevelKeys(raw []byte) ([]string, error) {
	var doc yaml.Node
	if err := yaml.Unmarshal(raw, &doc); err != nil {
		return nil, err
	}
	if len(doc.Content) == 0 || doc.Content[0].Kind != yaml.MappingNode {
		return nil, nil // empty file or no mapping: validate() reports what is missing
	}
	known := knownTopLevelKeys()
	var unknown []string
	m := doc.Content[0].Content
	for i := 0; i+1 < len(m); i += 2 {
		if m[i].Tag == "!!merge" {
			continue // YAML merge key (<<): its content is merged into the mapping, not a key of its own
		}
		if !known[m[i].Value] {
			unknown = append(unknown, fmt.Sprintf("%q", m[i].Value))
		}
	}
	return unknown, nil
}

func sortedKeys(m map[string]bool) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func (c *Config) applyDefaults() {
	if c.Node == "" {
		if h, err := os.Hostname(); err == nil {
			c.Node = strings.ToLower(h)
		}
	}
	// Base folder for identity/logs/tls: the folder of the loaded Config, not the default path - otherwise a
	// test run with --config X shares the identity and provisioning of the service (Review 2026-09-25)
	base := filepath.Dir(defaultConfigPath)
	if c.path != "" {
		if abs, err := filepath.Abs(c.path); err == nil {
			base = filepath.Dir(abs)
		}
	}
	if c.Identity.Dir == "" {
		c.Identity.Dir = filepath.Join(base, "identity")
	}
	if c.MQTT.Host != "" {
		mqttDefaults(&c.MQTT, c.Node)
	}
	if c.SecretStore.Environment == "" {
		c.SecretStore.Environment = "prod"
	}
	if c.SecretStore.SecretPath == "" {
		c.SecretStore.SecretPath = "/"
	}
	if c.Health.Listen == "" {
		c.Health.Listen = "127.0.0.1:10398"
	}
	if c.Logging.Dir == "" {
		c.Logging.Dir = filepath.Join(base, "logs")
	}
	if c.Logging.MaxSizeMB <= 0 {
		c.Logging.MaxSizeMB = 5
	}
	if c.Logging.MaxBackups <= 0 {
		c.Logging.MaxBackups = 10
	}
	for i := range c.Children {
		if c.Children[i].StartupGraceS <= 0 {
			c.Children[i].StartupGraceS = 90
		}
	}
	px := &c.OllamaProxy
	if px.Listen == "" {
		px.Listen = "0.0.0.0:11443"
	}
	if px.Upstream == "" {
		px.Upstream = "http://127.0.0.1:11434"
	}
	if px.CertDir == "" {
		px.CertDir = filepath.Join(base, "tls")
	}
	if c.Tunnel.Upstream == "" {
		c.Tunnel.Upstream = px.Upstream
	}
	if c.Tunnel.UpstreamAPI == "" {
		c.Tunnel.UpstreamAPI = upstreamOllama
	}
	if c.GPU.Probe == "" {
		c.GPU.Probe = gpuProbeAuto
	}
	if fb := c.Tunnel.UpstreamFallback; fb != nil {
		if fb.Upstream == "" {
			fb.Upstream = "http://127.0.0.1:11434"
		}
		fb.Upstream = strings.TrimRight(fb.Upstream, "/")
		if fb.MaxRAMPercent == nil {
			p := defaultMaxRAMPercent
			fb.MaxRAMPercent = &p
		}
	}
	for i := range c.Tunnel.Routes {
		r := &c.Tunnel.Routes[i]
		r.Upstream = strings.TrimRight(r.Upstream, "/")
		for j := range r.Methods {
			r.Methods[j] = strings.ToUpper(strings.TrimSpace(r.Methods[j]))
		}
	}
	in := &c.Install
	if in.ServiceName == "" {
		in.ServiceName = "SkirnirAgent"
	}
	if in.DisplayName == "" {
		in.DisplayName = "Skirnir Agent" // Display name (services.msc); the technical name SkirnirAgent remains
	}
	if in.Description == "" {
		in.Description = "Skirnir Agent: tunnel to the router with GPU heartbeat and GPU guard, MQTT device for Home Assistant, supervision of local AI services (Ollama, STT)."
	}
}

// mqttDefaults fills gaps in an MQTT configuration (local or provisioned by the Router).
func mqttDefaults(m *MQTTCfg, node string) {
	if m.Port == 0 {
		m.Port = 1883
		if m.TLS {
			m.Port = 8883
		}
	}
	if m.DiscoveryPrefix == "" {
		m.DiscoveryPrefix = "homeassistant"
	}
	if m.IntervalS == 0 { // a negative value stays, so validate() refuses it instead of it turning silently into 30
		m.IntervalS = mqttIntervalDefaultS
	}
	if m.OllamaURL == "" {
		m.OllamaURL = "http://127.0.0.1:11434"
	}
	// AliasModel remains empty if not set: no alias entities. Set locally in mqtt.alias_model (e.g. "assist:latest").
	if m.SttChild == "" {
		m.SttChild = "stt"
	}
	if m.SttFallbackPort == 0 {
		m.SttFallbackPort = 10300
	}
	if m.DeviceID == "" {
		m.DeviceID = strings.ReplaceAll(strings.ToLower(node), "-", "_")
	}
	if m.DeviceName == "" {
		m.DeviceName = node
	}
}

// childDirs: the agent's data folder (the configuration's folder, absolute) and the children's data folder (ADR-0091,
// ADR-0181).
func (c *Config) childDirs() childDirs {
	data := filepath.Dir(c.path)
	if abs, err := filepath.Abs(c.path); err == nil {
		data = filepath.Dir(abs)
	}
	return childDirsFor(data, c.ChildrenDataDir)
}

func (c *Config) validate() error {
	if c.Node == "" {
		return fmt.Errorf("node missing and host name not available")
	}
	if c.Router.URL == "" {
		return fmt.Errorf("router.url missing")
	}
	if err := validateRouterURL(c.Router); err != nil {
		return err
	}
	if _, err := routerTLSConfig(c.Router.CAFile, c.Router.KeyExchange); err != nil {
		return err
	}
	// ADR-0213: the ML-DSA keys are the second half of a hybrid signature; check them at load, not at the first order
	if _, err := c.Update.trustedMLDSAKeys(); err != nil {
		return err
	}
	if len(c.Update.MLDSAPublicKeys) > 0 && c.Update.PublicKey == "" && len(c.Update.PublicKeys) == 0 {
		return fmt.Errorf("update.mldsa_public_keys is set but update.public_key is not: the update signature is hybrid " +
			"(Ed25519 and ML-DSA-65), and the agent would refuse every order")
	}
	if c.Router.KeyExchange == keyExchangeRequired && c.Router.plainHTTP() { // ADR-0208: nothing to require over ws://
		return fmt.Errorf("router.key_exchange: hybrid_required needs an https:// router.url; over http:// (router.allow_plain_http) " +
			"the tunnel has no key exchange at all")
	}
	if c.MQTT.on() && c.MQTT.Host != "" { // only check local MQTT-Config if set (otherwise the Router provisions it)
		if c.MQTT.Password == "" && c.MQTT.PasswordSecret == "" {
			return fmt.Errorf("mqtt.password or mqtt.password_secret missing")
		}
		if c.MQTT.PasswordSecret != "" && (c.SecretStore.ProjectID == "" || c.SecretStore.ClientID == "" || c.SecretStore.ClientSecret == "") {
			return fmt.Errorf("mqtt.password_secret set, but secret_store.project_id/client_id/client_secret missing")
		}
		if c.MQTT.PasswordSecret != "" && !strings.HasPrefix(c.SecretStore.Domain, "https://") {
			return fmt.Errorf("secret_store.domain missing or not an https:// URL (this used to be a silent placeholder)")
		}
	}
	if c.OllamaProxy.on() && c.OllamaProxy.requireToken() && c.Router.Token == "" {
		return fmt.Errorf("ollama_proxy.enabled needs router.token (or ollama_proxy.require_token: false) - otherwise Ollama would be open to the LAN")
	}
	if c.Tunnel.UpstreamAPI != upstreamOllama && !openAICompatible(c.Tunnel.UpstreamAPI) {
		return fmt.Errorf("tunnel.upstream_api: %q is not ollama, openai or llama-server", c.Tunnel.UpstreamAPI)
	}
	if c.GPU.Probe != gpuProbeAuto && c.GPU.Probe != gpuProbeNvidia && c.GPU.Probe != gpuProbeNone {
		return fmt.Errorf("gpu.probe: %q is not auto, nvidia or none", c.GPU.Probe)
	}
	if l := c.MQTT.EntityLanguage; l != "" && l != entityLanguageDE && l != entityLanguageEN {
		return fmt.Errorf("mqtt.entity_language: %q is not de or en", l)
	}
	if err := validateMQTTNodeLocal(c.MQTT); err != nil {
		return err
	}
	if err := validateChildrenDataDir(c.ChildrenDataDir, c.childDirs().data, runtime.GOOS); err != nil {
		return err
	}
	seen := map[string]bool{}
	entityOf := map[string]string{} // object ID of a child service entity -> child
	for _, ch := range c.Children {
		if ch.Name == "" || ch.Cmd == "" {
			return fmt.Errorf("children: name and cmd are required")
		}
		if seen[ch.Name] {
			return fmt.Errorf("children: duplicate name %q", ch.Name)
		}
		seen[ch.Name] = true
		if err := validateRunAs(ch, runtime.GOOS); err != nil {
			return err
		}
		if err := validateChildEntity(ch, entityOf); err != nil {
			return err
		}
	}
	if uc := c.Tunnel.UpstreamChild; uc != "" {
		if !openAICompatible(c.Tunnel.UpstreamAPI) {
			return fmt.Errorf("tunnel.upstream_child needs tunnel.upstream_api: openai or llama-server (Ollama unloads models itself)")
		}
		if !seen[uc] {
			return fmt.Errorf("tunnel.upstream_child: %q is not a child (children[].name)", uc)
		}
	}
	if err := c.validateFallback(); err != nil {
		return err
	}
	if err := validateUpstreamProfile(c); err != nil {
		return err
	}
	return validateRoutes(c.Tunnel.Routes)
}

// validateMQTTNodeLocal (ADR-0190): the node-local MQTT settings apply with a local broker and with the one the router
// provisions, and the router can no longer set them, so this check is their only gate - also without mqtt.host.
func validateMQTTNodeLocal(m MQTTCfg) error {
	if s := m.IntervalS; s != 0 && !(s >= mqttIntervalMinS && s <= mqttIntervalMaxS) {
		return fmt.Errorf("mqtt.interval_s: %v - %d to %d seconds, or leave it out for the default %d", s, mqttIntervalMinS, mqttIntervalMaxS, mqttIntervalDefaultS)
	}
	if m.OllamaURL != "" && !httpURLWithHost(m.OllamaURL) {
		return fmt.Errorf("mqtt.ollama_url: %q is not an http:// or https:// URL with a host (e.g. http://127.0.0.1:11434)", m.OllamaURL)
	}
	return nil
}

// httpURLWithHost: an absolute http(s) URL that names a host.
func httpURLWithHost(s string) bool {
	u, err := url.Parse(s)
	return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Opaque == "" && u.Hostname() != ""
}

// validateChildEntity (ADR-0183): a child's Home Assistant entity needs a display name, and two children must not map to
// the same object ID (it becomes the unique_id in Home Assistant; "tts-a" and "tts_a" would share one entity).
func validateChildEntity(ch ChildSpec, entityOf map[string]string) error {
	if ch.HAEntity == nil {
		return nil
	}
	if strings.TrimSpace(ch.HAEntity.Name) == "" {
		return fmt.Errorf("children[%s].ha_entity: name is required", ch.Name)
	}
	id := childEntityObjID(ch.Name)
	if other, ok := entityOf[id]; ok {
		return fmt.Errorf("children[%s].ha_entity: the entity %s is already child %q's; rename one of the children", ch.Name, id, other)
	}
	entityOf[id] = ch.Name
	return nil
}

// validateFallback: tunnel.upstream_fallback needs a held upstream to stand in for, an enabled Ollama child of its own
// and a loopback URL.
func (c *Config) validateFallback() error {
	fb := c.Tunnel.UpstreamFallback
	if fb == nil {
		return nil
	}
	if c.Tunnel.UpstreamChild == "" {
		return fmt.Errorf("tunnel.upstream_fallback needs tunnel.upstream_child (it serves while that child is held)")
	}
	if fb.Child == c.Tunnel.UpstreamChild {
		return fmt.Errorf("tunnel.upstream_fallback.child: %q is the upstream child itself", fb.Child)
	}
	var spec *ChildSpec
	for i := range c.Children {
		if c.Children[i].Name == fb.Child {
			spec = &c.Children[i]
		}
	}
	if spec == nil {
		return fmt.Errorf("tunnel.upstream_fallback.child: %q is not a child (children[].name)", fb.Child)
	}
	if !spec.on() {
		return fmt.Errorf("tunnel.upstream_fallback.child: %q is disabled (enabled: false); the agent starts it only while the upstream is held", fb.Child)
	}
	if !isOllamaExe(spec.Cmd) {
		return fmt.Errorf("tunnel.upstream_fallback.child: %q does not run ollama (cmd %q)", fb.Child, spec.Cmd)
	}
	if !loopbackUpstream(fb.Upstream) {
		return fmt.Errorf("tunnel.upstream_fallback.upstream: %q is not a loopback URL (only http://127.0.0.1:<port> or http://[::1]:<port>)", fb.Upstream)
	}
	if p := *fb.MaxRAMPercent; p != 0 && (p < 50 || p > 99) {
		return fmt.Errorf("tunnel.upstream_fallback.max_ram_percent: %d - 50 to 99, or 0 for no check", p)
	}
	return nil
}

var (
	routeNameRe = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]*$`)
	// Service kind and compat (ADR-0184): short, printable, no spaces; they travel in the heartbeat and show in the router's UI.
	serviceKindRe   = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`)
	serviceCompatRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}$`)
	httpMethods     = map[string]bool{"GET": true, "HEAD": true, "POST": true, "PUT": true, "PATCH": true, "DELETE": true, "OPTIONS": true}
)

// validateRoutes: tunnel.routes may only point to this machine. An upstream on the network would make the tunnel a path from the
// Router to foreign services; therefore the Config fails to load, instead of silently omitting the route.
func validateRoutes(routes []RouteCfg) error {
	names, paths := map[string]bool{}, map[string]bool{}
	for _, r := range routes {
		if !routeNameRe.MatchString(r.Name) {
			return fmt.Errorf("tunnel.routes: name %q missing or invalid (a-z, 0-9, _ and -)", r.Name)
		}
		if names[r.Name] {
			return fmt.Errorf("tunnel.routes: duplicate name %q", r.Name)
		}
		names[r.Name] = true
		if !strings.HasPrefix(r.Path, "/") || strings.ContainsAny(r.Path, "?#") {
			return fmt.Errorf("tunnel.routes[%s]: path %q must start with / and must not contain a query", r.Name, r.Path)
		}
		if paths[r.Path] {
			return fmt.Errorf("tunnel.routes[%s]: duplicate path %q", r.Name, r.Path)
		}
		paths[r.Path] = true
		if len(r.Methods) == 0 {
			return fmt.Errorf("tunnel.routes[%s]: methods missing", r.Name)
		}
		for _, m := range r.Methods {
			if !httpMethods[m] {
				return fmt.Errorf("tunnel.routes[%s]: unknown method %q", r.Name, m)
			}
		}
		if !loopbackUpstream(r.Upstream) {
			return fmt.Errorf("tunnel.routes[%s]: upstream %q is not a loopback URL (only http://127.0.0.1:<port> or http://[::1]:<port>)", r.Name, r.Upstream)
		}
		if !strings.HasPrefix(r.Health, "/") || strings.ContainsAny(r.Health, "#") {
			return fmt.Errorf("tunnel.routes[%s]: health %q must be a path (e.g. /health)", r.Name, r.Health)
		}
		if sv := r.Service; sv != nil {
			if !serviceKindRe.MatchString(sv.Kind) {
				return fmt.Errorf("tunnel.routes[%s]: service.kind %q missing or invalid (a-z first, then a-z, 0-9, _ and -, at most 32)", r.Name, sv.Kind)
			}
			if !serviceCompatRe.MatchString(sv.Compat) {
				return fmt.Errorf("tunnel.routes[%s]: service.compat %q missing or invalid (letters, digits and . _ : + -, at most 64)", r.Name, sv.Compat)
			}
		}
	}
	return nil
}

// loopbackUpstream: http(s) on 127.0.0.1 or ::1, without path, query and credentials. "localhost" does not count: the name
// goes through name resolution and may land elsewhere.
func loopbackUpstream(s string) bool {
	u, err := url.Parse(s)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil || u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
		return false
	}
	ip := net.ParseIP(u.Hostname())
	return ip != nil && (ip.Equal(net.IPv4(127, 0, 0, 1)) || ip.Equal(net.IPv6loopback))
}

func (m *MQTTCfg) on() bool   { return m.Enabled == nil || *m.Enabled }
func (s *ChildSpec) on() bool { return s.Enabled == nil || *s.Enabled }
