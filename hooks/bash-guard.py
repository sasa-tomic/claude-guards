"""PreToolUse(Bash, Monitor): parse the command with shfmt, fix in place what has one safe fix, refuse the rest.
Fixed (the call runs with the changed command):
- Uncapped job: any Python process (launchers, *.py, .venv/bin) and cargo test/build/bench can take all memory and freeze the
  machine, so AUTO (`limited`, bin/limited) is put in front. Only where limited can run (can_limit()) and the session is not
  already in a memory-capped unit (capped()). Not seen: scripts run from files, code given to trap, a command passed to a
  function, held in a variable with several values or none, or behind a wrapper's `--option VALUE` (`--option=VALUE` is read).
  Also not seen: `export -n`/`declare +x` of PATH or XDG_RUNTIME_DIR, which limited needs: the capped job fails loudly.
- Self-matching pgrep: `pgrep -f`/`pkill -f` also matches the calling shell, whose command line holds the pattern, so a
  wait on it never ends and a pkill kills the caller. `-A` (--ignore-ancestors) excludes the caller; a pgrep without that
  option (procps-ng before 4.0.1, BSD) is left alone.
Refused:
- Detached job: nohup/setsid/disown in a foreground call, or a `&` job that no later `wait`/`kill` in the same shell
  ends, outlives the call, so Claude Code sends no completion notice and the session never learns the job ended.
- Reservation in a foreground call: `limited -m` may queue behind other sessions' reservations and block the call.
- A command shfmt cannot parse, and either fix where it cannot be spliced in (inside eval, or pgrep in quoted code).
Code given to bash/sh -c, a shell's heredoc or herestring, eval and ssh is checked the same way (ssh code runs elsewhere: no cap).
Registered as `python3 -I <this> || exit 2`: any error refuses the call.
"""
import functools
import json
import os
import pathlib
import re
import subprocess
import sys

DETACHERS = {"nohup", "setsid", "disown"}
ENDERS = {"wait", "kill"}
SHELLS = {"bash", "sh", "dash", "zsh"}
PGREP = {"pgrep", "pkill"}
PGREP_ARG_SHORT = set("dgGOPstuUFrq")
PGREP_ARG_LONG = {"delimiter", "pgroup", "group", "older", "parent", "session", "signal", "terminal", "euid", "uid",
                  "pidfile", "runstates", "cgroup", "ns", "nslist", "queue"}
# Commands that run the command in their arguments: (short options that take a separate argument, positionals before it)
THROUGH = {"exec": ("a", 0), "command": ("", 0), "builtin": ("", 0), "nohup": ("", 0), "setsid": ("", 0)}  # the prefix goes behind these
WRAPPERS = {**THROUGH, "env": ("uC", 0), "nice": ("n", 0), "ionice": ("cnp", 0), "time": ("fo", 0), "timeout": ("ks", 1),
            "stdbuf": ("ioe", 0), "xargs": ("adEILnPs", 0), "sudo": ("CDghpRrTtUu", 0), "flock": ("Ew", 1),
            "taskset": ("", 1), "chrt": ("DPT", 1), "find": ("", 0)}
DROPS = {"command": "p", "exec": "c"}  # options that replace PATH, or the environment, of the command behind
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
SSH = ("BbcDEeFIiJLlmOoPpQRSWw", 1)
PYTHON = re.compile(r"i?python[\d.]*|pip[\d.]*|uvx?|pytest|py\.test|jupyter|poetry|pipenv")
AUTO = "limited -q -- "
DYNAMIC = "\0"  # stands for text known only at run time
CARGO_HEAVY = {"test", "t", "build", "b", "bench", "nextest"}
NEW_SHELL = {"Subshell", "CmdSubst", "ProcSubst"}
HERESTRING = 63  # shfmt Redirect.Op of `<<<`
PIPES = {12, 13}  # shfmt BinaryCmd.Op of `|` and `|&`: each side runs in its own subshell
DETACHED = """Bash refused: this detaches a job, so no completion notice ever arrives.
- Normal job: drop nohup/setsid/disown and `&`, set run_in_background: true. It notifies on exit and survives dcp forks.
- Several jobs in one call: end it with `wait`, e.g. `for v in a b; do job $v & done; wait`; a helper job: `kill $!`.
- Job that must outlive Claude Code: detach it inside a run_in_background call that waits for it, e.g.
  local:  setsid -w nohup JOB >LOG 2>&1 </dev/null & wait $!; tail -20 LOG
  remote: ssh HOST 'setsid -w nohup JOB >LOG 2>&1 </dev/null & wait $!; tail -20 LOG'"""
