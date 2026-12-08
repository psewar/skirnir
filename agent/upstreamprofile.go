package main

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"unicode/utf8"
)

// UpstreamProfile: which configuration the OpenAI-compatible server (tunnel.upstream_child) was last started with, as a
// fact (agent 0.40.0, ADR-0170), sent with the heartbeat as upstream_profile. The same server can run with an expert
// budget or with all experts, with another context or cache type; no answer and no endpoint of the server says which.
//
// Only what the operator declared in tunnel.upstream_profile leaves the node: the label, the values of the listed start
// arguments (nil = not given, "" = given without a value) and a digest of the whole start configuration keyed with a
// secret of this node. Never the raw arguments, the environment or a run file: they can hold keys, tokens, paths and
// addresses. loadConfig refuses a declaration whose names or values look like one of them (validateUpstreamProfile).
type UpstreamProfile struct {
	Label  string             `json:"label,omitempty"`
	Args   map[string]*string `json:"args,omitempty"`
	Digest string             `json:"digest,omitempty"` // absent when a run file could not be read at the start
}

// UpstreamProfileCfg: tunnel.upstream_profile. An empty block ({}) reports the digest alone.
type UpstreamProfileCfg struct {
	Label    string   `yaml:"label"`
	Args     []string `yaml:"args"`
	RunFiles []string `yaml:"run_files"`
}

// The limits of the heartbeat schema (docs/protocol/heartbeat.schema.json, $defs/upstream_profile); the router checks the
// same (poll.note_upstream_profile).
const (
	profileMaxValueLen  = 64
	profileMaxNameLen   = 48
	profileMaxArgs      = 16
	profileMaxRunFiles  = 8
	profileMaxFileBytes = 1 << 20
	profileDigestHexLen = 16
)

var (
	// A value or label: no slash, backslash, space or quote, so no path, URL or address with a scheme.
	profileValueRe = regexp.MustCompile(`^[A-Za-z0-9._,:+=*-]*$`)
	// A run of this many letters and digits looks like a key or a token, not like a setting.
	profileSecretRunRe = regexp.MustCompile(`[A-Za-z0-9]{25,}`)
	// A start argument's name: -x or --name.
	profileNameRe = regexp.MustCompile(`^--?[A-Za-z][A-Za-z0-9._-]*$`)
	// Name parts that say the value is a secret ...
	profileSecretNameParts = []string{"token", "secret", "passw", "apikey", "api-key", "api_key", "auth", "credential", "cookie", "bearer"}
	// ... and words (split at - _ .) that say it is a secret, a path or an address.
	profileUnsafeNameWords = map[string]bool{"key": true, "keys": true, "keyfile": true, "keystore": true, "pass": true,
		"cert": true, "certs": true, "certfile": true, "cafile": true, "host": true, "hostname": true, "addr": true,
		"address": true, "url": true, "uri": true, "endpoint": true, "path": true, "file": true, "filename": true,
		"filepath": true, "logfile": true, "dir": true, "logdir": true, "folder": true}
)

// profileValueProblem: why a label or argument value may not leave the node; "" = it may.
func profileValueProblem(v string) string {
	switch {
	case utf8.RuneCountInString(v) > profileMaxValueLen:
		return fmt.Sprintf("longer than %d characters", profileMaxValueLen)
	case !profileValueRe.MatchString(v):
		return "a character outside A-Z a-z 0-9 . _ , : + = * - (a path, URL, address, space, quote or non-printable character)"
	case profileSecretRunRe.MatchString(v):
		return "more than 24 letters and digits in a row (looks like a key or token)"
	}
	return ""
}

// profileNameProblem: why a start argument's name may not be listed; "" = it may.
func profileNameProblem(name string) string {
	if len(name) > profileMaxNameLen || !profileNameRe.MatchString(name) {
		return fmt.Sprintf("not an option name (-x or --name, at most %d characters from A-Z a-z 0-9 . _ -)", profileMaxNameLen)
	}
	lower := strings.ToLower(name)
	for _, part := range profileSecretNameParts {
		if strings.Contains(lower, part) {
			return fmt.Sprintf("names a secret (contains %q)", part)
		}
	}
	for _, w := range strings.FieldsFunc(lower, func(r rune) bool { return r == '-' || r == '_' || r == '.' }) {
		if profileUnsafeNameWords[w] {
			return fmt.Sprintf("names a secret, a path or an address (word %q)", w)
		}
	}
	return ""
}

