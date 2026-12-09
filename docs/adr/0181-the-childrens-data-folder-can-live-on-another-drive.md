---
status: proposed
date: 2026-12-09
decision-makers: maintainer (proposed by Claude)
---

# The children's data folder can live on another drive

> Amends [ADR-0091](0091-windows-children-keep-their-data-outside-the-agents-folder.md) (where the children's data
> folder is) and the ancestor check of [ADR-0085](0085-children-start-only-from-folders-users-cannot-change.md) for a
> volume's root folder. Keeps [ADR-0088](0088-windows-children-run-as-local-service.md) unchanged.

## Context and Problem Statement

ADR-0091 puts the children's own data (Ollama's models, Strata's packs, caches) in a folder next to the agent's data
folder, `C:\ProgramData\skirnir-agent-children`. The location is derived, not configurable. On a node whose system drive
also holds other large, busy data (a development disk image, test models), the operator wants the model files on a second
NVMe so that loading a model does not compete with everything else on one drive, and so the system drive does not fill
up. Models are the largest data a node holds: tens to hundreds of gigabytes.

Two things stand in the way:

1. The folder cannot be named. A child's folder outside the children's data folder only gets read access (ADR-0088),
   while Ollama must write its model store (pulls, updates).
2. The ancestor check of ADR-0085, which `ensureChildRoot` also applies to the children's data folder, refuses every
   folder on a data drive that Windows formatted: the root of such a drive grants `Authenticated Users` modify, which
   includes delete on the root folder itself. Delete on a volume's root moves nothing, because the root can be neither
   deleted nor renamed, but the check counted it like delete on any other folder above.

## Decision Drivers

* The children's data keep the protection of ADR-0091: created by the agent, changeable by system and administrators
  only, refused while anyone else can change it or a folder above.
* The default stays as it is; an existing configuration works without edits.
* The agent checks the named folder itself (the tool does its job including the checks) instead of relying on the
  operator to create it with the right access.
* No new exception switch: the folder is either safe or refused.

## Considered Options

1. **A configuration key `children_data_dir`** that replaces the derived location; the agent treats it exactly like the
   default folder. Delete on a volume's root no longer counts as a way to change a folder below it.
2. **`write_paths` for a folder on the other drive**, no new key: the child's folder there would get modify like any
   other path, without the protected parent that ADR-0091 requires, and the ancestor check would still refuse it.
3. **A junction from the default folder to the other drive.** The agent refuses links on purpose (a grant would land on
   the link's target).
4. **Change the access list of the other drive's root** so the ancestor check passes. That edits a folder the operator
   uses for other things and has to be done by hand on every node.

## Decision Outcome

Chosen option: **1**.

* New top-level key `children_data_dir` (Windows only; agent 0.42.0). Empty = `<data folder>-children` as before.
  The configuration check refuses a path that is not absolute on a local drive (no network share), a drive root, any
  folder in or equal to `C:\Windows`, `C:\Program Files`, `C:\Program Files (x86)` or `C:\Users` (the agent grants each
  child modify on its first-level folder there), `C:\ProgramData` itself (folders in it are fine, the default is one), a
  path with `.` or `..` parts, and any folder that is, contains or lies inside the agent's data folder. On other platforms the key
  is refused (children run as the agent's own account there, ADR-0084).
* Everything ADR-0091 says about the children's data folder applies to the named folder: the agent creates it with the
  protected access list before the first start, refuses children with data there while anyone else can change it or a
  folder above, grants each child modify on its own folder in it, and names it as the place for data still in the agent's
  folder (`move_to`). The default folder next to the agent's is then an ordinary path.
* In the ancestor check, delete on a **volume's root folder** no longer counts. Delete-child, permissions, owner and full
  control on the root still count, and so does delete on every other folder above. This applies to the program check of
  ADR-0085 as well, for the same reason.
* Moving data from the old folder to the new one stays an operator step (stop the agent, move with administrator rights,
  change the paths in the configuration, start), as for ADR-0091.

### Consequences

* Good: models can live on a second drive with the same protection as on the system drive; no access list outside the
  agent's own folder has to be changed by hand.
* Good: a program or data folder on a formatted data drive is no longer refused only because of the drive root's
  delete entry.
* Bad: one more place to look when the agent refuses a child; `check-config` and the status name the folder in every
  refusal.
* Neutral: the drive itself must exist when the agent starts. A missing or removed drive refuses the children with data
  there, as a missing folder does today.

### Confirmation

* `agent/childdatadir_test.go`: the configuration check accepts a folder on another drive and refuses drive roots,
  relative and network paths, `..`, system folders, overlaps with the agent's data folder and the key on other platforms.
* `agent/childdatadir_windows_test.go`: with the key set, a child's folder in it is its own (modify), data in the agent's
  folder names it in `move_to`, the default folder is read only; delete on a volume root is not in the ancestor mask,
  delete on other folders and delete-child on the root are.
* The existing tests of ADR-0091 (`TestEnsureChildRoot`, `TestChildAccessPlanChildrenRoot`) run unchanged with the
  default.

## More Information

* Threat model: TM-14 (agent and children privileges on the host). The trust boundary does not move: the named folder gets
  the same protected access list as the default, created by the agent running as LocalSystem.
