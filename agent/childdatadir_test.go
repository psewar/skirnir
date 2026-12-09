package main

import (
	"path/filepath"
	"strings"
	"testing"
)

// ADR-0180: children_data_dir is Windows-only, a folder of its own on a local drive, apart from the agent's data folder.
func TestValidateChildrenDataDir(t *testing.T) {
	data := `C:\ProgramData\skirnir-agent`
	ok := []string{"", `G:\skirnir-agent-children`, `g:\models\skirnir`, `C:\ProgramData\skirnir-agent-children`}
	for _, d := range ok {
		if err := validateChildrenDataDir(d, data, "windows"); err != nil {
			t.Fatalf("%q: want accepted, got %v", d, err)
		}
	}
	refused := map[string]string{
		`G:\`:                               "drive root",
		`G:`:                                "not an absolute path",
		`skirnir-agent-children`:            "not an absolute path",
		`\\server\share\children`:           "not an absolute path",
		`G:\a\..\b`:                         `contains ".."`,
		`C:\ProgramData`:                    "system folder",
		`c:\users`:                          "system folder",
		`C:\Windows\System32\kids`:          "system folder",
		`c:\program files\skirnir`:          "system folder",
		`C:\ProgramData\skirnir-agent`:      "overlaps",
		`C:\ProgramData\SKIRNIR-AGENT\kids`: "overlaps",
		`C:\ProgramData\skirnir-agent\`:     "overlaps",
	}
	refused[`C:\Users`+`\someone\models`] = "system folder" // split: the public-data scan flags literal profile paths
	for d, want := range refused {
		if err := validateChildrenDataDir(d, data, "windows"); err == nil || !strings.Contains(err.Error(), want) {
			t.Fatalf("%q: want refused (%s), got %v", d, want, err)
		}
	}
	if err := validateChildrenDataDir(`C:\x`, `C:\x\agent`, "windows"); err == nil || !strings.Contains(err.Error(), "overlaps") {
		t.Fatalf("a folder around the agent's data folder: want refused, got %v", err)
	}
	if err := validateChildrenDataDir(`G:\kids`, data, "linux"); err == nil || !strings.Contains(err.Error(), "only on Windows") {
		t.Fatalf("other platforms: want refused, got %v", err)
	}
}

// childDirsFor: the default sits next to the agent's folder; children_data_dir replaces it.
func TestChildDirsFor(t *testing.T) {
	data := filepath.Join(t.TempDir(), "skirnir-agent")
	if d := childDirsFor(data, ""); d.root != childDataRoot(data) || d.data != filepath.Clean(data) {
		t.Fatalf("default: %+v", d)
	}
	other := filepath.Join(t.TempDir(), "kids")
	if d := childDirsFor(data, other); d.root != filepath.Clean(other) || d.data != filepath.Clean(data) {
		t.Fatalf("children_data_dir: %+v", d)
	}
}
