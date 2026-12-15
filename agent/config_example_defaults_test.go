package main

import (
	"fmt"
	"os"
	"reflect"
	"sort"
	"strconv"
	"strings"
	"testing"
)

// The example shows each switch's default (ADR-0212, extends ADR-0206). AGENTS.md asks that an optional key is a
// commented line with its default and a short explanation; for a switch the example once showed the other value
// instead (`game.enabled: false` while detection is on by default), so a reader took the sample for the default.
// TestConfigExampleShowsSwitchDefaults compares every commented true/false line of a boolean key with the value the
// agent uses when the key is absent:
//   - a plain bool key is false when absent (the YAML decoder leaves it at Go's zero value);
//   - a *bool key has a default that only code knows (nil is read by the switch's own method, e.g. GPUZCfg.on), so
//     each one is listed in configSwitchDefaults with a function that asks that method. A *bool key the table does
//     not list, or an entry that names no *bool key, fails the test, so a new switch cannot slip past.
//
// Real (uncommented) lines are an operator's settings, not samples, and are not compared; neither are commented values
// other than true and false.

// configSwitchDefaults: the value the agent uses for each *bool key of Config when the key is absent, read from the
// zero value through the method the agent itself calls.
var configSwitchDefaults = map[string]func() bool{
	"ollama_proxy.enabled":       func() bool { return (&ProxyCfg{}).on() },
	"ollama_proxy.require_token": func() bool { return (&ProxyCfg{}).requireToken() },
	// The example documents Windows, the only platform with game detection; elsewhere the agent never scans,
	// whatever the key says (game_other.go), so the Windows default is what the line must show on every platform.
	"game.enabled":          func() bool { return (&GameCfg{}).on() || !gameScanSupported },
	"gpuz.enabled":          func() bool { return (&GPUZCfg{}).on() },
	"update.enabled":        func() bool { return (&UpdateCfg{}).on() },
	"ollama_update.enabled": func() bool { return (&OllamaUpdateCfg{}).on() },
	"gpu_guard.enabled":     func() bool { return (&GuardCfg{}).on() },
	"mqtt.enabled":          func() bool { return (&MQTTCfg{}).on() },
	"children[].enabled":    func() bool { return (&ChildSpec{}).on() },
}

var (
	boolType    = reflect.TypeOf(false)
	boolPtrType = reflect.TypeOf((*bool)(nil))
)

// checkSwitchDefaults: one line per commented boolean value that is not the key's default, per *bool key without a
// listed default, and per listing that names no *bool key.
func checkSwitchDefaults(leaves map[string]reflect.Type, text string, defaults map[string]func() bool) []string {
	var problems []string
	shown := map[string][]string{}
	for _, k := range commentedKeys(text) {
		name := displayPath(k.path)
		shown[name] = append(shown[name], k.value)
	}
	for name, typ := range leaves {
		var want bool
		switch typ {
		case boolType:
			want = false
		case boolPtrType:
			def, listed := defaults[name]
			if !listed {
				problems = append(problems, fmt.Sprintf("%s is a *bool key: add its default to configSwitchDefaults "+
					"(config_example_defaults_test.go), read through the method the agent calls", name))
				continue
			}
			want = def()
		default:
			continue
		}
		for _, v := range shown[name] {
			if (v == "true" || v == "false") && v != strconv.FormatBool(want) {
				problems = append(problems, fmt.Sprintf("config.example.yaml shows `# %s: %s`, but the agent's default is %v: "+
					"show the default and say in the comment what %s does", name, v, want, v))
			}
		}
	}
	for name := range defaults {
		if leaves[name] != boolPtrType {
			problems = append(problems, fmt.Sprintf("configSwitchDefaults lists %s, which is not a *bool key of Config - remove the entry", name))
		}
	}
	sort.Strings(problems)
	return problems
}

func TestConfigExampleShowsSwitchDefaults(t *testing.T) {
	raw, err := os.ReadFile("config.example.yaml")
	if err != nil {
		t.Fatal(err)
	}
	w := newConfigKeyWalk(configDecoders)
	w.paths(reflect.TypeOf(Config{}), nil)
	switches := 0
	for _, typ := range w.leaves {
		if typ == boolType || typ == boolPtrType {
			switches++
		}
	}
	if switches < 10 {
		t.Fatalf("only %d boolean keys found in Config; the walk no longer records leaf types", switches)
	}
	for _, p := range checkSwitchDefaults(w.leaves, string(raw), configSwitchDefaults) {
		t.Error(p)
	}
}

// The check itself, on a synthetic example: a wrong sample, a missing table entry and a stale one are each reported.
func TestConfigExampleSwitchDefaultsCheck(t *testing.T) {
	leaves := map[string]reflect.Type{
		"plain":       boolType,
		"block.on":    boolPtrType,
		"block.off":   boolPtrType,
		"unlisted":    boolPtrType,
		"items[].on":  boolPtrType,
		"block.label": reflect.TypeOf(""),
	}
	defaults := map[string]func() bool{
		"block.on":   func() bool { return true },
		"block.off":  func() bool { return false },
		"items[].on": func() bool { return true },
		"gone":       func() bool { return true },
	}
	text := strings.Join([]string{
		"plain: true                      # a real line is an operator's setting: not compared",
		"# block:",
		"#   on: false                    # wrong: the default is true",
		"#   off: false                   # right",
		"#   label: true                  # not a boolean key: not compared",
		"# unlisted: true",
		"# items:",
		"#   - name: a",
		"#     # on: true                 # right, inside a commented block",
		"#   - name: b",
		"#     # on: false                # wrong",
		"# plain: maybe                   # not true or false: not compared",
	}, "\n")
	got := checkSwitchDefaults(leaves, text, defaults)
	want := []string{
		"config.example.yaml shows `# block.on: false`, but the agent's default is true: show the default and say in the comment what false does",
		"config.example.yaml shows `# items[].on: false`, but the agent's default is true: show the default and say in the comment what false does",
		"configSwitchDefaults lists gone, which is not a *bool key of Config - remove the entry",
		"unlisted is a *bool key: add its default to configSwitchDefaults (config_example_defaults_test.go), read through the method the agent calls",
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("problems\n got %q\nwant %q", got, want)
	}
	if v := lineValue(" false   # comment"); v != "false" {
		t.Fatalf("lineValue = %q", v)
	}
	if v := lineValue(" 'a#b' "); v != "'a#b'" {
		t.Fatalf("lineValue keeps a '#' without white space before it: %q", v)
	}
	if v := lineValue("   # only a comment"); v != "" {
		t.Fatalf("lineValue of a block key = %q", v)
	}
}
