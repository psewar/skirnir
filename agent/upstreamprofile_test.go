package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// profileCfg: an agent configuration with an OpenAI-compatible upstream child "server" started with args, and the
// tunnel.upstream_profile block given as YAML lines (indented under it). Values are single-quoted YAML.
func profileCfg(args []string, block string) string {
	quoted := make([]string, len(args))
	for i, a := range args {
		quoted[i] = "'" + strings.ReplaceAll(a, "'", "''") + "'"
	}
	body := "router:\n  url: https://router.example.net\n" +
		"children:\n  - name: server\n    cmd: '/synthetic/bin/server'\n    args: [" + strings.Join(quoted, ", ") + "]\n" +
		"tunnel:\n  upstream: http://127.0.0.1:8080\n  upstream_api: openai\n  upstream_child: server\n"
	if block != "" {
		body += "  upstream_profile:\n" + block
	}
	return body
}

func yamlQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

func TestUpstreamProfileConfigAcceptsADeclaredProfile(t *testing.T) {
	run := filepath.Join(t.TempDir(), "run.yaml")
	if err := os.WriteFile(run, []byte("experts: 12\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	args := []string{"serve", "--n-cpu-moe", "12", "--ctx-size=32768", "--flash-attn", "on", "--no-mmap", "--jinja",
		"-ngl", "-1", "--api-key", "synthetic-key"}
	// YAML 1.2: on and off stay words (yaml.v3 makes them booleans only for a bool field)
	block := "    label: experts-12\n    args:\n      --n-cpu-moe: number\n      --ctx-size: number\n" +
		"      --flash-attn: [on, off, auto]\n      --no-mmap: flag\n      --jinja: flag\n      -ngl: number\n" +
		"      --cache-type-k: [f16, q8_0]\n    run_files: [" + yamlQuote(run) + "]\n"
	c, err := loadConfig(writeCfg(t, profileCfg(args, block)))
	if err != nil {
		t.Fatalf("a safe declaration must load: %v", err)
	}
	p := newUpstreamProfiler(c.Tunnel, c.Children, []byte("synthetic key"))
	prof, problem := p.at(c.Children[0])
	if problem != "" {
		t.Fatalf("digest problem: %s", problem)
	}
	b, _ := json.Marshal(prof.Args)
	want := `{"--cache-type-k":null,"--ctx-size":"32768","--flash-attn":"on","--jinja":"","--n-cpu-moe":"12","--no-mmap":"","-ngl":"-1"}`
	if string(b) != want || prof.Label != "experts-12" || len(prof.Digest) != profileDigestHexLen {
		t.Fatalf("profile = %s %q %q, want %s", b, prof.Label, prof.Digest, want)
	}
	if strings.Contains(string(b), "synthetic-key") {
		t.Fatal("an argument that was not listed left the node")
	}
	// an empty block reports the digest alone
	c, err = loadConfig(writeCfg(t, profileCfg(args, "    {}\n")))
	if err != nil {
		t.Fatal(err)
	}
	prof, _ = newUpstreamProfiler(c.Tunnel, c.Children, []byte("k")).at(c.Children[0])
	if prof.Label != "" || prof.Args != nil || len(prof.Digest) != profileDigestHexLen {
		t.Fatalf("empty block: %+v", prof)
	}
	// without the block nothing is reported, as before agent 0.40.0
	c, err = loadConfig(writeCfg(t, profileCfg(args, "")))
	if err != nil {
		t.Fatal(err)
	}
	if newUpstreamProfiler(c.Tunnel, c.Children, []byte("k")) != nil {
		t.Fatal("no upstream_profile block, but a profiler")
	}
}

// Every rejected declaration: the configuration does not load, so it never runs.
func TestUpstreamProfileConfigRefusesWhatMayNotLeaveTheNode(t *testing.T) {
	dir := t.TempDir()
	tooMany := make([]string, profileMaxArgs+1)
	for i := range tooMany {
		tooMany[i] = "--synthetic-" + string(rune('a'+i)) + ": number"
	}
	tooManyWords := make([]string, profileMaxWords+1)
	for i := range tooManyWords {
		tooManyWords[i] = "w" + string(rune('a'+i))
	}
	cases := []struct {
		name, args, block, want string
	}{
		{"label: secret-looking", "", "    label: sk-" + strings.Repeat("abcdefgh", 4) + "\n", "label"},
		{"label: overlong", "", "    label: " + strings.Repeat("a-", 33) + "\n", "longer than 64"},
		{"label: a path", "", "    label: " + yamlQuote(`C:\strata\run.yaml`) + "\n", "label"},
		{"label: non-printable", "", "    label: \"experts\\t12\"\n", "label"},
		{"label: a space", "", "    label: 'all experts'\n", "label"},
		{"args: a secret name", "--api-key 1", "    args: {--api-key: number}\n", "names a secret"},
		{"args: a token name", "--hf-token 1", "    args: {--hf-token: number}\n", "names a secret"},
		{"args: a path name", "--model-path 1", "    args: {--model-path: number}\n", "path"},
		{"args: an address name", "--host 1", "    args: {--host: number}\n", "address"},
		{"args: not an option name", "", "    args: {ctx-size: number}\n", "not an option name"},
		{"args: an overlong name", "", "    args: {--" + strings.Repeat("x", 47) + ": number}\n", "not an option name"},
		{"args: listed twice", "", "    args: {--ctx-size: number, --ctx-size: flag}\n", "already defined"},
		{"args: too many", "", "    args: {" + strings.Join(tooMany, ", ") + "}\n", "at most 16"},
		{"args: the list form", "", "    args: [--ctx-size]\n", "cannot unmarshal"},
		{"type: unknown", "", "    args: {--ctx-size: integer}\n", "number, flag or a list"},
		{"type: a number instead of a type", "", "    args: {--ctx-size: 12}\n", "number, flag or a list"},
		{"type: none", "", "    args: {--ctx-size: }\n", "number, flag or a list"},
		{"type: a mapping", "", "    args: {--ctx-size: {a: b}}\n", "number, flag or a list"},
		{"type: no allowed values", "", "    args: {--flash-attn: []}\n", "1 to 16 allowed values"},
		{"type: too many allowed values", "", "    args: {--flash-attn: [" + strings.Join(tooManyWords, ", ") + "]}\n", "1 to 16 allowed values"},
		{"type: an empty allowed value", "", "    args: {--flash-attn: ['']}\n", "empty allowed value"},
		{"type: an allowed value with a space", "", "    args: {--flash-attn: ['on off']}\n", "allowed value with"},
		{"type: an allowed value twice", "", "    args: {--flash-attn: [on, on]}\n", "twice"},
		{"value: a path", "--mmproj /synthetic/models/proj.gguf", "    args: {--mmproj: [x]}\n", "would leave the node"},
		{"value: a windows path", `--alias C:\models\x`, "    args: {--alias: [x]}\n", "would leave the node"},
		{"value: a URL", "--alias http://192.0.2.1", "    args: {--alias: [x]}\n", "would leave the node"},
		{"value: secret-looking", "--alias abcdefghijklmnopqrstuvwxyz012345", "    args: {--alias: [x]}\n", "letters and digits"},
		{"value: overlong", "--alias " + strings.Repeat("a.", 33), "    args: {--alias: [x]}\n", "longer than 64"},
		// the hole typed values close: a short secret under an innocent-looking name is no number and no listed word
		{"value: a short secret declared as a number", "--alias s3cr3t-pw", "    args: {--alias: number}\n", "no number"},
		{"value: a short secret not among the words", "--alias s3cr3t-pw", "    args: {--alias: [on, off]}\n", "none of the allowed values"},
		{"value: a number given without a value", "--ctx-size", "    args: {--ctx-size: number}\n", "no number"},
		{"value: words given without a value", "--flash-attn", "    args: {--flash-attn: [on, off]}\n", "none of the allowed values"},
		{"value: a flag given a value", "--jinja=s3cr3t", "    args: {--jinja: flag}\n", "declared as a flag"},
		{"run file: relative", "", "    run_files: [run.yaml]\n", "absolute"},
		{"run file: too many", "", "    run_files: [" + strings.Repeat(yamlQuote(filepath.Join(dir, "r"))+", ", profileMaxRunFiles) +
			yamlQuote(filepath.Join(dir, "r")) + "]\n", "at most 8"},
		// a run file that cannot be read now does not stop the agent (TestUpstreamProfileRunFileProblemsDoNotStopTheAgent)
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			_, err := loadConfig(writeCfg(t, profileCfg(strings.Fields(tc.args), tc.block)))
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("err = %v, want it to mention %q", err, tc.want)
			}
		})
	}
	// a wrong type is a YAML error
	if _, err := loadConfig(writeCfg(t, profileCfg(nil, "    args: --ctx-size\n"))); err == nil {
		t.Fatal("args as a string instead of a mapping loaded")
	}
	// an error never shows the refused value: it may be the secret
	_, err := loadConfig(writeCfg(t, profileCfg([]string{"--alias", "s3cr3t-pw"}, "    args: {--alias: number}\n")))
	if err == nil || strings.Contains(err.Error(), "s3cr3t") {
		t.Fatalf("err = %v", err)
	}
	// the block needs the child it describes
	body := "router:\n  url: https://router.example.net\ntunnel:\n  upstream_profile:\n    label: x\n"
	if _, err := loadConfig(writeCfg(t, body)); err == nil || !strings.Contains(err.Error(), "upstream_child") {
		t.Fatalf("upstream_profile without upstream_child: %v", err)
	}
}

