package main

import (
	"encoding"
	"fmt"
	"os"
	"reflect"
	"regexp"
	"sort"
	"strings"
	"testing"

	"gopkg.in/yaml.v3"
)

// The example configuration lists every key (ADR-0206; the router's side is ADR-0203). AGENTS.md asks that a new
// configuration key goes into agent/config.example.yaml, because that file is where operators discover the agent's
// keys. TestConfigExampleListsEveryKey walks Config by reflection and requires every key path to appear in the example,
// as a real key or as a commented line (`# key: value`) at the right nesting.
//
// How the configuration is read (configKeyWalk): from Config, the type loadConfig decodes the file into, so only what
// the YAML decoder can reach counts; reported facts, the heartbeat and the router's bundle have types of their own and
// are never visited. Field names follow yaml.v3's rules: the tag's name, else the lower-cased Go name; `yaml:"-"` and
// unexported fields are skipped (yaml.v3 never sets them, so runtime state such as Config.path is left out by
// structure); `,inline` lifts a struct's keys into its parent, an inlined map stands for any further key ("*");
// `,omitempty` and `,flow` change nothing. Pointers are followed. A struct is a block of keys, a slice of structs a
// list whose items have those keys ("[]"), a map with struct values a set of named entries ("*"); everything else is
// one value, a leaf (a list of strings, a map of plain values). A type with its own UnmarshalYAML decides its YAML shape
// in code, which reflection cannot see: each one the walk meets must be listed in configDecoders, as a block (the method
// checks the mapping and then decodes the fields) or as one value. TestConfigKeyWalkMatchesDecoder checks the walk
// against yaml.v3 itself: a document with every derived path decodes into Config with unknown keys refused.
//
// How the example is read, deliberately in two ways (as test/check_config_example.py does for the router):
//   - Real keys come from yaml.v3, so their nesting is exact. List items count under their list ("[]").
//   - Commented keys come from a tolerant line scanner (commentedKeyPaths). It uncomments each comment line the way an
//     editor does (the `#` and one following space removed, repeated for a comment inside a commented block) and reads
//     `key: value` or `- key: value` from the result. The key's parent is the nearest line above with a smaller
//     indentation, a real or commented key (a real key's parent is always a real key, as YAML ignores comments). A key
//     named only in prose or in a trailing comment (`stt_child: stt   # ..., stt_fallback_port: 10300`) or only inside
//     a commented flow mapping (`{a: 1}`) does not count: each key gets its own line. The scanner is approximate on
//     purpose: a stray prose match can only add a path nobody asks for, it cannot hide a missing key.
//
// A path through "*" is covered by any entry of the example that has the key.

// configExampleExempt: key paths the example must not show, each with its reason. Empty: every key the agent reads can
// be shown with its default. An entry that names no key of Config, or a key the example shows, fails the test.
var configExampleExempt = map[string]string{}

// configDecoder: how a configuration type with its own UnmarshalYAML reads YAML.
type configDecoder struct {
	block  bool   // true: a mapping whose keys are the struct's fields; false: one value
	reason string // what the method does, so a reviewer can check the entry
}

// configDecoders: every configuration type with its own UnmarshalYAML. A new one fails the test until it is listed
// here; an entry the walk no longer meets, or whose type has no UnmarshalYAML any more, fails it too.
var configDecoders = map[reflect.Type]configDecoder{
	reflect.TypeOf(UpstreamProfileCfg{}): {block: true, reason: "refuses unknown keys, then decodes the fields as a plain struct"},
	reflect.TypeOf(ProfileArgType{}):     {block: false, reason: `reads "number", "flag" or a list of allowed words`},
}

const (
	pathItem = "[]" // path segment for the items of a list
	pathAny  = "*"  // path segment for any name (the entries of a map)
)

var (
	yamlUnmarshalerType = reflect.TypeOf((*yaml.Unmarshaler)(nil)).Elem()
	textUnmarshalerType = reflect.TypeOf((*encoding.TextUnmarshaler)(nil)).Elem()
)

// displayPath: ["children", "[]", "ha_entity", "name"] -> "children[].ha_entity.name".
func displayPath(p []string) string {
	return strings.ReplaceAll(strings.Join(p, "."), "."+pathItem, pathItem)
}