SELF_MATCH = """Bash refused: `pgrep -f`/`pkill -f` without -A in quoted code also matches the calling shell, whose command line holds the
pattern: a wait on it never ends, a pkill kills the caller. Add -A (--ignore-ancestors), e.g. `pgrep -Af PATTERN`."""

UNCAPPED = """Bash refused: Python and cargo test/build/bench run under `limited`, which caps memory and CPU so a runaway
job is killed instead of freezing the machine. The guard adds it by itself except inside eval: write
`limited [-m GB] [-t DURATION] -- COMMAND` there (options: head of the limited script, `command -v limited`)."""
RESERVED_FG = """Bash refused: `limited -m` in a foreground call: the reservation queues a short job behind other sessions'
reservations (2026-12-16: a 2 s spread check sat queued behind 64 GB of model fits). Short job: drop -m (limited's
default cap still bounds it). Heavy job: keep -m and set run_in_background: true."""


@functools.cache
def offers(program, option):
    """PROGRAM is on PATH and its --help lists OPTION."""
    try:
        return option in subprocess.run([program, "--help"], text=True, capture_output=True).stdout
    except FileNotFoundError:
        return False


def can_limit():
    """Linux with cgroup v2, a systemd user manager, and a systemd-run with the option limited passes (systemd 254)."""
    return (os.path.exists("/sys/fs/cgroup/cgroup.controllers")
            and os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"), "systemd/private"))
            and offers("systemd-run", "--expand-environment"))


def capped():
    """The session runs in a cgroup with a memory cap of its own (a systemd unit with MemoryMax, e.g. a patrol), which
    already caps every job it starts. Only the nearest cgroup with a memory controller counts: the user slice above
    interactive sessions may be capped."""
    cgroup = pathlib.Path("/proc/self/cgroup").read_text().split("::", 1)[1].strip()
    leaf = pathlib.Path(f"/sys/fs/cgroup{cgroup}/memory.max")
    limits = (d / leaf.name for d in leaf.parents)
    return next((f.read_text().strip() for f in limits if f.exists()), "max") != "max"


class Unparsable(Exception):
    pass


def parse(script):
    try:
        run = subprocess.run(["shfmt", "-tojson"], input=script, text=True, capture_output=True)
    except FileNotFoundError:
        raise Unparsable("Bash refused: the guards plugin parses every command with shfmt, which is not on PATH. Ask the user to "
                         "install it: `apt install shfmt`, `brew install shfmt` or https://github.com/mvdan/sh/releases")
    if run.returncode:
        raise Unparsable(f"Bash refused: shfmt cannot parse the command, so the guards cannot check it:\n{run.stderr}")
    return json.loads(run.stdout)


def word(node, env):
    """The text of a shell word after quote removal; DYNAMIC for each part known only at run time. env: the script's
    literal assignments. shfmt 3.12 omits empty fields from its JSON: Value of '', Parts of "", Args of `x=1`."""
    def text(p, quoted):
        if p["Type"] == "Lit":
            return re.sub(r'\\([$`"\\\n])' if quoted else r"\\(.)", r"\1", p.get("Value", ""), flags=re.S)
        if p["Type"] == "SglQuoted":
            return p.get("Value", "")
        if p["Type"] == "DblQuoted":
            return "".join(text(q, True) for q in p.get("Parts", []))
        plain = p["Type"] == "ParamExp" and not p.keys() & {"Exp", "Index", "Repl", "Slice", "Length", "Excl", "Width"}
        return env.get(p["Param"]["Value"], DYNAMIC) if plain else DYNAMIC

    return "".join(text(p, False) for p in node["Parts"])