// isOptionArg: an element that starts the next option (--x, -x), not a value such as -1 or -.
func isOptionArg(s string) bool {
	if len(s) < 2 || s[0] != '-' {
		return false
	}
	c := s[1]
	return c == '-' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// profileArgs: the values of the listed names in a child's start arguments. --name value or --name=value; the last
// occurrence counts; a name followed by the next option or by nothing was given without a value (""); a name not given
// is nil (the server's default). "--" ends the options.
func profileArgs(names, args []string) map[string]*string {
	out := make(map[string]*string, len(names))
	for _, name := range names {
		var found *string
		for i := 0; i < len(args); i++ {
			a := args[i]
			if a == "--" {
				break
			}
			switch {
			case a == name:
				v := ""
				if i+1 < len(args) && args[i+1] != "--" && !isOptionArg(args[i+1]) {
					v = args[i+1]
					i++
				}
				found = &v
			case strings.HasPrefix(a, name+"="):
				v := a[len(name)+1:]
				found = &v
			}
		}
		out[name] = found
	}
	return out
}

// childSpecByName: the child children[].name == name, or nil.
func childSpecByName(children []ChildSpec, name string) *ChildSpec {
	for i := range children {
		if children[i].Name == name {
			return &children[i]
		}
	}
	return nil
}

// validateUpstreamProfile: tunnel.upstream_profile may only declare what is safe to leave the node. Checked when the
// configuration loads, so an unsafe declaration never starts; the start arguments are part of the configuration, so the
// values checked here are the values the heartbeat carries.
func validateUpstreamProfile(c *Config) error {
	p := c.Tunnel.UpstreamProfile
	if p == nil {
		return nil
	}
	if c.Tunnel.UpstreamChild == "" {
		return fmt.Errorf("tunnel.upstream_profile needs tunnel.upstream_child (the child whose start configuration it describes)")
	}
	if p.Label != "" {
		if why := profileValueProblem(p.Label); why != "" {
			return fmt.Errorf("tunnel.upstream_profile.label: %s; it would leave the node", why)
		}
	}
	if len(p.Args) > profileMaxArgs {
		return fmt.Errorf("tunnel.upstream_profile.args: %d names, at most %d", len(p.Args), profileMaxArgs)
	}
	seen := map[string]bool{}
	for _, name := range p.Args {
		if why := profileNameProblem(name); why != "" {
			return fmt.Errorf("tunnel.upstream_profile.args: %q %s; it is never reported", name, why)
		}
		if seen[name] {
			return fmt.Errorf("tunnel.upstream_profile.args: %q listed twice", name)
		}
		seen[name] = true
	}
	spec := childSpecByName(c.Children, c.Tunnel.UpstreamChild)
	values := profileArgs(p.Args, spec.Args) // upstream_child was checked to name a child before this runs
	for _, name := range p.Args {
		if v := values[name]; v != nil {
			if why := profileValueProblem(*v); why != "" {
				return fmt.Errorf("tunnel.upstream_profile.args: the value of %s in children[%s].args has %s; it would leave the node (leave the name out and say it in the label)",
					name, spec.Name, why)
			}
		}
	}
	if len(p.RunFiles) > profileMaxRunFiles {
		return fmt.Errorf("tunnel.upstream_profile.run_files: %d files, at most %d", len(p.RunFiles), profileMaxRunFiles)
	}
	for _, f := range p.RunFiles {
		if !filepath.IsAbs(f) {
			return fmt.Errorf("tunnel.upstream_profile.run_files: %q is not an absolute path", f)
		}
		st, err := os.Stat(f)
		if err != nil {
			return fmt.Errorf("tunnel.upstream_profile.run_files: %q: %v", f, err)
		}
		if !st.Mode().IsRegular() {
			return fmt.Errorf("tunnel.upstream_profile.run_files: %q is not a regular file", f)
		}
		if st.Size() > profileMaxFileBytes {
			return fmt.Errorf("tunnel.upstream_profile.run_files: %q has %d bytes, at most %d (a run file, not a model)", f, st.Size(), profileMaxFileBytes)
		}
	}
	return nil
}

// upstreamProfiler builds the profile at each start of the upstream child (Supervisor.runOnce).
type upstreamProfiler struct {
	child    string
	label    string
	args     map[string]*string // resolved once: the start arguments are part of the configuration; never changed
	runFiles []string
	key      []byte // HMAC key of the digest, derived from the agent's identity (Identity.derivedKey)
}

// newUpstreamProfiler: nil without tunnel.upstream_profile (nothing is reported, as before agent 0.40.0).
func newUpstreamProfiler(t TunnelCfg, children []ChildSpec, key []byte) *upstreamProfiler {
	p := t.UpstreamProfile
	if p == nil || t.UpstreamChild == "" {
		return nil
	}
	var args map[string]*string
	if spec := childSpecByName(children, t.UpstreamChild); spec != nil && len(p.Args) > 0 {
		args = profileArgs(p.Args, spec.Args)
	}
	return &upstreamProfiler{child: t.UpstreamChild, label: p.Label, args: args, runFiles: append([]string(nil), p.RunFiles...), key: key}
}

// at: the profile of a start of the child sp. problem: why the digest is missing (a run file could not be read), "" = it
// is there; the label and the arguments are reported either way.
func (p *upstreamProfiler) at(sp ChildSpec) (UpstreamProfile, string) {
	prof := UpstreamProfile{Label: p.label, Args: p.args}
	digest, problem := p.digest(sp)
	prof.Digest = digest
	return prof, problem
}

type profileDigestFile struct {
	Path   string `json:"path"`
	SHA256 string `json:"sha256"`
}

type profileDigestInput struct {
	Cmd   string              `json:"cmd"`
	Args  []string            `json:"args"`
	Env   []string            `json:"env"`
	Files []profileDigestFile `json:"files"`
}

// digest: HMAC-SHA-256 over command, arguments, children[].env and each run file's path and SHA-256, keyed with this node's
// secret, first profileDigestHexLen hex characters. Keyed, because the inputs can hold a short secret and the digest
// reaches API clients in a header: without the key nobody can test guesses against it.
func (p *upstreamProfiler) digest(sp ChildSpec) (string, string) {
	in := profileDigestInput{Cmd: sp.Cmd, Args: sp.Args, Env: sp.Env, Files: []profileDigestFile{}}
	for _, f := range p.runFiles {
		sum, problem := runFileSHA256(f)
		if problem != "" {
			return "", fmt.Sprintf("run file %q: %s", f, problem)
		}
		in.Files = append(in.Files, profileDigestFile{Path: f, SHA256: sum})
	}
	b, err := json.Marshal(in)
	if err != nil { // strings and slices of strings always marshal; kept for the error value
		return "", fmt.Sprintf("digest input: %v", err)
	}
	m := hmac.New(sha256.New, p.key)
	m.Write(b)
	return hex.EncodeToString(m.Sum(nil))[:profileDigestHexLen], ""
}

// runFileSHA256: SHA-256 of a run file of at most profileMaxFileBytes; problem says why not ("" = read). Checked to be a
// regular file before it is opened (a named pipe or device put in its place would block or never end), and again on the
// open handle.
func runFileSHA256(path string) (string, string) {
	if st, err := os.Stat(path); err != nil || !st.Mode().IsRegular() {
		if err != nil {
			return "", err.Error()
		}
		return "", "not a regular file"
	}
	f, err := os.Open(path)
	if err != nil {
		return "", err.Error()
	}
	defer f.Close()
	if st, err := f.Stat(); err != nil || !st.Mode().IsRegular() {
		return "", "not a regular file"
	}
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, profileMaxFileBytes+1))
	if err != nil {
		return "", err.Error()
	}
	if n > profileMaxFileBytes {
		return "", fmt.Sprintf("more than %d bytes", profileMaxFileBytes)
	}
	return hex.EncodeToString(h.Sum(nil)), ""
}

// upstreamProfile: the profile of the upstream child's last start. false = the agent reports none: no
// tunnel.upstream_profile, or the child has not started yet. Kept while the child is held (its next start uses the same
// configuration, the digest is computed again then).
func (s *Supervisor) upstreamProfile() (UpstreamProfile, bool) {
	if s == nil || s.profile == nil {
		return UpstreamProfile{}, false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	c := s.children[s.profile.child]
	if c == nil || c.upstreamProfile == nil {
		return UpstreamProfile{}, false
	}
	return *c.upstreamProfile, true
}