func withSeg(p []string, seg string) []string {
	return append(append(make([]string, 0, len(p)+1), p...), seg)
}

// configKeyWalk collects the key paths of a configuration type (see the file comment).
type configKeyWalk struct {
	decoders map[reflect.Type]configDecoder
	met      map[reflect.Type]bool   // decoder types the walk reached
	unlisted []string                // types with UnmarshalYAML that decoders does not list, with where they were met
	leaves   map[string]reflect.Type // the Go type of each single-value key, by display path (as declared, pointers kept)
}

func newConfigKeyWalk(decoders map[reflect.Type]configDecoder) *configKeyWalk {
	return &configKeyWalk{decoders: decoders, met: map[reflect.Type]bool{}, leaves: map[string]reflect.Type{}}
}

func derefType(t reflect.Type) reflect.Type {
	for t.Kind() == reflect.Pointer {
		t = t.Elem()
	}
	return t
}

// opaque: values of t are one YAML value whose inside the walk does not look into.
func (w *configKeyWalk) opaque(t reflect.Type, at []string) bool {
	if t.Implements(yamlUnmarshalerType) || reflect.PointerTo(t).Implements(yamlUnmarshalerType) {
		d, listed := w.decoders[t]
		if !listed && !w.met[t] {
			w.unlisted = append(w.unlisted, fmt.Sprintf("%s (at %s)", t, displayPath(at))) // once per type
		}
		w.met[t] = true
		return !listed || !d.block
	}
	return t.Kind() == reflect.Struct && reflect.PointerTo(t).Implements(textUnmarshalerType) // decoded from a scalar
}

// paths: the leaf key paths below prefix for a value of type t.
func (w *configKeyWalk) paths(t reflect.Type, prefix []string) [][]string {
	declared := t
	t = derefType(t)
	if w.opaque(t, prefix) {
		w.leaves[displayPath(prefix)] = declared
		return [][]string{prefix}
	}
	switch t.Kind() {
	case reflect.Struct:
		return w.fields(t, prefix)
	case reflect.Slice, reflect.Array, reflect.Map:
		seg := pathItem
		if t.Kind() == reflect.Map {
			seg = pathAny
		}
		sub := w.paths(t.Elem(), withSeg(prefix, seg))
		if len(sub) == 1 && len(sub[0]) == len(prefix)+1 {
			return [][]string{prefix} // its items or entries are single values: the list or map is one value
		}
		return sub
	}
	w.leaves[displayPath(prefix)] = declared
	return [][]string{prefix}
}

// fields: the leaf key paths of a struct's fields, named as yaml.v3 names them (getStructInfo).
func (w *configKeyWalk) fields(t reflect.Type, prefix []string) [][]string {
	var out [][]string
	for i := 0; i < t.NumField(); i++ {
		f := t.Field(i)
		if !f.IsExported() && !f.Anonymous {
			continue // yaml.v3 never sets an unexported field
		}
		tag := f.Tag.Get("yaml") // yaml.v3 would also read a bare tag without "key:"; go vet refuses such tags
		if tag == "-" {
			continue
		}
		name, flags, _ := strings.Cut(tag, ",")
		if flagged(flags, "inline") {
			ft := derefType(f.Type)
			switch {
			case ft.Kind() == reflect.Map:
				out = append(out, w.paths(ft.Elem(), withSeg(prefix, pathAny))...)
			case w.opaque(ft, prefix):
				out = append(out, prefix)
			default:
				out = append(out, w.fields(ft, prefix)...)
			}
			continue
		}
		if name == "" {
			name = strings.ToLower(f.Name)
		}
		out = append(out, w.paths(f.Type, withSeg(prefix, name))...)
	}
	if len(out) == 0 {
		return [][]string{prefix} // a struct without keys is one value
	}
	return out
}

func flagged(flags, flag string) bool {
	for _, f := range strings.Split(flags, ",") {
		if f == flag {
			return true
		}
	}
	return false
}