def self_matching(args):
    """pgrep/pkill args select by full command line (-f) without excluding the caller's ancestors (-A)."""
    full = ancestors = False
    args = iter(args)
    for a in args:
        if not a or a[0] != "-":
            continue
        if a.startswith("--"):
            name = a[2:].partition("=")[0]
            full |= name == "full"
            ancestors |= name == "ignore-ancestors"
            if name in PGREP_ARG_LONG and "=" not in a:
                next(args, None)
            continue
        for i, c in enumerate(a[1:], 1):
            full |= c == "f"
            ancestors |= c == "A"
            if c in PGREP_ARG_SHORT:
                if i == len(a) - 1:
                    next(args, None)
                break
    return full and not ancestors


def behind(args, options, positionals):
    """Index of the first word behind a command's options, VAR=value words and positionals."""
    i = 0
    while i < len(args) and (args[i][:1] == "-" or re.match(r"\w+=", args[i])):
        takes = args[i][:1] == "-" and args[i][1:2] != "-" and next((c for c in args[i][1:] if c in options), None)
        i += 2 if takes and args[i].index(takes) == len(args[i]) - 1 else 1
    return i + positionals


def option(args, letters):
    """Whether the wrapper args[0] gets one of the one-letter options, alone or in a cluster (-cl)."""
    own = args[1:1 + behind(args[1:], *WRAPPERS[os.path.basename(args[0])])]
    return any(a[:1] == "-" and set(letters) & set(a) for a in own)


def commands(args, wrappers):
    """Indices of the commands that args run: each of the given wrappers, last the command behind them (len(args) or more
    when there is none)."""
    run = [0]
    while (i := run[-1]) < len(args) and (name := os.path.basename(args[i])) in wrappers:
        if name == "command" and option(args[i:], "vV"):
            run.append(len(args))
        elif name == "find":
            run.append(next((j + 1 for j, a in enumerate(args) if j > i and a in FIND_EXEC), len(args)))
        else:
            run.append(i + 1 + behind(args[i + 1:], *wrappers[name]))
    return run


def heavy(args):
    """args (wrappers removed) start a Python process or cargo test/build/bench."""
    cmd = os.path.basename(args[0])
    if cmd == DYNAMIC:
        return any(PYTHON.fullmatch(os.path.basename(a)) or a.endswith(".py") for a in args[1:])
    words = [a for a in args[1:] if a and a[0] not in "-+"]
    return bool(PYTHON.fullmatch(cmd) or cmd.endswith(".py") or re.search(r"(^|/)\.?venv/bin/", args[0])
                or cmd == "cargo" and words and words[0] in CARGO_HEAVY)


def reserves(args):
    """limited's own options ask for a memory reservation: -m GB or -mGB."""
    return any(a.startswith("-m") for a in args[:behind(args, "mtic", 0)])


def nested_script(cmd, args, heredocs):
    """Code cmd hands to another shell: bash -c CODE, bash <<EOF, eval CODE..., ssh [OPTS] HOST CODE..."""
    if cmd in SHELLS:
        words = args[behind(args, "oO", 0):]
        if any(re.match(r"-\w*c", a) for a in args):
            return "".join(words[:1])
        return "" if words else "".join(heredocs)
    if cmd == "ssh":
        args = args[behind(args, *SSH):]
    elif cmd != "eval":
        return ""
    return " ".join(args)


