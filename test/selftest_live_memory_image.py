#!/usr/bin/env python3
"""Self-test (TM-16, ADR-0197): the opt-in live memory smoke runs only a Hindsight image that Hindsight's own release
workflow signed, and runs it by the digest whose signature was checked.

`.github/workflows/live-memory.yml` hands the repository secret SKIRNIR_LIVE_TEST_LLM_KEY to the Hindsight container,
so whatever image runs there can read the key. The workflow accepts the image under its two official names, resolves a
tag to a digest, checks the cosign signature of that digest against Hindsight's release workflow and then starts exactly
that digest. Rejected variants first, then the shipped workflow. Runs without router, Docker and network."""
import copy
import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "live-memory.yml"
JOB = "live-memory"

INSTALLER = re.compile(r"sigstore/cosign-installer@[0-9a-f]{40}")
# cosign v3.1.6 fixes four advisories in `cosign verify` (GHSA-2x42-5f92-cm4x, GHSA-vv3j-mww7-7h5p, GHSA-m887-h3mp-ww97,
# GHSA-8984-84r5-8mvx); the installer's default at the pinned commit is older.
MIN_COSIGN = (3, 1, 6)
ISSUER = "--certificate-oidc-issuer https://token.actions.githubusercontent.com"
IDENTITY = ("--certificate-identity-regexp "
            r"'^https://github\.com/hindsightai/hindsight/\.github/workflows/release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$'")
NAME_RE_LINE = re.compile(r"^\s*name_re='([^']*)'\s*$", re.MULTILINE)
VERIFIED_REF = "${{ steps.image.outputs.ref }}"
DIGEST = "sha256:" + "ab" * 32

ACCEPTED_NAMES = (
    "images.hindsight.ai/hindsight:latest",
    "images.hindsight.ai/hindsight:1.3.2-slim",
    "ghcr.io/vectorize-io/hindsight:1.3.2",
    f"images.hindsight.ai/hindsight@{DIGEST}",
    f"ghcr.io/vectorize-io/hindsight@{DIGEST}",
)
REFUSED_NAMES = (
    "docker.io/library/hindsight:latest",
    "ghcr.io/vectorize-io/hindsight-api:1.3.2",
    "images.hindsight.ai/hindsight",
    "images.hindsight.ai/hindsight:latest; echo injected",
    "images.hindsight.ai/hindsight:-latest",
    "images.hindsight.ai/hindsight/../other:1",
    "images.hindsight.ai.example.org/hindsight:1",
    "registry.example.org/images.hindsight.ai/hindsight:1",
    "images.hindsight.ai/hindsight@sha256:AB",
    "images.hindsight.ai/hindsight:1\nother",
)


def steps(workflow):
    """The steps of the live memory job, or [] when the workflow has no such job."""
    jobs = workflow.get("jobs") if isinstance(workflow, dict) else None
    job = jobs.get(JOB) if isinstance(jobs, dict) else None
    found = job.get("steps") if isinstance(job, dict) else None
    return [step for step in found if isinstance(step, dict)] if isinstance(found, list) else []


def version(text):
    """`v3.1.6` as (3, 1, 6), anything else as None."""
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", str(text or "").strip())
    return tuple(int(part) for part in m.groups()) if m else None


def name_pattern(run):
    """The image name check of the verify step, as a pattern for re.fullmatch, or None when it is missing or unanchored.

    The workflow tests it with bash `[[ =~ ]]` (POSIX ERE), where `$` matches only at the end of the string; fullmatch
    over the pattern without its anchors behaves the same, also for a trailing newline."""
    m = NAME_RE_LINE.search(run)
    if not m:
        return None
    pattern = m.group(1)
    if not (pattern.startswith("^") and pattern.endswith("$")):
        return None
    return re.compile(pattern[1:-1])