// decoderProblems: decoder types the walk met without a listing, and listings it did not meet or that no longer apply.
func (w *configKeyWalk) decoderProblems() []string {
	problems := make([]string, 0, len(w.unlisted))
	for _, u := range w.unlisted {
		problems = append(problems, fmt.Sprintf("%s has its own UnmarshalYAML: list it in configDecoders (block or one value, with the reason)", u))
	}
	for t := range w.decoders {
		if !w.met[t] {
			problems = append(problems, fmt.Sprintf("configDecoders lists %s, which the walk from Config does not meet or which has no UnmarshalYAML any more - remove the entry", t))
		}
	}
	sort.Strings(problems)
	return problems
}

// realKeyPaths: every key path (inner and leaf) of a parsed YAML node, list items under "[]".
func realKeyPaths(n *yaml.Node, prefix []string, out *[][]string) {
	switch n.Kind {
	case yaml.DocumentNode:
		for _, c := range n.Content {
			realKeyPaths(c, prefix, out)
		}
	case yaml.AliasNode:
		realKeyPaths(n.Alias, prefix, out)
	case yaml.MappingNode:
		for i := 0; i+1 < len(n.Content); i += 2 {
			k, v := n.Content[i], n.Content[i+1]
			if k.Tag == "!!merge" { // merge key (<<): its mappings' keys belong to this mapping
				if v.Kind == yaml.SequenceNode {
					for _, c := range v.Content {
						realKeyPaths(c, prefix, out)
					}
				} else {
					realKeyPaths(v, prefix, out)
				}
				continue
			}
			p := withSeg(prefix, k.Value)
			*out = append(*out, p)
			realKeyPaths(v, p, out)
		}
	case yaml.SequenceNode:
		for _, c := range n.Content {
			realKeyPaths(c, withSeg(prefix, pathItem), out)
		}
	}
}

// lineKeyRe: `key:` at the start of a line's content, followed by a space or the end. The key is plain (no spaces) or
// quoted; the shortest match wins, so `listen: 127.0.0.1:10398` is the key listen.
var lineKeyRe = regexp.MustCompile(`^("[^"\n]*"|'[^'\n]*'|[A-Za-z0-9_][\w.:/+-]*?)\s*:(?:\s|$)`)

// uncommentLine: the line as an editor's uncomment leaves it ('#' and one following space removed, repeated while the
// line still starts with '#'), and whether it was a comment.
func uncommentLine(line string) (string, bool) {
	commented := false
	for strings.HasPrefix(strings.TrimLeft(line, " \t"), "#") {
		h := strings.Index(line, "#")
		line = line[:h] + strings.TrimPrefix(line[h+1:], " ")
		commented = true
	}
	return line, commented
}

func unquoteKey(k string) string {
	if len(k) >= 2 && (k[0] == '"' || k[0] == '\'') && k[len(k)-1] == k[0] {
		return k[1 : len(k)-1]
	}
	return k
}

// commentedKeyPaths: the key paths of the commented keys of an example, by indentation (see the file comment).
func commentedKeyPaths(text string) [][]string {
	keys := commentedKeys(text)
	out := make([][]string, 0, len(keys))
	for _, k := range keys {
		out = append(out, k.path)
	}
	return out
}

// commentedKey: a commented key of the example and the value its line shows (trailing comment removed; "" for a key
// that opens a block).
type commentedKey struct {
	path  []string
	value string
}

// commentedKeys: the commented keys of an example with their values, by indentation (see the file comment).
func commentedKeys(text string) []commentedKey {
	type open struct {
		column    int
		path      []string
		commented bool
	}
	var out []commentedKey
	var stack []open // open keys above the current line
	keep := func(ok func(open) bool) {
		kept := stack[:0]
		for _, e := range stack {
			if ok(e) {
				kept = append(kept, e)
			}
		}
		stack = kept
	}
	parent := func() []string {
		if len(stack) == 0 {
			return nil
		}
		return stack[len(stack)-1].path
	}
	for _, raw := range strings.Split(text, "\n") {
		line, commented := uncommentLine(strings.TrimRight(raw, " \t\r"))
		content := strings.TrimLeft(line, " \t")
		if content == "" {
			continue
		}
		column := len(line) - len(content)
		if !commented {
			keep(func(e open) bool { return !e.commented }) // YAML ignores comments: a real key nests under real keys
		}
		for strings.HasPrefix(content, "- ") || content == "-" {
			keep(func(e open) bool { return e.column <= column })
			stack = append(stack, open{column + 1, withSeg(parent(), pathItem), commented})
			column += 2
			content = strings.TrimLeft(strings.TrimPrefix(content, "-"), " \t")
		}
		m := lineKeyRe.FindStringSubmatch(content)
		if m == nil {
			continue
		}
		keep(func(e open) bool { return e.column < column })
		path := withSeg(parent(), unquoteKey(m[1]))
		stack = append(stack, open{column, path, commented})
		if commented {
			out = append(out, commentedKey{path, lineValue(content[len(m[0]):])})
		}
	}
	return out
}

