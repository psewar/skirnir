//go:build windows

package main

import (
	"path/filepath"
	"strings"
	"testing"
)

// ADR-0180: with children_data_dir the child's own folders are in that folder; data still in the agent's folder names it as
// the place it belongs, and the default folder next to the agent's is an ordinary path (read only).
func TestChildAccessPlanOtherChildrenRoot(t *testing.T) {
	base := t.TempDir()
	data := filepath.Join(base, "skirnir-agent")
	root := filepath.Join(base, "other-drive", "kids")
	dirs := childDirsFor(data, root)
	sp := ChildSpec{Name: "ollama", Cmd: "never-on-path-xyz",
		Env:  []string{"OLLAMA_MODELS=" + filepath.Join(root, "ollama-models")},
		Args: []string{"--old=" + filepath.Join(data, "stt", "x.bin"), "--default=" + filepath.Join(childDataRoot(data), "old", "y")}}
	got := map[string]ChildAccess{}
	for _, a := range childAccessPlan(sp, dirs) {
		got[strings.ToLower(a.Path)] = a
	}
	if a := got[strings.ToLower(filepath.Join(root, "ollama-models"))]; a.Need != needModify || !a.inRoot || !a.ownData {
		t.Fatalf("the child's folder in children_data_dir: %+v", a)
	}
	if a := got[strings.ToLower(filepath.Join(data, "stt"))]; !strings.EqualFold(a.MoveTo, filepath.Join(root, "stt")) {
		t.Fatalf("data in the agent's folder must name children_data_dir as its place: %+v", a)
	}
	if a := got[strings.ToLower(filepath.Join(childDataRoot(data), "old", "y"))]; a.Need != needRead || a.inRoot || a.ownData {
		t.Fatalf("the default folder is not the children's data folder any more: %+v", a)
	}
}

// ADR-0180: delete on a volume's root does not count for a folder below it (the root cannot be deleted or renamed); delete
// on any other folder above, and delete-child or permissions on the root, still do.
func TestExposureMaskForVolumeRoot(t *testing.T) {
	if m := exposureMaskFor(`G:\`, exposeAncestor); m&accessDelete != 0 || m&fileDeleteChild == 0 || m&accessWriteDAC == 0 {
		t.Fatalf("volume root as ancestor: %#x", m)
	}
	if m := exposureMaskFor(`G:\models`, exposeAncestor); m&accessDelete == 0 {
		t.Fatalf("a folder as ancestor keeps delete: %#x", m)
	}
	if m := exposureMaskFor(`G:\`, exposeDir); m&accessDelete == 0 {
		t.Fatalf("the root itself as a program folder keeps delete: %#x", m)
	}
}
