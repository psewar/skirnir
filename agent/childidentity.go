package main

import (
	"fmt"
	"io"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
)

// ADR-0088: on Windows the children (Ollama, the STT service, Strata) run as NT AUTHORITY\LOCAL SERVICE instead of the
// agent's LocalSystem. They are the large code that handles network input (prompts, tool calls, audio); a bug in one of
// them no longer yields SYSTEM. The agent keeps LocalSystem for its own privileged functions (GPU guard, game detection,
// updates; ADR-0087 option 2 later).
//
// Before every start the agent derives the folders the child needs from its command line, cwd and env (plus read_paths and
// write_paths), checks each one as LOCAL SERVICE and grants what is missing: read on folders outside the agent's data
// folder, modify on the child's own folder in the children's data folder. The result is a fact in the status
// (children[].access) and in check-config. A child whose access cannot be established is refused like an exposed program
// (ADR-0085), never started with more rights instead.
//
// ADR-0091: the children's data lives next to the agent's folder, not in it (<data folder>-children, by default
// C:\ProgramData\skirnir-agent-children). LOCAL SERVICE cannot list the agent's folder (configuration, keys), and a program
// that normalises its paths - Go's filepath.EvalSymlinks, which Ollama calls on its manifests - must list every folder
// above a path. Each entry therefore also says whether the child can resolve it; data still in the agent's folder keeps its
// grant and names the folder it belongs in.

const (
	runAsLocalService = "localservice"
	runAsSystem       = "system"
	runAsAgent        = "agent" // other platforms: the agent's own account

	needRead   = "read"
	needModify = "modify"
)

// ChildAccess is one folder or file a LOCAL SERVICE child needs, and what the agent found or did.
type ChildAccess struct {
	Path  string `json:"path"`
	Need  string `json:"need"`  // read | modify
	From  string `json:"from"`  // program | cwd | env NAME | arg | read_paths | write_paths
	State string `json:"state"` // ok | granted | needs grant | not checked | missing | not granted: <why> | denied: <why>

	// Resolve: whether the child can resolve the path to its full form, i.e. list every folder above it; checked once
	// access is there: ok | <folder> cannot be listed ... | not checked: <why>. Not a refusal: only some programs need it.
	Resolve string `json:"resolve,omitempty"`
	// MoveTo: the child's data is still in the agent's own folder; where it belongs instead (ADR-0091).
	MoveTo string `json:"move_to,omitempty"`

	noGrant string // set: only checked, never granted (too broad, or the agent's own files)
	ownData bool   // the child's own folder, the first level of a data folder (created when missing)
	inRoot  bool   // in the children's data folder: that folder must exist and be changeable by system and admins only
	dir     bool
}

func (a ChildAccess) refuses() bool { return strings.HasPrefix(a.State, "denied") }

// childLaunch is what the platform hands the supervisor for one start: the process attributes (the token on Windows),
// the identity's own base environment (the child's env is appended) and what to release after the start.
type childLaunch struct {
	runAs   string
	attr    *syscall.SysProcAttr
	env     []string
	access  []ChildAccess
	release func()
}

// childDataRoot: the folder for the children's own data, next to the agent's data folder (ADR-0091).
func childDataRoot(dataDir string) string {
	d := filepath.Clean(dataDir)
	return filepath.Join(filepath.Dir(d), filepath.Base(d)+"-children")
}

// childDirs: the agent's data folder (the configuration's folder) and the children's data folder (ADR-0091) - next to it
// by default, elsewhere when children_data_dir names it (ADR-0181, e.g. on another drive for the models).
type childDirs struct{ data, root string }

func childDirsFor(dataDir, childrenDataDir string) childDirs {
	d := childDirs{data: filepath.Clean(dataDir), root: childDataRoot(dataDir)}
	if childrenDataDir != "" {
		d.root = filepath.Clean(childrenDataDir)
	}
	return d
}