def check(tree, background, refusals, local=True):
    """Add the reasons to refuse to refusals; return the fixes as {(byte offset, text to insert)}."""
    fixes = set()
    jobs, enders = [], []  # (shell, offset) of each `&` statement's end and of each wait/kill
    env, functions = {}, set()
    lost = set()  # variables limited needs that the script replaces or unsets: PATH without $PATH in it, XDG_RUNTIME_DIR

    def names(node):
        """Collect the literal assignments (one that gets several values is DYNAMIC) and the functions of the script."""
        for n in node if isinstance(node, list) else node.values():
            if isinstance(n, (list, dict)):
                names(n)
        if isinstance(node, dict) and node.get("Type") == "FuncDecl":
            functions.add(node["Name"]["Value"])
        if isinstance(node, dict) and "Name" in node and "Value" in node and "Parts" in (node["Value"] or ()):
            name, value = node["Name"]["Value"], word(node["Value"], {})
            env[name] = value if env.get(name, value) == value else DYNAMIC
            if name == "XDG_RUNTIME_DIR" or name == "PATH" and "$PATH" not in word(node["Value"], {"PATH": "$PATH"}):
                lost.add(name)

    def call(words, heredocs, shell):
        args, at = [], []  # the words, an unquoted $VAR split, and the node of each
        for w in words:
            text = word(w, env)
            for a in text.split() if [p["Type"] for p in w["Parts"]] == ["ParamExp"] else [text]:
                args.append(a)
                at.append(w)
        run = commands(args, WRAPPERS)
        t = run[-1]
        if DETACHERS & {os.path.basename(args[i]) for i in run if i < len(args)} and not background:
            refusals.add(DETACHED)
        if t >= len(args):
            return
        cmd, rest = os.path.basename(args[t]), args[t + 1:]
        if cmd in ENDERS:
            enders.append((shell, at[t]["Pos"]["Offset"]))
        if cmd in PGREP and self_matching(rest) and (not local or offers(cmd, "--ignore-ancestors")):
            fixes.add((at[t]["End"]["Offset"], " -A"))
        if cmd == "limited" and not background and reserves(rest):
            refusals.add(RESERVED_FG)
        cap = heavy(args[t:])
        nested = nested_script(cmd, rest, heredocs)
        if nested:
            inner = {text for _, text in check(parse(nested.replace(DYNAMIC, "$_dynamic_")), background, refusals, local and cmd != "ssh")}
            cap |= AUTO in inner
            if " -A" in inner:
                refusals.add(SELF_MATCH)
        if functions and args[0] in {*functions, DYNAMIC}:  # limited starts programs, not functions
            return
        if cmd == "unset":
            lost.update({"PATH", "XDG_RUNTIME_DIR"} & set(rest))
        *before, start = commands(args, THROUGH)
        drops = any(option(args[i:], DROPS.get(args[i], "")) for i in before)
        if not (cap and local and can_limit()) or lost or drops or capped():
            return
        if cmd == "eval":
            refusals.add(UNCAPPED)
        else:
            fixes.add((at[start]["Pos"]["Offset"], AUTO))

    def walk(node, shell):
        if isinstance(node, list):
            for n in node:
                walk(n, shell)
            return
        if not isinstance(node, dict):
            return
        if node.get("Type") in NEW_SHELL:
            shell = id(node)
        if node.get("Background"):
            jobs.append((shell, node["End"]["Offset"]))
        if (node.get("Cmd") or {}).get("Type") == "CallExpr" and node["Cmd"].get("Args"):
            stdin = [r["Word"] if r["Op"] == HERESTRING else r.get("Hdoc") for r in node.get("Redirs", [])]
            call(node["Cmd"]["Args"], [word(w, env) for w in stdin if w], shell)
        if node.get("Type") == "BinaryCmd" and node["Op"] in PIPES:
            walk(node["X"], id(node["X"]))
            walk(node["Y"], id(node["Y"]))
            return
        for value in node.values():
            walk(value, shell)

    names(tree)
    walk(tree, None)
    if any(not any(s == shell and e > end for s, e in enders) for shell, end in jobs):
        refusals.add(DETACHED)
    return fixes


def main():
    hook = json.load(sys.stdin)
    tool_input = hook["tool_input"]
    if "ws" in tool_input:  # a Monitor on a WebSocket runs no command
        return
    refusals, fixes = set(), set()
    try:
        background = hook["tool_name"] == "Monitor" or tool_input.get("run_in_background", False)
        fixes = check(parse(tool_input["command"]), background, refusals)
    except Unparsable as e:
        refusals.add(str(e))
    if refusals:
        print("\n".join(sorted(refusals)), file=sys.stderr)
        sys.exit(2)
    if fixes:
        command = tool_input["command"].encode()
        for offset, text in sorted(fixes, reverse=True):
            command = command[:offset] + text.encode() + command[offset:]
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "updatedInput": {**tool_input, "command": command.decode()}}}))


if __name__ == "__main__":
    main()