// lineValue: the value after a key, without a trailing comment (a '#' after white space) and surrounding space.
func lineValue(rest string) string {
	rest = strings.TrimSpace(rest)
	if strings.HasPrefix(rest, "#") {
		return ""
	}
	for i := 1; i < len(rest); i++ {
		if rest[i] == '#' && (rest[i-1] == ' ' || rest[i-1] == '\t') {
			return strings.TrimSpace(rest[:i])
		}
	}
	return rest
}

// coversPath: the key path pattern (with "*" for any name) matches the example's path.
func coversPath(pattern, path []string) bool {
	if len(pattern) != len(path) {
		return false
	}
	for i := range pattern {
		if pattern[i] != pathAny && pattern[i] != path[i] {
			return false
		}
	}
	return true
}

func coveredBy(pattern []string, paths [][]string) bool {
	for _, p := range paths {
		if coversPath(pattern, p) {
			return true
		}
	}
	return false
}

// exampleKeyRow: one key path of the configuration and how the example shows it ("real", "commented", "exempt",
// "missing").
type exampleKeyRow struct {
	path, status string
}

// checkConfigExample: the rows for every key path, the display paths the example lacks, and one line per exemption that
// names no key path or a key the example shows.
func checkConfigExample(keys [][]string, text []byte, exempt map[string]string) (rows []exampleKeyRow, missing, stale []string, err error) {
	var doc yaml.Node
	if err := yaml.Unmarshal(text, &doc); err != nil {
		return nil, nil, nil, err
	}
	var real [][]string
	realKeyPaths(&doc, nil, &real)
	commented := commentedKeyPaths(string(text))
	known, shown := map[string]bool{}, map[string]bool{}
	for _, k := range keys {
		name := displayPath(k)
		known[name] = true
		row := exampleKeyRow{name, "missing"}
		switch {
		case coveredBy(k, real):
			row.status = "real"
		case coveredBy(k, commented):
			row.status = "commented"
		case exempt[name] != "":
			row.status = "exempt"
		}
		switch row.status {
		case "missing":
			missing = append(missing, name)
		case "real", "commented":
			shown[name] = true
		}
		rows = append(rows, row)
	}
	for name := range exempt {
		switch {
		case !known[name]:
			stale = append(stale, fmt.Sprintf("configExampleExempt names %s, which Config does not have - remove the exemption", name))
		case shown[name]:
			stale = append(stale, fmt.Sprintf("configExampleExempt names %s, but the example shows it - remove the exemption", name))
		}
	}
	sort.Strings(stale)
	return rows, missing, stale, nil
}

func TestConfigExampleListsEveryKey(t *testing.T) {
	raw, err := os.ReadFile("config.example.yaml")
	if err != nil {
		t.Fatal(err)
	}
	w := newConfigKeyWalk(configDecoders)
	keys := w.paths(reflect.TypeOf(Config{}), nil)
	for _, p := range w.decoderProblems() {
		t.Error(p)
	}
	rows, missing, stale, err := checkConfigExample(keys, raw, configExampleExempt)
	if err != nil {
		t.Fatalf("config.example.yaml does not parse: %v", err)
	}
	if len(missing) > 0 {
		t.Errorf("config.example.yaml lacks %d key(s) of the agent's configuration (Config in config.go):\n  %s\n"+
			"Next step: add each key to agent/config.example.yaml in its block, commented with its default "+
			"(`# key: value   # what it does`), or, if it must not appear there, to configExampleExempt in "+
			"config_example_test.go with the reason.", len(missing), strings.Join(missing, "\n  "))
	}
	for _, s := range stale {
		t.Error(s)
	}
	counts := map[string]int{}
	for _, r := range rows {
		counts[r.status]++
		if testing.Verbose() {
			t.Logf("%-9s %s", r.status, r.path)
		}
	}
	t.Logf("config example: %d keys (%d real, %d commented, %d exempt, %d missing)", len(rows), counts["real"], counts["commented"],
		counts["exempt"], counts["missing"])
}

