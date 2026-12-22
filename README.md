# claude-guards

Guards for Claude Code: hooks that fix a tool call at the point of the mistake, or refuse it and tell the model what to do instead, and a watchdog that keeps subagents moving.

- **bash-guard** (Bash and Monitor, [`hooks/bash-guard.py`](hooks/bash-guard.py)): parses the command with `shfmt`.
  - Changes the command and lets it run: where `limited` can run, puts `limited -q --` in front of every Python process (`python`, `pip`, `uv`, `pytest`, `*.py`, `.venv/bin/*`, ...) and cargo test/build/bench, so each gets the memory and CPU cap; adds `-A` to `pgrep -f`/`pkill -f`, which otherwise match the calling shell, where `pgrep` has that option (procps-ng 4.0.1 or later).
  - Refuses, saying what to do instead: a job that would end without a completion notice (`nohup`, `setsid` or `disown` in a foreground call; a `&` job with no later `wait` or `kill`), and `limited -m` in a foreground call, which may queue.
  - In Claude Code's sandbox, which cannot reach systemd, the prefix runs the command without a cap.
  - **Your permission rules see the changed command.** `Bash(python3 *)` in `allow`, `ask` or `deny` no longer matches; add `Bash(limited -q -- python3 *)` next to it.
  - **The prefix starts programs, not shell aliases or functions.** An alias such as `python` or `pytest` in your shell profile is bypassed: the program of that name on `PATH` runs.
- **limited** ([`bin/limited`](bin/limited), on the Bash tool's `PATH` while the plugin is enabled): `limited [-m GB] [-t DURATION] -- COMMAND` runs a command in a transient systemd scope that caps memory (default 65% of RAM, no swap) and CPU for its whole process tree, so a runaway job is killed instead of freezing the machine; it also enforces a deadline, warns when the job stalls or leaves cores idle, logs every finished job's wall time and memory peak (`limited stats` per script), and sets `OMP_WAIT_POLICY=PASSIVE` unless the caller set it. `limited -q -- COMMAND` (the automatic prefix) applies only the caps: no deadline, messages or log. Options and mechanism: the script's header. Needs Linux, cgroup v2 and a systemd (254 or later) user session.
- **require-subagent-model** (Agent): refuses a subagent launch without an explicit `model` (forks exempt: they inherit the parent model) or without a wall-time budget `Budget: <N> min` in its prompt ([`hooks/require-subagent-model.sh`](hooks/require-subagent-model.sh)).
- **subagent velocity** (SessionStart, SubagentStart, plugin monitor): [`context/orchestrator.md`](context/orchestrator.md) lets the main agent delegate large work and makes it own its subagents' velocity; [`context/subagent.md`](context/subagent.md) tells each subagent to take the fastest path. The `subagent-watchdog` monitor ([`monitors/subagents.sh`](monitors/subagents.sh)) notifies the main agent of each background subagent's budget overruns (at its `Budget: <N> min`, default 20, and again at N + 5), stalled tool calls, long silent turns, periodic progress and finished work held alive by its own background task, so a stall is caught in minutes, not hours.

Needs `sh`, `jq`, `python3` and [`shfmt`](https://github.com/mvdan/sh) on `PATH` (without `shfmt` every Bash call is refused); the watchdog needs Linux `/proc`.

## Install

```
/plugin install guards --marketplace sasa-tomic/claude-guards
```

## Update

```
/plugin marketplace update claude-guards
```

Then `/plugin`, Installed tab, guards, Update now, then `/reload-plugins`.

## Remove

```
/plugin uninstall guards
/plugin marketplace remove claude-guards
/reload-plugins
```

## Test

```
python3 hooks/bash-guard.test.py
bash bin/limited.test.sh
sh hooks/require-subagent-model.test.sh
sh hooks/context.test.sh
sh monitors/subagents.test.sh
```

Each exits 1 on a wrong case and names it.
