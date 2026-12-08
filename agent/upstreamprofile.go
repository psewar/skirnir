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
	"reflect"
	"regexp"
	"slices"
	"sort"
	"strings"
	"unicode/utf8"

	"gopkg.in/yaml.v3"
)

// UpstreamProfile: which configuration the OpenAI-compatible server (tunnel.upstream_child) was last started with, as a
// fact (agent 0.40.0, ADR-0172), sent with the heartbeat as upstream_profile. The same server can run with an expert
// budget or with all experts, with another context or cache type; no answer and no endpoint of the server says which.
//
// Only what the operator declared in tunnel.upstream_profile leaves the node: the label, the values of the listed start
// arguments (nil = not given, "" = a flag given) and a digest of the whole start configuration keyed with a secret of
// this node. Never the raw arguments, the environment or a run file: they can hold keys, tokens, paths and addresses.
// loadConfig refuses a declaration whose names or values look like one of them, and a value that is not of its
// declared kind - a number, a flag or one of the listed words (validateUpstreamProfile).
type UpstreamProfile struct {
	Label  string             `json:"label,omitempty"`
	Args   map[string]*string `json:"args,omitempty"`
	Digest string             `json:"digest,omitempty"` // absent when a run file could not be read at the start
}

// UpstreamProfileCfg: tunnel.upstream_profile. An empty block ({}) reports the digest alone. Args maps each start
// argument's name to the kind of value it may report (ProfileArgType); a name may list the server's other spellings of
// the same argument, "--ctx-size|-c" (profileSpellings).
type UpstreamProfileCfg struct {
	Label    string                    `yaml:"label"`
	Args     map[string]ProfileArgType `yaml:"args"`
	RunFiles []string                  `yaml:"run_files"`
}

// UnmarshalYAML refuses a key the block does not have: yaml.v3 ignores it silently, and a misspelt run_files would leave a
// run file out of the digest without a word.
func (c *UpstreamProfileCfg) UnmarshalYAML(n *yaml.Node) error {
	if n.Kind == yaml.MappingNode {
		known := yamlKeys(reflect.TypeOf(*c))
		for i := 0; i+1 < len(n.Content); i += 2 {
			k := n.Content[i]
			if k.Tag != "!!merge" && !known[k.Value] { // a merge key (<<) is no key of its own, as at the top level
				return fmt.Errorf("line %d: tunnel.upstream_profile: unknown key %q (known keys: %s)", k.Line, k.Value,
					strings.Join(sortedKeys(known), ", "))
			}
		}
	}
	type plain UpstreamProfileCfg // without this method, so decoding does not come back here
	return n.Decode((*plain)(c))
}

// The kinds of a listed start argument's value (tunnel.upstream_profile.args.<name>).
const (
	profileNumber = "number" // a number such as 12, -1 or 0.95
	profileFlag   = "flag"   // given without a value or not at all; the next element is the server's next argument
	profileWords  = "words"  // one of the operator's listed values, written in YAML as a list: [on, off, auto]
)

// ProfileArgType: the declared kind of a listed start argument's value. Only a value of that kind leaves the node, so a
// secret under an innocent-looking name is refused unless it is a number or one of the words the operator wrote down
// to be shown (ADR-0172).
type ProfileArgType struct {
	Kind  string
	Words []string // profileWords: the allowed values
}

// UnmarshalYAML: "number", "flag" or a list of the allowed values.
func (t *ProfileArgType) UnmarshalYAML(n *yaml.Node) error {
	switch {
	case n.Kind == yaml.ScalarNode && (n.Value == profileNumber || n.Value == profileFlag):
		t.Kind = n.Value
		return nil
	case n.Kind == yaml.SequenceNode:
		t.Kind = profileWords
		return n.Decode(&t.Words)
	}
	return fmt.Errorf("line %d: the type of a start argument is number, flag or a list of the allowed values", n.Line)
}