// The walk names keys as yaml.v3 does: a document holding every derived path decodes into Config with unknown keys
// refused, and the top-level keys are the ones loadConfig accepts (knownTopLevelKeys).
func TestConfigKeyWalkMatchesDecoder(t *testing.T) {
	w := newConfigKeyWalk(configDecoders)
	keys := w.paths(reflect.TypeOf(Config{}), nil)
	if len(keys) < 100 {
		t.Fatalf("only %d key paths found in Config; the walk no longer follows its blocks", len(keys))
	}
	root := map[string]any{}
	top := map[string]bool{}
	for _, k := range keys {
		top[k[0]] = true
		cur := root
		for i := 0; i < len(k); i++ {
			seg := k[i]
			if seg == pathAny {
				seg = "entry-a"
			}
			switch {
			case i == len(k)-1:
				if _, set := cur[seg]; !set {
					cur[seg] = nil // null decodes into any type as its zero value
				}
			case k[i+1] == pathItem:
				list, _ := cur[seg].([]any)
				if list == nil {
					list = []any{map[string]any{}}
					cur[seg] = list
				}
				cur = list[0].(map[string]any)
				i++ // the "[]" segment is consumed
			default:
				next, _ := cur[seg].(map[string]any)
				if next == nil {
					next = map[string]any{}
					cur[seg] = next
				}
				cur = next
			}
		}
	}
	doc, err := yaml.Marshal(root)
	if err != nil {
		t.Fatal(err)
	}
	dec := yaml.NewDecoder(strings.NewReader(string(doc)))
	dec.KnownFields(true)
	var c Config
	if err := dec.Decode(&c); err != nil {
		t.Fatalf("a key path of the walk is not a key yaml.v3 decodes into Config: %v\n%s", err, doc)
	}
	if want := knownTopLevelKeys(); !reflect.DeepEqual(top, want) {
		t.Fatalf("top-level keys of the walk %v, loadConfig accepts %v", sortedKeys(top), sortedKeys(want))
	}
}

// Sample types for the walk: every rule of the file comment once.
type walkSampleInner struct {
	A string `yaml:"a"`
	B struct {
		C int `yaml:"c"`
	} `yaml:"b"`
}

type walkSampleValue struct{ Kind string }

func (v *walkSampleValue) UnmarshalYAML(n *yaml.Node) error { return n.Decode(&v.Kind) }

type walkSampleBlock struct {
	X string `yaml:"x"`
}

func (b *walkSampleBlock) UnmarshalYAML(n *yaml.Node) error {
	type plain walkSampleBlock
	return n.Decode((*plain)(b))
}

type walkSample struct {
	Name    string `yaml:"name,omitempty"`
	Skipped string `yaml:"-"`
	state   int
	Plain   int
	Inner   walkSampleInner             `yaml:",inline"`
	Items   []walkSampleInner           `yaml:"items"`
	Named   map[string]*walkSampleInner `yaml:"named"`
	Words   []string                    `yaml:"words"`
	Values  map[string]walkSampleValue  `yaml:"values"`
	Ptr     *walkSampleInner            `yaml:"ptr,flow"`
	Value   walkSampleValue             `yaml:"value"`
	Block   *walkSampleBlock            `yaml:"block"`
}