func TestProfileArgsReadsTheStartArgumentsAsServersDo(t *testing.T) {
	number, flag, words := ProfileArgType{Kind: profileNumber}, ProfileArgType{Kind: profileFlag}, ProfileArgType{Kind: profileWords, Words: []string{"x"}}
	args := []string{"--ctx-size", "8192", "--n-cpu-moe=4", "--jinja", "--ctx-size", "32768", "-ngl", "-1", "--temp", "-",
		"--rope", "--no-mmap", "model.gguf", "--warmup=1", "--", "--after", "x"}
	got := profileArgs(map[string]ProfileArgType{"--ctx-size": number, "--n-cpu-moe": number, "--jinja": words, "-ngl": number,
		"--temp": words, "--rope": words, "--no-mmap": flag, "--warmup": flag, "--after": number, "--absent": number}, args)
	str := func(p *string) string {
		if p == nil {
			return "<nil>"
		}
		return *p
	}
	// --no-mmap is a flag: model.gguf is the server's next argument, not its value; --warmup=1 is a flag given a value
	// (validateUpstreamProfile refuses it)
	want := map[string]string{"--ctx-size": "32768", "--n-cpu-moe": "4", "--jinja": "", "-ngl": "-1", "--temp": "-",
		"--rope": "", "--no-mmap": "", "--warmup": "1", "--after": "<nil>", "--absent": "<nil>"}
	for name, w := range want {
		if str(got[name]) != w {
			t.Errorf("%s = %q, want %q", name, str(got[name]), w)
		}
	}
	// a name is matched exactly: --ctx is not --ctx-size
	if v := profileArgs(map[string]ProfileArgType{"--ctx": number}, []string{"--ctx-size", "1"})["--ctx"]; v != nil {
		t.Errorf("--ctx matched --ctx-size: %q", *v)
	}
}

