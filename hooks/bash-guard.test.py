"""Self-check for bash-guard.py: python3 hooks/bash-guard.test.py"""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HOOK = pathlib.Path(__file__).with_name("bash-guard.py")
# systemd's default PATH: hooks of sessions started by a systemd unit get no ~/bin or ~/.local/bin
SYSTEMD_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


CAP = "limited -q -- "
# runs its arguments in a child cgroup without a memory controller, as a unit that manages its own cgroups does
IN_LEAF = ["sh", "-ec", 'cg=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup); mkdir $cg/leaf; echo 0 > $cg/leaf/cgroup.procs; '
           '! [ -e $cg/leaf/memory.max ]; exec "$@"', "sh"]


class BashGuard(unittest.TestCase):
    def hook(self, tool_input, tool="Bash", env=None, cap="infinity", start=()):
        """The hook in a systemd unit of its own with memory cap CAP, so a capped test runner does not leak in."""
        env = {"PATH": SYSTEMD_PATH, "XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"], **(env or {})}
        return subprocess.run(["systemd-run", "--user", "--pipe", "--wait", "--quiet", "--collect", f"-pMemoryMax={cap}",
                               "-pDelegate=yes", *(f"-E{k}={v}" for k, v in env.items()), *start, sys.executable, "-I", HOOK],
                              input=json.dumps({"tool_name": tool, "tool_input": tool_input}), text=True, capture_output=True)

    def check(self, want, message, cases, background=False, **kw):
        """Each case is refused (WANT 2) with MESSAGE, or runs unchanged (WANT 0)."""
        for command in cases:
            with self.subTest(command=command):
                run = self.hook({"command": command, "run_in_background": background}, **kw)
                self.assertEqual((run.returncode, run.stdout), (want, ""), run.stderr)
                self.assertIn(message, run.stderr)

    def fixes(self, cases, **kw):
        """Each case is written with its fixes marked: « » around text the guard inserts, «L» for CAP."""
        for marked in cases:
            with self.subTest(marked=marked):
                given = re.sub("«.*?»", "", marked)
                run = self.hook({"command": given, "timeout": 5}, **kw)
                self.assertEqual(run.returncode, 0, run.stderr)
                want = marked.replace("«L»", CAP).replace("«", "").replace("»", "")
                self.assertEqual(json.loads(run.stdout), {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "updatedInput": {"command": want, "timeout": 5}}})

    def test_refuses_detaching_command_in_foreground_call(self):
        self.check(2, "no completion notice", [
            "nohup python x.py > log 2>&1",
            "cd /a && nohup ~/bin/limited -- job",
            "ssh h 'cd /root && nohup job'",
            "setsid job",
            "for m in 5 3; do nohup job; done",
        ])

    def test_refuses_unwaited_background_job_in_any_call(self):
        self.check(2, "no completion notice", ["( python a.py > log 2>&1 & )", "cd x && job > log 2>&1 &"])
        self.check(2, "no completion notice", ["for v in a b; do job $v & done", "job & disown", "job & wait | cat", "job & wait |& cat"], background=True)

    def test_allows_waited_jobs_and_text_that_only_looks_like_one(self):
        self.check(0, "", ["for v in a b; do (cd $v && job) & done; wait", "a && b 2>&1 | c &>f; curl 'x?a=1&b=2'",
                           "cat > f <<EOF\nR & D\nnohup x\nEOF", "grep -c nohup /tmp/x.txt",
                           "command -v nohup", "command -pv setsid", "find . -name nohup",
                           "srv & sleep 1; curl x; kill $!"])
        self.check(0, "", ["setsid -w nohup job >log 2>&1 </dev/null & wait $!; tail -20 log",
                           "ssh h 'setsid -w nohup job >log 2>&1 </dev/null & wait $!'"], background=True)

    def test_makes_pgrep_by_full_command_line_ignore_its_own_shell(self):
        self.fixes(['P=$(pgrep« -A» -d" " -f "research/selloff.py"); for p in $P; do tail --pid=$p -f /dev/null; done',
                    'echo "é $(/usr/bin/pgrep« -A» -af job | cut -c1-9)"', "timeout 5 pkill« -A» --full job.py",
                    "cat <<EOF\n$(pgrep« -A» -f job)\nEOF", "pgrep« -A» -f '' \"\""])

    def test_refuses_self_matching_pgrep_in_quoted_code(self):
        self.check(2, "-A", ["bash -c 'pgrep job -f'", "ssh -p 22 h 'pkill -f job'"])

    def test_allows_pgrep_that_cannot_match_its_own_shell(self):
        self.check(0, "", ["pgrep -Aaf ximl.py", "pkill --ignore-ancestors -f job.py", "pgrep -d f job",
                           "pgrep --delimiter -f job", "pgrep -x python", 'grep -c "pgrep -f" notes.md'])

    def test_refuses_command_shfmt_cannot_parse(self):
        self.check(2, "cannot parse", ["echo $(", "ssh h 'echo $('"])

    def test_caps_python_and_heavy_cargo_jobs(self):
        self.fixes([
            "cd é && FOO=1 «L».venv/bin/python -m pytest tests/ 2>&1 | tail -1", "«L»python3 - <<'EOF'\nprint(1)\nEOF",
            'x="$(«L»pip3 list)"; for i in 1 2; do «L»./job.py $i; done', "«L»../venv/bin/ruff check",
            "«L»cargo +nightly test --release", "«L»uv run pytest", "f() { «L»python3 x.py; }; f",
        ])

    def test_caps_job_behind_wrappers_that_run_it(self):
        self.fixes([
            "«L»timeout -k 5 60 python3 x.py", "«L»env -u A B=1 nice -n 5 py.test", "ls | «L»xargs -I {} python3 {}",
            "«L»find . -name '*.txt' -exec python3 x.py {} +", "exec «L»python3 x.py", "command «L»cargo build",
        ])
        self.check(0, "", ["command -v python3", "timeout 5 grep pytest x", "find . -name '*.py'", "xargs rm x.py"])

    def test_caps_shell_whose_code_runs_a_heavy_job(self):
        self.fixes(['«L»timeout 60 bash -c "cd $d && python3 \\"$f\\""', "«L»bash -s <<EOF\ncargo nextest run\nEOF",
                    "«L»bash <<< 'cd x; pytest'"])
        self.check(0, "", ["bash -c 'limited -- python3 x.py'", "bash x.sh <<EOF\npython3 x.py\nEOF",
                           "cat <<< 'python3 x.py'"])

    def test_reads_command_words_from_the_scripts_variables(self):
        self.fixes(["PY=.venv/bin/python; «L»$PY x", "«L»$V/bin/python x", "«L»$PY x.py"])
        self.check(0, "", ['G=git; $G add x.py', 'L="limited -t 5m --"; $L python3 x.py', "$CMD x",
                           "S='ssh h'; $S 'python3 x.py'"])

    def test_keeps_nohup_setsid_in_front_of_the_cap(self):
        run = self.hook({"command": "setsid -w nohup python3 x.py & wait $!", "run_in_background": True})
        self.assertIn(f"setsid -w nohup {CAP}python3", run.stdout)

    def test_refuses_heavy_job_in_eval(self):
        self.check(2, "under `limited`", ["eval 'cd x && pytest -x'"])

    def test_leaves_capped_light_remote_jobs_and_functions_alone(self):
        self.check(0, "", ["limited -t 5m -- pytest -x", "cd x && ~/bin/limited -t 2h -- cargo test", "cargo fmt",
                           "PATH=/usr/bin python3 x.py", "export XDG_RUNTIME_DIR=/tmp/x; pytest",
                           "export PATH=\"$HOME/x:/usr/bin\"; python3 x.py", "command -p python3 x.py", "exec -c python3 x.py",
                           "exec -cl python3 x.py", "exec -a x -c python3 x.py", "command command -p python3 x.py",
                           "unset XDG_RUNTIME_DIR; pytest", "builtin unset XDG_RUNTIME_DIR; pytest", "unset -v PATH; pytest",
                           "grep -r pytest .", "echo cargo test", "ssh h 'cd /x && pytest'",
                           "pytest() { ls; }; pytest", "f() { ls; }; for t in f; do $t x.py; done"])
        self.fixes(["PATH=x:$PATH «L»python3 x.py", "PATH=x:$PATH; PATH=\"y:${PATH}\"; «L»pytest",
                    'python3() { command «L»python3 "$@"; }', "«L»python3 -m pytest limited",
                    "command -p ls; «L»pytest", "unset x; «L»pytest", "export PATH; «L»pytest", "exec -a x «L»python3 x.py"])

    def test_checks_monitor_commands_as_background_jobs(self):
        self.fixes(["«L»python3 x.py"], tool="Monitor")
        self.check(0, "", ["limited -m 4 -- job"], tool="Monitor")
        run = self.hook({"ws": {"url": "wss://x"}, "description": "x"}, tool="Monitor")
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))

    def test_names_the_missing_shfmt(self):
        self.check(2, "which is not on PATH", ["ls"], env={"PATH": "/nonexistent"})

    def test_refuses_memory_reservation_in_foreground_call(self):
        self.check(2, "foreground call", ["limited -m 4 -- python x.py", "cd a && ~/bin/limited -m8 -t 5m -- job",
                                          "bash -euo pipefail -c 'limited -m 2 -- job'"])

    def test_allows_reservation_in_background_and_foreground_without_one(self):
        self.check(0, "", ["limited -m 4 -- python x.py"], background=True)
        self.check(0, "", ["limited -t 5m -- job -m x", "limited ls", "limited python3 -m pytest"])

    def test_no_cap_where_limited_cannot_run_or_the_session_is_capped(self):
        self.check(0, "", ["pytest -x", "cargo test"], env={"XDG_RUNTIME_DIR": "/nonexistent"})
        self.check(0, "", ["pytest -x", "eval 'cargo test'"], cap="1G")
        self.check(0, "", ["pytest -x"], cap="1G", start=IN_LEAF)

    def test_inserts_no_option_the_installed_tools_lack(self):
        with tempfile.TemporaryDirectory() as old:  # systemd < 254 and procps < 4.0.1 (Ubuntu 22.04)
            for name in ("systemd-run", "pgrep", "pkill"):
                stub = pathlib.Path(old, name)
                stub.write_text("#!/bin/sh\necho ' -f, --full'\n")
                stub.chmod(0o755)
            self.check(0, "", ["python3 x.py", "eval 'pytest'", "pgrep -f job", "bash -c 'pkill -f job'"],
                       env={"PATH": f"{old}:{SYSTEMD_PATH}"})
            self.check(2, "-A", ["ssh h 'pkill -f job'"], env={"PATH": f"{old}:{SYSTEMD_PATH}"})


if __name__ == "__main__":
    unittest.main()