func TestConfigKeyWalkRules(t *testing.T) {
	decoders := map[reflect.Type]configDecoder{
		reflect.TypeOf(walkSampleValue{}): {block: false, reason: "a scalar"},
		reflect.TypeOf(walkSampleBlock{}): {block: true, reason: "the fields"},
	}
	w := newConfigKeyWalk(decoders)
	var got []string
	for _, p := range w.paths(reflect.TypeOf(walkSample{}), nil) {
		got = append(got, displayPath(p))
	}
	want := []string{"name", "plain", "a", "b.c", "items[].a", "items[].b.c", "named.*.a", "named.*.b.c", "words",
		"values", "ptr.a", "ptr.b.c", "value", "block.x"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("paths\n got %v\nwant %v", got, want)
	}
	if p := w.decoderProblems(); len(p) != 0 {
		t.Fatalf("decoder problems: %v", p)
	}

	// A type with its own UnmarshalYAML that is not listed is reported (and treated as one value); a listing the walk
	// does not meet is reported too.
	w = newConfigKeyWalk(map[reflect.Type]configDecoder{reflect.TypeOf(walkSampleInner{}): {block: true, reason: "stale"}})
	w.paths(reflect.TypeOf(walkSample{}), nil)
	p := w.decoderProblems()
	if len(p) != 3 || !strings.Contains(strings.Join(p, "\n"), "walkSampleBlock (at block) has its own UnmarshalYAML") ||
		!strings.Contains(strings.Join(p, "\n"), "configDecoders lists main.walkSampleInner") {
		t.Fatalf("decoder problems: %v", p)
	}
}

func TestConfigExampleScanner(t *testing.T) {
	text := strings.Join([]string{
		"top:",
		"  real: 1",
		"  # commented: 2                # prose, trailing_key: 3",
		"  #   nested: 4",
		"  # list:",
		"  #   - name: a",
		"  #     # inner: b                # a comment inside a commented block",
		"  #   - other: c",
		"# block:                          # a commented block",
		"#                                 #   prose continued here: no key, it has spaces",
		"#   key: v",
		"#   sub:",
		"#     leaf: 'x'",
		"#   \"quoted key\": 1",
		"# loose: 1   # names flow_key only in prose: {flow_key: 1}",
		"items:",
		"  - real_item: 1",
		"    # item_comment: 2",
		"tail: 1",
		"  # under_tail: 1                  # a commented key nests under the real key above",
	}, "\n")
	var got []string
	for _, p := range commentedKeyPaths(text) {
		got = append(got, displayPath(p))
	}
	want := []string{"top.commented", "top.commented.nested", "top.list", "top.list[].name", "top.list[].inner",
		"top.list[].other", "block", "block.key", "block.sub", "block.sub.leaf", "block.quoted key", "loose",
		"items[].item_comment", "tail.under_tail"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("commented paths\n got %v\nwant %v", got, want)
	}

	keys := [][]string{{"top", "real"}, {"top", "commented"}, {"top", "list", pathItem, "inner"}, {"block", "sub", "leaf"},
		{"items", pathItem, "real_item"}, {"top", "trailing_key"}, {"flow_key"}, {"leaf"}, {"named", pathAny, "key"}}
	exempt := map[string]string{"named.*.key": "a reason", "gone": "a reason", "top.real": "a reason"}
	rows, missing, stale, err := checkConfigExample(keys, []byte(text+"\nnamed:\n  entry-a:\n    key: 1\n"), exempt)
	if err != nil {
		t.Fatal(err)
	}
	status := map[string]string{}
	for _, r := range rows {
		status[r.path] = r.status
	}
	wantStatus := map[string]string{"top.real": "real", "top.commented": "commented", "top.list[].inner": "commented",
		"block.sub.leaf": "commented", "items[].real_item": "real", "top.trailing_key": "missing", "flow_key": "missing",
		"leaf": "missing", "named.*.key": "real"}
	if !reflect.DeepEqual(status, wantStatus) {
		t.Fatalf("status\n got %v\nwant %v", status, wantStatus)
	}
	if !reflect.DeepEqual(missing, []string{"top.trailing_key", "flow_key", "leaf"}) {
		t.Fatalf("missing: %v", missing)
	}
	wantStale := []string{
		"configExampleExempt names gone, which Config does not have - remove the exemption",
		"configExampleExempt names named.*.key, but the example shows it - remove the exemption",
		"configExampleExempt names top.real, but the example shows it - remove the exemption",
	}
	if !reflect.DeepEqual(stale, wantStale) {
		t.Fatalf("stale\n got %v\nwant %v", stale, wantStale)
	}

	// An exemption that names a key the example lacks covers it.
	_, missing, stale, _ = checkConfigExample([][]string{{"leaf"}}, []byte(text), map[string]string{"leaf": "a reason"})
	if len(missing) != 0 || len(stale) != 0 {
		t.Fatalf("exempt key: missing %v, stale %v", missing, stale)
	}
}