func TestProfileValueKinds(t *testing.T) {
	number, flag := ProfileArgType{Kind: profileNumber}, ProfileArgType{Kind: profileFlag}
	words := ProfileArgType{Kind: profileWords, Words: []string{"on", "off", "q8_0"}}
	for _, ok := range []string{"12", "-1", "0.95", "65536"} {
		if why := profileTypedValueProblem(number, ok); why != "" {
			t.Errorf("number %q refused: %s", ok, why)
		}
	}
	for _, bad := range []string{"", "1e5", "12a", "1.", ".5", "0x1f", "1,2", "+1", "pw1234"} {
		if profileTypedValueProblem(number, bad) == "" {
			t.Errorf("number %q accepted", bad)
		}
	}
	if profileTypedValueProblem(flag, "") != "" || profileTypedValueProblem(flag, "1") == "" {
		t.Error("a flag reports only \"\" (given) and refuses a value")
	}
	if profileTypedValueProblem(words, "q8_0") != "" || profileTypedValueProblem(words, "Q8_0") == "" ||
		profileTypedValueProblem(words, "") == "" {
		t.Error("words match exactly")
	}
	if profileTypedValueProblem(ProfileArgType{}, "1") == "" || profileTypeProblem(ProfileArgType{}) == "" {
		t.Error("a value without a declared type is refused")
	}
}