// The limits of the heartbeat schema (docs/protocol/heartbeat.schema.json, $defs/upstream_profile); the router checks the
// same (poll.note_upstream_profile).
const (
	profileMaxValueLen  = 64
	profileMaxNumberLen = 20 // a value declared as a number: every 64-bit integer, no long numeric token (agent only)
	profileMaxNameLen   = 48
	profileMaxArgs      = 16
	profileMaxWords     = 16 // allowed values of one argument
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
	// A value declared as a number.
	profileNumberRe = regexp.MustCompile(`^-?[0-9]+(\.[0-9]+)?$`)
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

// profileTypeProblem: why a declared type is not usable; "" = it is. number and flag are checked by UnmarshalYAML.
func profileTypeProblem(t ProfileArgType) string {
	switch t.Kind {
	case profileNumber, profileFlag:
		return ""
	case profileWords:
	default:
		return "no type (number, flag or a list of the allowed values)"
	}
	if len(t.Words) == 0 || len(t.Words) > profileMaxWords {
		return fmt.Sprintf("a list of 1 to %d allowed values", profileMaxWords)
	}
	seen := map[string]bool{}
	for _, w := range t.Words {
		if w == "" {
			return "an empty allowed value"
		}
		if why := profileValueProblem(w); why != "" {
			return "an allowed value with " + why
		}
		if seen[w] {
			return fmt.Sprintf("the allowed value %q twice", w)
		}
		seen[w] = true
	}
	return ""
}

// profileTypedValueProblem: why a value found in the start arguments may not be reported under its declared type; "" =
// it may. Never names the value: it may be the secret it refuses.
func profileTypedValueProblem(t ProfileArgType, v string) string {
	if why := profileValueProblem(v); why != "" {
		return why
	}
	switch t.Kind {
	case profileFlag:
		if v != "" {
			return "a value, but it is declared as a flag"
		}
	case profileNumber:
		if !profileNumberRe.MatchString(v) {
			return "no number, but it is declared as one"
		}
		if len(v) > profileMaxNumberLen { // the shape rules let 49 characters of digits split by a point through
			return fmt.Sprintf("a number of more than %d characters (looks like a numeric key or token)", profileMaxNumberLen)
		}
	case profileWords:
		if !slices.Contains(t.Words, v) {
			return "none of the allowed values"
		}
	default:
		return "no declared type"
	}
	return ""
}

// profileNames: the listed names, sorted, so checks and messages do not depend on map order.
func profileNames(args map[string]ProfileArgType) []string {
	names := make([]string, 0, len(args))
	for name := range args {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

// isOptionArg: an element that starts the next option (--x, -x), not a value such as -1 or -.
func isOptionArg(s string) bool {
	if len(s) < 2 || s[0] != '-' {
		return false
	}
	c := s[1]
	return c == '-' || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// profileSpellings: the spellings of one listed start argument, "--ctx-size|-c" = --ctx-size or -c. A server takes one
// setting under several names; a value given under a spelling the declaration does not list would be reported as not
// given. The first spelling is the name the value is reported under.
func profileSpellings(key string) []string { return strings.Split(key, "|") }

// profileArgs: the values of the listed names in a child's start arguments, by the first spelling of each. --name value
// or --name=value under any listed spelling; the last occurrence counts; a name followed by the next option or by nothing
// was given without a value (""), and so is a name declared as a flag (it takes none: the next element is the server's
// next argument); a name given under none of its spellings is nil (the server's default). "--" ends the options.
func profileArgs(decl map[string]ProfileArgType, args []string) map[string]*string {
	out := make(map[string]*string, len(decl))
	for key, typ := range decl {
		names := profileSpellings(key)
		var found *string
		for i := 0; i < len(args); i++ {
			a := args[i]
			if a == "--" {
				break
			}
			if slices.Contains(names, a) {
				v := ""
				if typ.Kind != profileFlag && i+1 < len(args) && args[i+1] != "--" && !isOptionArg(args[i+1]) {
					v = args[i+1]
					i++
				}
				found = &v
				continue
			}
			for _, name := range names {
				if strings.HasPrefix(a, name+"=") {
					v := a[len(name)+1:]
					found = &v
					break
				}
			}
		}
		out[names[0]] = found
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
	keys := profileNames(p.Args)
	declaredBy := map[string]string{} // each spelling -> the key that lists it; YAML itself refuses a key given twice
	for _, key := range keys {
		for _, name := range profileSpellings(key) {
			if why := profileNameProblem(name); why != "" {
				return fmt.Errorf("tunnel.upstream_profile.args: %q %s; it is never reported", name, why)
			}
			if other, twice := declaredBy[name]; twice {
				return fmt.Errorf("tunnel.upstream_profile.args: %s is listed twice (%q and %q); list each spelling of a start argument once", name, other, key)
			}
			declaredBy[name] = key
		}
		if why := profileTypeProblem(p.Args[key]); why != "" {
			return fmt.Errorf("tunnel.upstream_profile.args.%s: %s", key, why)
		}
	}
	spec := childSpecByName(c.Children, c.Tunnel.UpstreamChild)
	values := profileArgs(p.Args, spec.Args) // upstream_child was checked to name a child before this runs
	for _, key := range keys {
		if v := values[profileSpellings(key)[0]]; v != nil {
			if why := profileTypedValueProblem(p.Args[key], *v); why != "" {
				return fmt.Errorf("tunnel.upstream_profile.args: the value of %s in children[%s].args: %s; it would leave the node (correct the declared type, or leave the name out and say it in the label)",
					key, spec.Name, why)
			}
		}
	}
	if len(p.RunFiles) > profileMaxRunFiles {
		return fmt.Errorf("tunnel.upstream_profile.run_files: %d files, at most %d", len(p.RunFiles), profileMaxRunFiles)
	}
	// Only the form is checked here. Whether a run file can be read is checked at each start of the server
	// (runFileSHA256): one that is missing, not a regular file or too large then leaves the digest out, with the reason in
	// the log and in check-config (reportUpstreamProfile). The profile is information, not a reason to keep the node off.
	for _, f := range p.RunFiles {
		if !filepath.IsAbs(f) {
			return fmt.Errorf("tunnel.upstream_profile.run_files: %q is not an absolute path", f)
		}
	}
	return nil
}

// reportUpstreamProfile prints, for check-config, one note per run file that could not be read now: the server's next
// start would report the profile without a digest. Not an error: the agent starts either way.
func reportUpstreamProfile(c *Config, w io.Writer) {
	if c.Tunnel.UpstreamProfile == nil {
		return
	}
	for _, f := range c.Tunnel.UpstreamProfile.RunFiles {
		if _, problem := runFileSHA256(f); problem != "" {
			fmt.Fprintf(w, "note: tunnel.upstream_profile.run_files: %q: %s; the profile has no digest until the file can be read at a start of the server\n", f, problem)
		}
	}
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
	Cwd   string              `json:"cwd,omitempty"` // omitted when empty: a child without cwd keeps its agent 0.40.0 digest
	Args  []string            `json:"args"`
	Env   []string            `json:"env"`
	Files []profileDigestFile `json:"files"`
}

// digest: HMAC-SHA-256 over command, folder (children[].cwd), arguments, children[].env and each run file's path and
// SHA-256, keyed with this node's secret, first profileDigestHexLen hex characters. Keyed, because the inputs can hold a
// short secret and the digest reaches API clients in a header: without the key nobody can test guesses against it.
// Not covered (said in docs/reference.md): the environment the child inherits (the agent's or LOCAL SERVICE's; it holds
// per-session values such as a terminal's session ID, so it would change the digest without a change of the server's
// configuration) and files the server reads that are not listed in run_files, such as a model replaced under its path.
func (p *upstreamProfiler) digest(sp ChildSpec) (string, string) {
	in := profileDigestInput{Cmd: sp.Cmd, Cwd: sp.Cwd, Args: sp.Args, Env: sp.Env, Files: []profileDigestFile{}}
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