// validateChildrenDataDir (ADR-0181): children_data_dir is Windows-only, an absolute local folder that is neither a drive
// root nor a system folder, and neither inside nor around the agent's data folder (configuration, keys). The agent creates
// it with the same protected access as the default folder and refuses the children while it is open to others.
func validateChildrenDataDir(dir, dataDir, goos string) error {
	if dir == "" {
		return nil
	}
	if goos != "windows" {
		return fmt.Errorf("children_data_dir applies only on Windows; here children run as the agent's own account (ADR-0084)")
	}
	if !winDrivePath.MatchString(dir) {
		return fmt.Errorf("children_data_dir %q is not an absolute path on a local drive (X:\\...)", dir)
	}
	for _, part := range strings.Split(dir, `\`) {
		if part == ".." || part == "." {
			return fmt.Errorf("children_data_dir %q contains %q; name the folder directly", dir, part)
		}
	}
	d, data := strings.TrimRight(dir, `\`), strings.TrimRight(dataDir, `\`)
	if len(d) <= 2 {
		return fmt.Errorf("children_data_dir %q is a drive root; name a folder on it", dir)
	}
	// the agent grants each child modify on its first-level folder in children_data_dir: never inside the system's or the
	// installed programs' folders or a user's profile. ProgramData itself is refused, folders in it are fine (the default).
	for _, sys := range []string{`C:\Windows`, `C:\Program Files`, `C:\Program Files (x86)`, `C:\Users`} {
		if winInside(d, sys) {
			return fmt.Errorf("children_data_dir %q is or lies in the system folder %s; name a folder of its own", dir, sys)
		}
	}
	if strings.EqualFold(d, `C:\ProgramData`) {
		return fmt.Errorf("children_data_dir %q is a system folder; name a folder of its own in it", dir)
	}
	if winInside(d, data) || winInside(data, d) {
		return fmt.Errorf("children_data_dir %q overlaps the agent's data folder %s (configuration, keys; ADR-0091)", dir, dataDir)
	}
	return nil
}

// winInside: p is base or below it, compared the way Windows compares paths (case-insensitive, backslashes).
func winInside(p, base string) bool {
	return strings.EqualFold(p, base) || (len(p) > len(base) && strings.EqualFold(p[:len(base)+1], base+`\`))
}

// childRunAs: the identity a child runs as on the given platform.
func childRunAs(sp ChildSpec, goos string) string {
	if goos != "windows" {
		return runAsAgent
	}
	if sp.RunAs == runAsSystem {
		return runAsSystem
	}
	return runAsLocalService
}

var winAbsPath = regexp.MustCompile(`^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+)`)

// winDrivePath: an absolute path on a local drive (no network share).
var winDrivePath = regexp.MustCompile(`^[A-Za-z]:\\`)

// validateRunAs: run_as is localservice (default) or system with a reason; the keys exist only on Windows.
func validateRunAs(sp ChildSpec, goos string) error {
	switch sp.RunAs {
	case "", runAsLocalService:
		if sp.RunAsReason != "" {
			return fmt.Errorf("children: %s: run_as_reason is only for run_as: system", sp.Name)
		}
	case runAsSystem:
		if strings.TrimSpace(sp.RunAsReason) == "" {
			return fmt.Errorf("children: %s: run_as: system needs run_as_reason - the child would run with the agent's "+
				"LocalSystem rights (ADR-0088)", sp.Name)
		}
	default:
		return fmt.Errorf("children: %s: run_as %q is not localservice or system", sp.Name, sp.RunAs)
	}
	if goos != "windows" {
		if sp.RunAs != "" || len(sp.ReadPaths) > 0 || len(sp.WritePaths) > 0 {
			return fmt.Errorf("children: %s: run_as, read_paths and write_paths apply only on Windows; here children run "+
				"as the agent's own account (ADR-0084)", sp.Name)
		}
		return nil
	}
	for _, p := range append(append([]string(nil), sp.ReadPaths...), sp.WritePaths...) {
		if !winAbsPath.MatchString(p) {
			return fmt.Errorf("children: %s: read_paths/write_paths entry %q is not an absolute path", sp.Name, p)
		}
	}
	return nil
}

// reportChildIdentities prints, for check-config, the identity of every enabled child and its access as checked now (no
// change). An error only when a child could not be started under its identity at all; missing grants are not an error,
// the agent sets them before the start.
func reportChildIdentities(specs []ChildSpec, dirs childDirs, w io.Writer) error {
	refused := 0
	for _, sp := range specs {
		if !sp.on() {
			continue
		}
		who, access, note, err := checkChildIdentity(sp, dirs)
		if err != nil {
			refused++
			fmt.Fprintf(w, "refused: child %s runs as %s, but: %v\n", sp.Name, who, err)
			continue
		}
		line := fmt.Sprintf("identity: child %s runs as %s", sp.Name, who)
		if who == runAsSystem {
			line += " (run_as_reason: " + sp.RunAsReason + ")"
		}
		if note != "" {
			line += "; " + note
		}
		fmt.Fprintln(w, line)
		for _, a := range access {
			if a.refuses() {
				refused++
			}
			fmt.Fprintf(w, "  access %-6s %-11s %s (%s)\n", a.Need, a.State, a.Path, a.From)
			if a.Resolve != "" && a.Resolve != "ok" {
				fmt.Fprintf(w, "    resolve: %s\n", a.Resolve)
			}
			if a.MoveTo != "" {
				fmt.Fprintf(w, "    move to %s (ADR-0091)\n", a.MoveTo)
			}
		}
	}
	if refused > 0 {
		return fmt.Errorf("%d child(ren) could not start under their identity", refused)
	}
	return nil
}