func TestUpstreamProfileDigestIsKeyedAndFollowsEveryInput(t *testing.T) {
	dir := t.TempDir()
	run := filepath.Join(dir, "run.yaml")
	write := func(s string) {
		if err := os.WriteFile(run, []byte(s), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write("experts: 12\n")
	sp := ChildSpec{Name: "server", Cmd: "/synthetic/bin/server", Args: []string{"--n-cpu-moe", "12"}, Env: []string{"SYNTHETIC=1"}}
	p := &upstreamProfiler{child: "server", runFiles: []string{run}, key: []byte("node key A")}
	digest := func(p *upstreamProfiler, sp ChildSpec) string {
		d, problem := p.digest(sp)
		if problem != "" {
			t.Fatal(problem)
		}
		return d
	}
	base := digest(p, sp)
	if base != digest(p, sp) || len(base) != profileDigestHexLen || strings.Trim(base, "0123456789abcdef") != "" {
		t.Fatalf("digest %q not stable or not %d hex characters", base, profileDigestHexLen)
	}
	other := &upstreamProfiler{child: "server", runFiles: []string{run}, key: []byte("node key B")}
	if digest(other, sp) == base {
		t.Fatal("another node's key gives the same digest: it is not keyed")
	}
	changed := []ChildSpec{
		{Name: "server", Cmd: "/synthetic/bin/server2", Args: sp.Args, Env: sp.Env},
		{Name: "server", Cmd: sp.Cmd, Args: []string{"--n-cpu-moe", "0"}, Env: sp.Env},
		{Name: "server", Cmd: sp.Cmd, Args: sp.Args, Env: []string{"SYNTHETIC=2"}},
	}
	for i, c := range changed {
		if digest(p, c) == base {
			t.Errorf("change %d (command, argument, environment) kept the digest", i)
		}
	}
	write("experts: all\n")
	if digest(p, sp) == base {
		t.Fatal("a changed run file kept the digest")
	}
	// rejected: a run file that cannot be read at the start leaves the digest absent, with the reason
	if err := os.Remove(run); err != nil {
		t.Fatal(err)
	}
	prof, problem := (&upstreamProfiler{child: "server", label: "x", runFiles: []string{run}, key: []byte("k")}).at(sp)
	if prof.Digest != "" || problem == "" || prof.Label != "x" {
		t.Fatalf("unreadable run file: %+v %q", prof, problem)
	}
	if err := os.WriteFile(run, make([]byte, profileMaxFileBytes+1), 0o600); err != nil {
		t.Fatal(err)
	}
	if prof, problem = p.at(sp); prof.Digest != "" || !strings.Contains(problem, "more than") {
		t.Fatalf("run file grown over the limit: %+v %q", prof, problem)
	}
	// a folder put in the file's place is not read
	if err := os.Remove(run); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(run, 0o700); err != nil {
		t.Fatal(err)
	}
	if prof, problem = p.at(sp); prof.Digest != "" || !strings.Contains(problem, "not a regular file") {
		t.Fatalf("run file replaced by a folder: %+v %q", prof, problem)
	}
}

func TestIdentityDerivedKeyIsStableAndSeparated(t *testing.T) {
	dir := t.TempDir()
	id, err := loadOrCreateIdentity(dir, quietLogger())
	if err != nil {
		t.Fatal(err)
	}
	again, err := loadOrCreateIdentity(dir, quietLogger())
	if err != nil {
		t.Fatal(err)
	}
	a, b := id.derivedKey("upstream_profile digest"), again.derivedKey("upstream_profile digest")
	if string(a) != string(b) || len(a) != 32 {
		t.Fatal("the derived key must survive a restart (same identity)")
	}
	if string(a) == string(id.derivedKey("another purpose")) {
		t.Fatal("two purposes share a key")
	}
	if strings.Contains(string(a), string(id.priv.Seed())) {
		t.Fatal("the key contains the seed")
	}
}

const profileHelper = "SKIRNIR_TEST_UPSTREAM_PROFILE_HELPER"

// TestUpstreamProfileHelperProcess is not a test: started as the stand-in upstream server child, it exits at once.
func TestUpstreamProfileHelperProcess(t *testing.T) {
	if os.Getenv(profileHelper) == "" {
		t.Skip("only as a child process")
	}
	os.Exit(0)
}

func TestSupervisorRecordsTheProfileOfTheUpstreamChildOnly(t *testing.T) {
	// "serve" ends the test binary's own flags, as a server's subcommand would
	args := []string{"-test.run=^TestUpstreamProfileHelperProcess$", "serve", "--n-cpu-moe", "12"}
	server := ChildSpec{Name: "server", Cmd: copyTestBinary(t, "server"), Args: args, Env: []string{profileHelper + "=1"}}
	stt := ChildSpec{Name: "stt", Cmd: copyTestBinary(t, "stt"), Args: args, Env: []string{profileHelper + "=1"}}
	s, err := newSupervisor([]ChildSpec{server, stt}, LogCfg{Dir: t.TempDir()}, quietLogger(), childDirsFor(t.TempDir(), ""))
	if err != nil {
		t.Fatal(err)
	}
	tun := TunnelCfg{UpstreamChild: "server", UpstreamProfile: &UpstreamProfileCfg{Label: "experts-12",
		Args: map[string]ProfileArgType{"--n-cpu-moe": {Kind: profileNumber}}}}
	s.profile = newUpstreamProfiler(tun, []ChildSpec{server, stt}, []byte("synthetic key"))
	if _, ok := s.upstreamProfile(); ok {
		t.Fatal("before its first start the agent reports no profile")
	}
	runChildOnce(t, s, stt, os.Environ())
	if _, ok := s.upstreamProfile(); ok {
		t.Fatal("another child's start made a profile")
	}
	runChildOnce(t, s, server, os.Environ())
	got, ok := s.upstreamProfile()
	if !ok || got.Label != "experts-12" || got.Args["--n-cpu-moe"] == nil || *got.Args["--n-cpu-moe"] != "12" || len(got.Digest) != profileDigestHexLen {
		t.Fatalf("profile after the start = %+v %v", got, ok)
	}
	// still reported after the child exited (held or restarting): its next start uses the same configuration
	if _, ok := s.upstreamProfile(); !ok {
		t.Fatal("profile lost after the child exited")
	}
	if _, ok := (*Supervisor)(nil).upstreamProfile(); ok {
		t.Fatal("no supervisor: no profile")
	}
}

func TestHeartbeatCarriesTheUpstreamProfileOnlyWhenKnown(t *testing.T) {
	g, _ := newGPU(gpuProbeNone)
	h := newHeartbeat("synthetic-node", g, quietLogger())
	v := "12"
	h.sup = &Supervisor{profile: &upstreamProfiler{child: "server"}, children: map[string]*childState{
		"server": {spec: ChildSpec{Name: "server"}, upstreamProfile: &UpstreamProfile{Label: "experts-12",
			Args: map[string]*string{"--n-cpu-moe": &v, "--ctx-size": nil}, Digest: "0123456789abcdef"}}}}
	p, err := h.payload(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	b, _ := json.Marshal(p["upstream_profile"])
	if string(b) != `{"label":"experts-12","args":{"--ctx-size":null,"--n-cpu-moe":"12"},"digest":"0123456789abcdef"}` {
		t.Fatalf("heartbeat upstream_profile = %s", b)
	}
	// rejected: not started yet, or no profile configured - the field is absent
	h.sup.children["server"].upstreamProfile = nil
	if p, _ = h.payload(context.Background()); p["upstream_profile"] != nil {
		t.Fatalf("before the first start: %v", p["upstream_profile"])
	}
	h.sup.profile = nil
	if p, _ = h.payload(context.Background()); p["upstream_profile"] != nil {
		t.Fatalf("without tunnel.upstream_profile: %v", p["upstream_profile"])
	}
}

// A server takes one setting under several spellings (-c and --ctx-size). A declaration lists them, so a value given
// under any of them is reported under the first instead of as null (not given): null would be a wrong fact.
func TestProfileArgsMatchesTheDeclaredSpellings(t *testing.T) {
	number := ProfileArgType{Kind: profileNumber}
	decl := map[string]ProfileArgType{"--ctx-size|-c": number, "--flash-attn|-fa": {Kind: profileWords, Words: []string{"on"}}}
	str := func(p *string) string {
		if p == nil {
			return "<nil>"
		}
		return *p
	}
	for _, tc := range []struct {
		args       []string
		ctx, flash string
	}{
		{[]string{"-c", "8192", "-fa", "on"}, "8192", "on"},
		{[]string{"--ctx-size", "4096", "-c", "8192"}, "8192", "<nil>"}, // the last one counts, whatever its spelling
		{[]string{"-c", "8192", "--ctx-size=4096"}, "4096", "<nil>"},
		{[]string{"-c=2048"}, "2048", "<nil>"},
		{[]string{"-ctx", "1"}, "<nil>", "<nil>"}, // still matched exactly: -ctx is neither -c nor --ctx-size
	} {
		got := profileArgs(decl, tc.args)
		if len(got) != 2 || str(got["--ctx-size"]) != tc.ctx || str(got["--flash-attn"]) != tc.flash {
			t.Errorf("%v: got %d names, --ctx-size = %q, --flash-attn = %q; want %q, %q", tc.args, len(got),
				str(got["--ctx-size"]), str(got["--flash-attn"]), tc.ctx, tc.flash)
		}
	}
	// through the configuration: reported under the first spelling, the heartbeat shape stays the same
	c, err := loadConfig(writeCfg(t, profileCfg([]string{"-c", "8192"}, "    args:\n      --ctx-size|-c: number\n")))
	if err != nil {
		t.Fatalf("a declaration with spellings must load: %v", err)
	}
	prof, _ := newUpstreamProfiler(c.Tunnel, c.Children, []byte("k")).at(c.Children[0])
	if b, _ := json.Marshal(prof.Args); string(b) != `{"--ctx-size":"8192"}` {
		t.Fatalf("args = %s", b)
	}
	// rejected: every spelling is checked like a name, and a spelling belongs to one declaration only
	for _, tc := range []struct{ name, args, block, want string }{
		{"a secret spelling", "", "    args: {--ctx-size|--api-key: number}\n", "names a secret"},
		{"a path spelling", "", "    args: {--ctx-size|--model-path: number}\n", "path"},
		{"an empty spelling", "", "    args: {--ctx-size|: number}\n", "not an option name"},
		{"no option spelling", "", "    args: {--ctx-size|c: number}\n", "not an option name"},
		{"a spelling twice", "", "    args: {--ctx-size|-c: number, -c: number}\n", "listed twice"},
		{"a spelling twice in one", "", "    args: {--ctx-size|--ctx-size: number}\n", "listed twice"},
		{"a value of the wrong kind under a spelling", "-c s3cr3t-pw", "    args: {--ctx-size|-c: number}\n", "no number"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := loadConfig(writeCfg(t, profileCfg(strings.Fields(tc.args), tc.block)))
			if err == nil || !strings.Contains(err.Error(), tc.want) || strings.Contains(err.Error(), "s3cr3t") {
				t.Fatalf("err = %v, want it to mention %q and never the value", err, tc.want)
			}
		})
	}
}

// A misspelt key inside the block would leave the setting unused without a word (a run file left out of the digest).
func TestUpstreamProfileConfigRefusesUnknownKeys(t *testing.T) {
	for _, tc := range []struct{ block, want string }{
		{"    arg: {--ctx-size: number}\n", `"arg"`},
		{"    run_file: ['/synthetic/run.yaml']\n", `"run_file"`},
		{"    label: x\n    lable: y\n", `"lable"`},
	} {
		_, err := loadConfig(writeCfg(t, profileCfg([]string{"--ctx-size", "1"}, tc.block)))
		if err == nil || !strings.Contains(err.Error(), "unknown key") || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%q: err = %v, want an unknown key %s", tc.block, err, tc.want)
		}
	}
	// the known keys and the empty block still load; null (no block content) is no profile
	for _, block := range []string{"    label: x\n    args: {--ctx-size: number}\n    run_files: []\n", "    {}\n"} {
		if _, err := loadConfig(writeCfg(t, profileCfg([]string{"--ctx-size", "1"}, block))); err != nil {
			t.Errorf("%q: %v", block, err)
		}
	}
	c, err := loadConfig(writeCfg(t, profileCfg(nil, "    null\n")))
	if err != nil || c.Tunnel.UpstreamProfile != nil {
		t.Fatalf("upstream_profile: null = %v %+v", err, c)
	}
}

// The child's folder decides which file a relative argument names, so it counts into the digest; a node without cwd keeps
// the digest agent 0.40.0 reported (the input carries no cwd then).
func TestUpstreamProfileDigestCoversTheFolder(t *testing.T) {
	p := &upstreamProfiler{child: "server", key: []byte("synthetic golden key")}
	sp := ChildSpec{Name: "server", Cmd: "/synthetic/bin/server", Args: []string{"--n-cpu-moe", "12"}, Env: []string{"SYNTHETIC=1"}}
	d, problem := p.digest(sp)
	if problem != "" || d != "fc1a27ba5ee253e0" {
		t.Fatalf("digest without cwd = %q %q, want the one agent 0.40.0 reported", d, problem)
	}
	seen := map[string]string{d: "no cwd"}
	for _, cwd := range []string{"/synthetic/a", "/synthetic/b"} {
		sp.Cwd = cwd
		d, _ := p.digest(sp)
		if other, dup := seen[d]; dup {
			t.Errorf("cwd %q gives the digest of %s", cwd, other)
		}
		seen[d] = cwd
	}
}

// A run file is a digest input, not a gate: one that is missing, not a regular file or too large when the configuration
// loads leaves the agent running; the digest is absent with the reason, and check-config says it without refusing.
func TestUpstreamProfileRunFileProblemsDoNotStopTheAgent(t *testing.T) {
	dir := t.TempDir()
	big := filepath.Join(dir, "model.gguf")
	if err := os.WriteFile(big, make([]byte, profileMaxFileBytes+1), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ name, file, want string }{
		{"missing", filepath.Join(dir, "missing.yaml"), "missing.yaml"},
		{"a folder", dir, "not a regular file"},
		{"too large", big, "more than"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, err := loadConfig(writeCfg(t, profileCfg(nil, "    label: x\n    run_files: ["+yamlQuote(tc.file)+"]\n")))
			if err != nil {
				t.Fatalf("a run file that cannot be read now stopped the configuration: %v", err)
			}
			prof, problem := newUpstreamProfiler(c.Tunnel, c.Children, []byte("k")).at(c.Children[0])
			if prof.Digest != "" || prof.Label != "x" || !strings.Contains(problem, tc.want) {
				t.Fatalf("profile %+v, problem %q, want no digest and %q", prof, problem, tc.want)
			}
			var out strings.Builder
			reportUpstreamProfile(c, &out)
			if !strings.HasPrefix(out.String(), "note: tunnel.upstream_profile.run_files: ") || !strings.Contains(out.String(), tc.want) {
				t.Fatalf("check-config said %q", out.String())
			}
		})
	}
	// a readable run file: check-config says nothing
	run := filepath.Join(dir, "run.yaml")
	if err := os.WriteFile(run, []byte("experts: 12\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	c, err := loadConfig(writeCfg(t, profileCfg(nil, "    run_files: ["+yamlQuote(run)+"]\n")))
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	reportUpstreamProfile(c, &out)
	if out.String() != "" {
		t.Fatalf("check-config said %q for a readable run file", out.String())
	}
}

// A long run of digits split by a point passes the shape rules; as a number it is capped so that a numeric token does not
// leave the node, while every 64-bit integer still does.
func TestProfileNumberIsBounded(t *testing.T) {
	number := ProfileArgType{Kind: profileNumber}
	for _, ok := range []string{"18446744073709551615", "-9223372036854775808", "1000000", "0.95"} {
		if why := profileTypedValueProblem(number, ok); why != "" {
			t.Errorf("number %q refused: %s", ok, why)
		}
	}
	for _, bad := range []string{"123456789012345678901", "123456789012345678901234.123456789012345678901234", "-12345678901234567890"} {
		if why := profileTypedValueProblem(number, bad); why == "" || strings.Contains(why, bad) {
			t.Errorf("number %q: %q", bad, why)
		}
	}
	_, err := loadConfig(writeCfg(t, profileCfg([]string{"--seed", "123456789012345678901234.123456789012345678901234"},
		"    args: {--seed: number}\n")))
	if err == nil || !strings.Contains(err.Error(), "20 characters") || strings.Contains(err.Error(), "1234567890") {
		t.Fatalf("err = %v", err)
	}
}

// The same lists as test/selftest_upstream_profile.py (test_the_rules_match_the_agents): agent and router refuse alike.
func TestProfileRulesMatchTheRouter(t *testing.T) {
	for _, ok := range []string{"12", "-1", "", "q8_0", "qwen3moe.expert_used_count=int:12", "24,24", "0.95", "on", "Qwen3-30B-A3B-Instruct-2507"} {
		if why := profileValueProblem(ok); why != "" {
			t.Errorf("value %q refused: %s", ok, why)
		}
	}
	for _, ok := range []string{"-c", "-ngl", "--n-cpu-moe", "--ctx-size", "--direct-io", "--override-kv", "--keep"} {
		if why := profileNameProblem(ok); why != "" {
			t.Errorf("name %q refused: %s", ok, why)
		}
	}
	for _, bad := range []string{"--api-key", "--apikey", "--password", "--ssl-keyfile", "--ssl-certfile", "--auth", "--hostname",
		"--base-url", "--model-dir", "--log-file", "--cookie", "-", "--", "---x", "--1"} {
		if profileNameProblem(bad) == "" {
			t.Errorf("name %q accepted", bad)
		}
	}
}
