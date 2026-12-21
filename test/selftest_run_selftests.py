"""Self-test of test/run_selftests.py, the parallel self-test runner (ADR-0218). Runs without router and network.

Writes small test files into a temporary folder and runs the runner on them: report lines, a failing file's whole
output kept together, the exit codes, files really running at the same time (two files that each wait for the
other's mark, so no time limit decides), a temporary folder of each file's own, and the refused arguments.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
RUNNER = os.path.join(HERE, "run_selftests.py")
FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def write(folder, name, body):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path


def runner(*args):
    done = subprocess.run([sys.executable, RUNNER, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace", check=False)
    return done.returncode, done.stdout.splitlines()


# Waits for the other file's mark, so it ends only when both run at the same time; after 30 s it gives up and fails.
WAIT_FOR = """import os, sys, time
folder = {folder!r}
open(os.path.join(folder, {mine!r}), "w").close()
end = time.monotonic() + 30
while not os.path.exists(os.path.join(folder, {other!r})) and time.monotonic() < end:
    time.sleep(0.05)
sys.exit(0 if os.path.exists(os.path.join(folder, {other!r})) else 1)
"""

with tempfile.TemporaryDirectory() as work:
    ok_file = write(work, "selftest_good.py", "print('fine')\n")
    bad_a = write(work, "selftest_bad_a.py", "import sys\nfor i in range(1, 21):\n    print('a line', i)\nsys.exit(3)\n")
    bad_b = write(work, "selftest_bad_b.py", "import sys\nfor i in range(1, 21):\n    print('b line', i)\nsys.exit(1)\n")

    code, lines = runner("--jobs", "2", ok_file)
    check("a passing file: exit 0 and an ok line with its time", code == 0
          and any(line.startswith(f"SELFTEST ok {ok_file} (") for line in lines), lines)
    check("a passing file: its output is not shown", not any("fine" == line for line in lines), lines)
    check("summary line counts it", lines[-1].startswith("SELFTESTS: 1 passed, 0 failed, 2 jobs, "), lines[-1:])

    code, lines = runner("--jobs", "3", ok_file, bad_a, bad_b)
    check("a failing file: exit 1", code == 1, code)
    for name, path in (("a", bad_a), ("b", bad_b)):
        end = lines.index(next(line for line in lines if line.startswith(f"SELFTEST FAILED {path} (")))
        block = lines[end - 20:end]
        check(f"failing file {name}: its whole output, together, directly before its FAILED line",
              block == [f"{name} line {i}" for i in range(1, 21)], block)
    check("summary counts passed and failed", lines[-1].startswith("SELFTESTS: 1 passed, 2 failed, 3 jobs, "),
          lines[-1:])
    check("the slowest files are named", any(line.startswith("slowest: ") for line in lines), lines)

    marks = os.path.join(work, "marks")
    os.mkdir(marks)
    one = write(work, "selftest_one.py", WAIT_FOR.format(folder=marks, mine="one", other="two"))
    two = write(work, "selftest_two.py", WAIT_FOR.format(folder=marks, mine="two", other="one"))
    code, lines = runner("--jobs", "2", one, two)
    check("two jobs run two files at the same time (each waits for the other's mark)", code == 0, lines)

    show_tmp = "import os, tempfile\nprint(os.environ['TMPDIR'], os.environ['TEMP'], os.environ['TMP'])\n" \
               "print(tempfile.gettempdir())\nraise SystemExit(1)\n"
    tmp_a, tmp_b = write(work, "selftest_tmp_a.py", show_tmp), write(work, "selftest_tmp_b.py", show_tmp)
    code, lines = runner("--jobs", "2", tmp_a, tmp_b)
    folders = [line for line in lines if os.path.basename(line).startswith("selftest-")]
    own = [line for line in folders if " " not in line]
    check("each file gets a temporary folder of its own", len(own) == 2 and own[0] != own[1], lines)
    check("TMPDIR, TEMP and TMP name the same folder",
          all(len(set(line.split(" "))) == 1 for line in folders if " " in line), folders)
    check("the folders are removed afterwards", not any(os.path.exists(path) for path in own), own)

    # Rejected cases: nothing runs, exit 2, and the reason is named.
    for args, reason in ((["--jobs", "0", ok_file], "--jobs needs a positive number"),
                         (["--jobs", "abc", ok_file], "--jobs needs a positive number"),
                         (["--jobs"], "--jobs needs a positive number"),
                         (["--fast", ok_file], "unknown option --fast"),
                         ([os.path.join(work, "selftest_missing.py")], "no such file"),
                         ([], "no self-test given")):
        code, lines = runner(*args)
        check(f"refused {[os.path.basename(a) for a in args[:2]]}: exit 2, says '{reason}', runs nothing",
              code == 2 and lines and reason in lines[0] and not any(line.startswith("SELFTEST") for line in lines),
              (code, lines[:2]))

print(f"{'all checks passed' if not FAILS else f'{len(FAILS)} check(s) failed'}")
sys.exit(1 if FAILS else 0)