def findings(workflow):
    """Everything that would let the smoke run an image Hindsight's release workflow did not sign, as messages."""
    found = []
    all_steps = steps(workflow)
    if not all_steps:
        return [f"job {JOB} has no steps"]
    installer = next((i for i, s in enumerate(all_steps) if INSTALLER.fullmatch(str(s.get("uses", "")))), None)
    verify = next((i for i, s in enumerate(all_steps) if s.get("id") == "image"), None)
    start = next((i for i, s in enumerate(all_steps) if "docker run" in str(s.get("run", ""))), None)
    if installer is None:
        found.append("no sigstore/cosign-installer step pinned to a commit")
    else:
        release = version((all_steps[installer].get("with") or {}).get("cosign-release"))
        if release is None or release < MIN_COSIGN:
            found.append(f"cosign-release must name v{'.'.join(map(str, MIN_COSIGN))} or later")
    if verify is None:
        found.append("no verify step with id image")
    if start is None:
        found.append("no step starts the Hindsight container")
    if None in (installer, verify, start):
        return found
    if not installer < verify < start:
        found.append("cosign must be installed before the verify step, and the image verified before it starts")
    run = str(all_steps[verify].get("run", ""))
    for needle, why in ((ISSUER, "the signature's issuer is not GitHub Actions"),
                        (IDENTITY, "the signature's identity is not Hindsight's release workflow at a version tag"),
                        ('"$repo@$digest"', "cosign does not verify the resolved digest"),
                        ('echo "ref=$repo@$digest" >> "$GITHUB_OUTPUT"', "the verified digest is not handed on")):
        if needle not in run:
            found.append(f"verify step: {why}")
    if "cosign verify" not in run:
        found.append("verify step does not run cosign verify")
    pattern = name_pattern(run)
    if pattern is None:
        found.append("verify step has no anchored name_re")
    else:
        found += [f"name check refuses official image {name!r}" for name in ACCEPTED_NAMES if not pattern.fullmatch(name)]
        found += [f"name check accepts {name!r}" for name in REFUSED_NAMES if pattern.fullmatch(name)]
    env = all_steps[start].get("env") or {}
    if env.get("LIVE_IMAGE") != VERIFIED_REF:
        found.append(f"the container must start from {VERIFIED_REF}, not {env.get('LIVE_IMAGE')!r}")
    if "@sha256:*" not in str(all_steps[start].get("run", "")):
        found.append("the start step does not refuse a reference without a digest")
    for i, step in enumerate(all_steps):
        if i != verify and "inputs.image" in yaml.safe_dump(step):
            found.append(f"step {step.get('name') or step.get('uses') or i} uses the unverified inputs.image")
    return found


def mutated(base, change):
    """A copy of the workflow with `change` applied to its job's own step list (steps() returns a filtered copy)."""
    workflow = copy.deepcopy(base)
    change(workflow["jobs"][JOB]["steps"], workflow)
    return workflow


def by_id(all_steps, step_id):
    return next(s for s in all_steps if s.get("id") == step_id)


def starter(all_steps):
    return next(s for s in all_steps if "docker run" in str(s.get("run", "")))


def installer_step(all_steps):
    return next(s for s in all_steps if INSTALLER.fullmatch(str(s.get("uses", ""))))


def main():
    shipped = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    rejected = {
        "no cosign installer": lambda s, w: s.remove(installer_step(s)),
        "installer by tag, not commit": lambda s, w: installer_step(s).update(uses="sigstore/cosign-installer@v4"),
        "cosign before the advisories were fixed": lambda s, w: installer_step(s)["with"].update({"cosign-release": "v3.1.5"}),
        "no cosign version": lambda s, w: installer_step(s).pop("with"),
        "no verify step": lambda s, w: s.remove(by_id(s, "image")),
        "verify after start": lambda s, w: s.append(s.pop(s.index(by_id(s, "image")))),
        "start from the input": lambda s, w: starter(s)["env"].update(LIVE_IMAGE="${{ inputs.image }}"),
        "start without digest check": lambda s, w: starter(s).update(
            run=starter(s)["run"].replace("[[ \"$LIVE_IMAGE\" == *@sha256:* ]]", "true")),
        "identity of any repository": lambda s, w: by_id(s, "image").update(
            run=by_id(s, "image")["run"].replace("hindsightai/hindsight", "[^/]+/hindsight")),
        "identity not anchored": lambda s, w: by_id(s, "image").update(
            run=by_id(s, "image")["run"].replace("'^https://github", "'https://github")),
        "verify the tag, run the digest": lambda s, w: by_id(s, "image").update(
            run=by_id(s, "image")["run"].replace('"$repo@$digest" > /dev/null', '"$LIVE_IMAGE" > /dev/null')),
        "any registry": lambda s, w: by_id(s, "image").update(
            run=by_id(s, "image")["run"].replace(r"(images\.hindsight\.ai/hindsight|", r"(.+|")),
        "name check unanchored": lambda s, w: by_id(s, "image").update(
            run=by_id(s, "image")["run"].replace("name_re='^(", "name_re='(")),
    }
    failures = 0
    for label, change in rejected.items():
        found = findings(mutated(shipped, change))
        ok = bool(found)
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'} rejected: {label}" + (f" ({found[0]})" if found else " was accepted"))
    found = findings(shipped)
    failures += bool(found)
    print(f"{'PASS' if not found else 'FAIL'} the shipped workflow verifies the image before it runs it"
          + "".join(f"\n  {line}" for line in found))
    print(f"{len(rejected) + 1 - failures}/{len(rejected) + 1} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
