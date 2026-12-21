#!/usr/bin/env python3
"""Run self-tests in parallel, each in its own process and temporary folder (ADR-0218).

    python test/run_selftests.py [--jobs N] test/selftest_a.py test/selftest_b.py ...
    python test/run_selftests.py test/selftest_*.py          # all self-tests of the checkout

Each file runs as `<this Python> <file>` from the current folder, at most N at a time (default: the CPUs this process
may use), with TMPDIR, TEMP and TMP set to a folder of its own that is removed afterwards. Per file, as it finishes:
`SELFTEST ok <file> (<s>s)`, or its whole output followed by `SELFTEST FAILED <file> (<s>s)`; the lines of one file
are never interleaved with another's. Then the five slowest files and the summary line
`SELFTESTS: <passed> passed, <failed> failed, <jobs> jobs, <s>s`.

Exit code 0 when every file passes, 1 when one fails, 2 when the arguments are refused (unknown option, a file that does
not exist, a job count that is not a positive number, no file at all); a refusal says why and runs nothing.
"""
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

SLOWEST = 5


def usable_cpus():
    """The CPUs this process may run on: a container's cpuset where the platform reports it, else all of them."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


def parse(argv):
    """(jobs, files) or a refusal text (str)."""
    jobs, files, rest = usable_cpus(), [], list(argv)
    while rest:
        arg = rest.pop(0)
        if arg == "--jobs":
            value = rest.pop(0) if rest else ""
            if not re.fullmatch(r"[1-9][0-9]{0,3}", value):
                return f"--jobs needs a positive number, got {value!r}"
            jobs = int(value)
        elif arg.startswith("-"):
            return f"unknown option {arg}"
        elif not os.path.isfile(arg):
            return f"no such file: {arg}"
        else:
            files.append(arg)
    if not files:
        return "no self-test given"
    return jobs, files


def run_one(path):
    """Run one file in its own temporary folder; (path, passed, seconds, output)."""
    tmp = tempfile.mkdtemp(prefix="selftest-")
    env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp)
    started = time.monotonic()
    done = subprocess.run([sys.executable, path], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace", check=False)
    seconds = time.monotonic() - started
    shutil.rmtree(tmp, ignore_errors=True)
    return path, done.returncode == 0, seconds, done.stdout


def main(argv):
    parsed = parse(argv)
    if isinstance(parsed, str):
        print(f"run_selftests: {parsed}")
        print(__doc__.split("\n\n")[1])
        return 2
    jobs, files = parsed
    results = []
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        # Reported here, in the main thread, as each finishes: one file's lines stay together.
        for future in concurrent.futures.as_completed([pool.submit(run_one, path) for path in files]):
            path, passed, seconds, output = future.result()
            results.append((path, passed, seconds))
            if not passed:
                print(output.rstrip("\n"))
            print(f"SELFTEST {'ok' if passed else 'FAILED'} {path} ({seconds:.1f}s)", flush=True)
    failed = sum(1 for r in results if not r[1])
    print("slowest: " + ", ".join(f"{os.path.basename(p)} {s:.1f}s"
                                  for p, _ok, s in sorted(results, key=lambda r: -r[2])[:SLOWEST]))
    print(f"SELFTESTS: {len(results) - failed} passed, {failed} failed, {jobs} jobs, {time.monotonic() - started:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
