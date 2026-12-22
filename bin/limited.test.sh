#!/usr/bin/env bash
# Tests for limited (default: next to this file, or $1): deadline, extend, idle kill, cpu warning, caps, ls, arguments.
set -u
L=$(realpath "${1:-$(dirname "$0")/limited}")
export LIMITED_SAMPLE_S=1 LIMITED_LOG=$(mktemp) LIMITED_STATE=$(mktemp -d)  # the suite stays out of the real footprint log and job state (a -m test would queue behind real jobs)
fail=0
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1: $2"; fail=1; }

# the deadline kills the job, exit 124, and says how to extend
t0=$EPOCHSECONDS
err=$("$L" -t 3s -i 0 -- sleep 60 2>&1 >/dev/null); rc=$?
dt=$(( EPOCHSECONDS - t0 ))
[[ $rc -eq 124 && $dt -lt 10 && $err == *"past its deadline"*"limited extend"* ]] && ok "deadline kill" || bad "deadline kill" "rc=$rc dt=$dt err=$err"

# extend by the pid of any job process moves the deadline: a 3s job extended to 8s lives ~8s
f=$(mktemp)
"$L" -t 3s -i 0 -- sh -c 'echo $$ > '"$f"'; sleep 60' 2>"$f.err" & lp=$!
for _ in $(seq 50); do [[ -s $f ]] && break; sleep 0.2; done; [[ -s $f ]] || { bad extend "job never started: $(<"$f.err")"; exit 1; }
t0=$EPOCHSECONDS
out=$("$L" extend "$(<"$f")" 8s); erc=$?
wait $lp; rc=$?; dt=$(( EPOCHSECONDS - t0 ))
[[ $erc -eq 0 && $out == *deadline* && $rc -eq 124 && $dt -ge 7 && $dt -le 11 ]] && ok "extend" || bad "extend" "erc=$erc out=$out rc=$rc dt=$dt err=$(<"$f.err")"
rm -f "$f" "$f.err"

# extend refuses a process outside any job
err=$("$L" extend 1 1h 2>&1); rc=$?
[[ $rc -eq 1 && $err == *"not in a limited job"* ]] && ok "extend refuses foreign pid" || bad "extend refuses foreign pid" "rc=$rc err=$err"

# mem raises a running job's cap and its reservation together; the done line reports the new cap (2026-12-16: a #800 fit
# was OOM-killed at -m 4 while its siblings ran at 3.6-4.2 GB; raising them meant a hand edit of the scope and .cap)
f=$(mktemp)
"$L" -m 1 -t 1m -i 0 -- sh -c 'echo $$ > '"$f"'; sleep 2' 2>"$f.err" & lp=$!
for _ in $(seq 50); do [[ -s $f ]] && break; sleep 0.2; done
unit=$(sed -n 's|.*/\(limited-[0-9]*-[0-9]*\)\.scope$|\1|p' "/proc/$(<"$f")/cgroup")
out=$("$L" mem "$(<"$f")" 2); mrc=$?
cap=$(systemctl --user show "$unit.scope" -p MemoryMax --value); read -r _ resv _ < "$LIMITED_STATE/$unit.cap"
wait $lp
[[ $mrc -eq 0 && $out == *"$unit memory cap 2 GB"* && $cap -eq $((2 << 30)) && $resv -eq 2 && $(<"$f.err") == *"of 2 GB"* ]] \
  && ok "mem" || bad "mem" "mrc=$mrc out=$out cap=$cap resv=$resv err=$(<"$f.err")"
rm -f "$f" "$f.err"
err=$("$L" mem 1 2 2>&1); rc=$?
[[ $rc -eq 1 && $err == *"not in a limited job"* ]] && ok "mem refuses foreign pid" || bad "mem refuses foreign pid" "rc=$rc err=$err"

# a deadline warning comes before the deadline kill, naming the extend command
err=$("$L" -t 4s -i 0 -- sleep 60 2>&1 >/dev/null); rc=$?
[[ $rc -eq 124 && $err == *"deadline in "*"limited extend"*"past its deadline"* ]] && ok "deadline warning" || bad "deadline warning" "rc=$rc err=$err"

# a job ending before the first sample gets no warning at all
err=$("$L" -- sleep 0.5 2>&1 >/dev/null)
[[ $err != *"limited: cpu"* && $err != *"deadline"* && $err == "limited: done: exit 0 "* ]] && ok "no warnings when short" || bad "no warnings when short" "err=$err"

# an idle (stalled) job is killed after the idle window, exit 124
t0=$EPOCHSECONDS
err=$("$L" -i 3s -- sleep 60 2>&1 >/dev/null); rc=$?
dt=$(( EPOCHSECONDS - t0 ))
[[ $rc -eq 124 && $dt -lt 10 && $err == *"idle:"* ]] && ok "idle kill" || bad "idle kill" "rc=$rc dt=$dt err=$err"

# a busy job is not killed as idle, and keeps its own exit code
err=$("$L" -i 2s -- timeout 5 sh -c 'while :; do :; done' 2>&1 >/dev/null); rc=$?
[[ $rc -eq 124 && $err != *"limited: killed"* ]] && ok "busy job not idle" || bad "busy job not idle" "rc=$rc err=$err"
err=$("$L" -- sh -c 'exit 7' 2>&1 >/dev/null); rc=$?
[[ $rc -eq 7 && $err == "limited: done: exit 7 after "*"s, memory peak 0.0 of "*" GB (sh)" ]] && ok "exit code passthrough, done line" || bad "exit code passthrough, done line" "rc=$rc err=$err"

# -q: the job replaces limited (same PID, so signals and exit code are its own) under the caps; its command line stays out
# of the log, the output and the unit description (which goes to the journal); no other option goes with -q
n=$(wc -l < "$LIMITED_LOG"); f=$(mktemp)
"$L" -q -- sh -c 'echo $$ > "$1"; exec sleep 60' x "$f" 2>"$f.err" & lp=$!
for _ in $(seq 50); do [[ -s $f ]] && break; sleep 0.1; done
cg=$(sed -n 's/^0:://p' "/proc/$lp/cgroup"); desc=$(systemctl --user show "$(basename "$cg")" -p Description --value)
max=$(<"/sys/fs/cgroup$cg/memory.max"); kill $lp; wait $lp; rc=$?
[[ $(<"$f") -eq $lp && $cg == */claude-limited.slice/* && $max -gt 0 && $desc == limited && $rc -eq 143 && ! -s $f.err \
   && $(wc -l < "$LIMITED_LOG") -eq $n ]] && ok "quiet" || bad "quiet" "job=$(<"$f") lp=$lp cg=$cg max=$max desc=$desc rc=$rc err=$(<"$f.err")"
rm -f "$f" "$f.err"
"$L" -q -m 1 -- true 2>/dev/null; rc=$?; "$L" -m 1 -q -- true 2>/dev/null; rc2=$?
[[ $rc -eq 2 && $rc2 -eq 2 ]] && ok "quiet takes no option" || bad "quiet takes no option" "rc=$rc rc2=$rc2"

# in Claude Code's sandbox (no systemd) -q runs the job uncapped; without -q limited fails
err=$(SANDBOX_RUNTIME=1 XDG_RUNTIME_DIR=/nonexistent "$L" -q -- sh -c 'echo "$1"; exit 3' x 'a b' 2>&1); rc=$?
SANDBOX_RUNTIME=1 XDG_RUNTIME_DIR=/nonexistent DBUS_SESSION_BUS_ADDRESS= "$L" -- true 2>/dev/null; rc2=$?
[[ $rc -eq 3 && $err == "a b" && $rc2 -ne 0 ]] && ok "sandbox" || bad "sandbox" "rc=$rc err=$err rc2=$rc2"

# each signal reaches the job as that signal and the job's own exit code comes back, also 0 (env: bash starts a `&` command with SIGINT and SIGQUIT ignored); SIGKILL of
# limited kills the job too
f=$(mktemp)
for s in HUP:42 INT:0 QUIT:42 TERM:0 USR1:42 USR2:0; do
  : > "$f"; want=${s#*:} s=${s%:*}
  env --default-signal "$L" -- bash -c 'trap "exit $3" $1; echo $$ > "$2"; for _ in $(seq 50); do sleep 0.1; done' x $s "$f" $want 2>/dev/null & lp=$!
  for _ in $(seq 50); do [[ -s $f ]] && break; sleep 0.1; done
  kill -$s $lp; wait $lp; rc=$?
  [[ $rc -eq $want ]] && ok "forwards SIG$s" || bad "forwards SIG$s" "rc=$rc"
done
: > "$f"
"$L" -- bash -c 'echo $$ > "$1"; exec sleep 60' x "$f" & lp=$!
for _ in $(seq 50); do [[ -s $f ]] && break; sleep 0.1; done
kill -KILL $lp; wait $lp 2>/dev/null
for _ in $(seq 20); do kill -0 "$(<"$f")" 2>/dev/null || break; sleep 0.1; done
kill -0 "$(<"$f")" 2>/dev/null && bad "SIGKILL kills the job" "pid $(<"$f") lives" || ok "SIGKILL kills the job"
rm -f "$f"

# a signal that arrives while limited cleans up after the job changes neither the exit code nor the cleanup
shim=$(mktemp -d) late=$(mktemp -d)
printf '#!/bin/bash\n[[ $* == *" show "*Result* ]] && kill -TERM "$LATE"\nexec %s "$@"\n' "$(command -v systemctl)" > "$shim/systemctl"; chmod +x "$shim/systemctl"
LIMITED_STATE=$late bash -c 'export LATE=$$ PATH="$1:$PATH"; exec "$2" -- true' x "$shim" "$L" 2>/dev/null; rc=$?
left=$(ls "$late" | grep -v "^admit.lock$")  # the lock is permanent
[[ $rc -eq 0 && -z $left ]] && ok "late signal" || bad "late signal" "rc=$rc left=$left"
rm -r "$shim" "$late"

# nothing of limited outlives the job and holds the caller's pipe open (a sampling `sleep` did, up to one sample)
t0=$EPOCHSECONDS; LIMITED_SAMPLE_S=8 "$L" -- true 3>&1 2>/dev/null | cat; dt=$(( EPOCHSECONDS - t0 ))
[[ $dt -lt 5 ]] && ok "no leftover process" || bad "no leftover process" "dt=$dt"

# a raised floor kills a job that uses less than it
err=$("$L" -i 3s -c 2 -- timeout 30 sh -c 'while :; do :; done' 2>&1 >/dev/null); rc=$?
[[ $rc -eq 124 && $err == *"idle:"*"floor 2"* ]] && ok "idle floor" || bad "idle floor" "rc=$rc err=$err"

# -i 0 overrides LIMITED_IDLE
err=$(LIMITED_IDLE=2s "$L" -t 5s -i 0 -- sleep 60 2>&1 >/dev/null); rc=$?
[[ $rc -eq 124 && $err != *"idle:"* && $err == *deadline* ]] && ok "idle kill off" || bad "idle kill off" "rc=$rc err=$err"

# a stalled job gets a cpu warning at the first sample and every 3 samples, and is not killed by default
err=$("$L" -- sleep 4.5 2>&1 >/dev/null); rc=$?
n=$(grep -c '^limited: cpu: job used 0.0[0-4] cores' <<< "$err")
[[ $rc -eq 0 && $n -eq 2 && $err != *killed* ]] && ok "cpu warning when stalled" || bad "cpu warning when stalled" "rc=$rc n=$n err=$err"
# a busy job is warned only for an idle machine: every warning reports >= a quarter of the cores idle
err=$("$L" -c 0 -- timeout 4.5 sh -c 'while :; do :; done' 2>&1 >/dev/null)
bad_lines=$(awk -v n="$(nproc --all)" '/^limited: cpu:/ { if ($8 < n / 4) print }' <<< "$err")
[[ -z $bad_lines ]] && ok "cpu warning only for idle machine" || bad "cpu warning only for idle machine" "$bad_lines"
# LIMITED_IDLE turns the idle kill on without -i
err=$(LIMITED_IDLE=3s "$L" -- sleep 60 2>&1 >/dev/null); rc=$?
[[ $rc -eq 124 && $err == *"killed: idle:"* ]] && ok "LIMITED_IDLE" || bad "LIMITED_IDLE" "rc=$rc err=$err"

# caps: claude-limited.slice gets 65% of MemTotal, the scope -m GB, no swap; OMP_WAIT_POLICY defaults to PASSIVE and
# NUMPY_MADVISE_HUGEPAGE to 0, GLIBC_TUNABLES to fixed 256/512 MB malloc thresholds; a caller's values win
gb=$(awk '$1 == "MemTotal:" { print int($2 * 0.65 / 1048576) }' /proc/meminfo)
out=$(env -u GLIBC_TUNABLES "$L" -m 3 -- sh -c 'c=/sys/fs/cgroup$(sed -n "s/^0:://p" /proc/self/cgroup); cat $c/memory.max $c/memory.swap.max $c/../memory.max; basename $(dirname $c); echo $OMP_WAIT_POLICY $NUMPY_MADVISE_HUGEPAGE $GLIBC_TUNABLES')
[[ $out == "$((3 << 30))"$'\n'0$'\n'"$((gb << 30))"$'\n'claude-limited.slice$'\n''PASSIVE 0 glibc.malloc.mmap_threshold=268435456:glibc.malloc.trim_threshold=536870912' ]] && ok "caps" || bad "caps" "out=$out gb=$gb"
out=$(OMP_WAIT_POLICY=ACTIVE NUMPY_MADVISE_HUGEPAGE=1 GLIBC_TUNABLES=glibc.malloc.check=0 "$L" -- sh -c 'echo $OMP_WAIT_POLICY $NUMPY_MADVISE_HUGEPAGE $GLIBC_TUNABLES')
[[ $out == 'ACTIVE 1 glibc.malloc.check=0' ]] && ok "caller env kept" || bad "caller env kept" "out=$out"

# ls drops the files of a job whose limited died without cleanup (98 of 99 state files were such leftovers, 2026-12-14)
st=$LIMITED_STATE; sh -c true & dead=$!; wait $dead
echo 0 > "$st/limited-$dead-0.deadline"; echo "$dead 0 gone" > "$st/limited-$dead-0.info"
out=$("$L" ls); rc=$?
[[ $rc -eq 0 && $out != *gone* && ! -e $st/limited-$dead-0.info ]] && ok "ls drops dead jobs" || bad "ls drops dead jobs" "rc=$rc out=$out"

# ls lists a running job with its time left
"$L" -t 1h -i 0 -- sleep 30 2>/dev/null & lp=$!
for _ in $(seq 100); do out=$("$L" ls); [[ $out == *"sleep 30"* ]] && break; sleep 0.2; done # a loaded machine delays the start
kill $lp; wait $lp 2>/dev/null
[[ $out == *"sleep 30"* && $out == *"59m"* ]] && ok "ls" || bad "ls" "out=$out"

# stdin reaches the job (a backgrounded job would get /dev/null)
out=$("$L" -- cat <<< "piped")
[[ $out == piped ]] && ok "stdin passthrough" || bad "stdin passthrough" "out=$out"

# arguments reach the job verbatim (systemd-run expands $VAR, ${VAR} and $$ by default)
out=$(HOME=x "$L" -- echo '$HOME' '${HOME}' '$$')
[[ $out == '$HOME ${HOME} $$' ]] && ok "arguments verbatim" || bad "arguments verbatim" "out=$out"

# bad arguments are refused before anything runs
for a in "-t soon" "-m x" "-m $((gb + 1))" "-i forever" "-c lots"; do
  "$L" $a -- true 2>/dev/null; rc=$?
  [[ $rc -eq 2 ]] && ok "bad $a refused" || bad "bad $a refused" "rc=$rc"
done

# the done line reports the measured memory peak of a job that outlives several samples (5 s: a loaded machine delays its start)
err=$("$L" -m 2 -- python3 -c "import time; b = bytearray(300 * 2**20); time.sleep(5)" 2>&1 >/dev/null)
[[ $err =~ memory\ peak\ 0\.([3-9])\ of\ 2\ GB ]] && ok "memory peak" || bad "memory peak" "err=$err"
# the peak leaves out page cache, which the kernel drops under the cap (2026-12-15: a walk-forward showed 8.0 of 8 GB with
# 2.5 GB cache, and -m auto sized the next run from it): a job writing 600 MB to a disk file peaks near 0
d=$(mktemp -d -p /var/tmp)
err=$("$L" -m 2 -- sh -c "dd if=/dev/zero of=$d/f bs=1M count=600 status=none; sleep 4" 2>&1 >/dev/null)
rm -rf "$d"
[[ $err =~ memory\ peak\ 0\.[0-1]\ of\ 2\ GB ]] && ok "memory peak without page cache" || bad "memory peak without page cache" "err=$err"
# a job the kernel kills at its -m cap says so, exit 137 (2026-12-15: a walk-forward OOM-killed at 12 of 12 GB ended with
# only "exit 143" and a broken-pipe trace, and was taken for a code failure)
err=$("$L" -m 1 -- python3 -c "b = bytearray(3 * 2**30)" 2>&1 >/dev/null); rc=$?
[[ $rc -eq 137 && $err != *"limited: line"* && $err == *"memory peak 1.0 of 1 GB"*"limited: killed: out of memory at the 1 GB cap"*"limited stats"* ]] && ok "oom kill reported" || bad "oom kill reported" "rc=$rc err=$err"
# every finished job appends one row to LIMITED_LOG (end time, cwd, exit, seconds, peak GB, cap GB, full command): footprints
# survive drivers that keep only stdout (2026-12-14: 18 of 20 recent result files had lost the done line)
log=$(mktemp); rm -f "$log"
(cd /tmp && LIMITED_LOG=$log "$L" -m 2 -- sh -c 'exit 3' x 'a b' 2>/dev/null)
IFS=$'\t' read -r end dir rc s pk cap cmd < "$log"
[[ $(wc -l < "$log") -eq 1 && $end == 20*T* && $dir == /tmp && $rc == 3 && $s =~ ^[0-9]+$ && $pk == 0.0 && $cap == 2 && $cmd == "sh -c exit 3 x a b" ]] && ok "footprint log" || bad "footprint log" "$(cat "$log")"
rm -f "$log"

# stats groups the log by the job's script (first .py/.sh argument, else the program): runs, median and max seconds, max peak
printf '%s\t/d\t0\t%s\t%s\t30\t/v/python -W ignore /r/a.py x\n' t 10 1.0 t 30 4.0 t 20 2.0 > "$log"
printf 't\t/d\t1\t5\t0.5\t30\tsh /r/b.sh\n' >> "$log"
out=$(LIMITED_LOG=$log "$L" stats); rc=$?
[[ $rc -eq 0 && $out == *$'\n'"a.py"*" 3 "*" 20 "*" 30 "*" 4.0"* && $out == *$'\n'"b.sh"*" 1 "*" 5 "*" 5 "*" 0.5"* ]] && ok "stats" || bad "stats" "rc=$rc out=$out"
rm -f "$log"
# -m auto reserves 1.1 x the script's largest measured peak + 1 GB, rounded up, from the footprint log: the reservation
# follows the measured footprint instead of a hand guess; a script never measured is refused
# of the last 5 runs that exited 0 (an older 9 GB run and a 12 GB killed one do not count)
printf 't\t/d\t0\t9\t%s\t30\t/v/python /r/a.py x\n' 9.0 1.0 4.0 1.0 1.0 1.0 > "$log"
printf 't\t/d\t137\t9\t12.0\t12\t/v/python /r/a.py x\n' >> "$log"
printf 't\t/d\t143\t9\t2.0\t2\t/v/python /r/k.py x\n' >> "$log"
err=$(LIMITED_LOG=$log "$L" -m auto -- sh -c true /r/a.py 2>&1 >/dev/null); rc=$?
[[ $rc -eq 0 && $err == *"of 6 GB"* ]] && ok "-m auto from footprint" || bad "-m auto from footprint" "rc=$rc err=$err"
err=$(LIMITED_LOG=$log "$L" -m auto -- sh -c true /r/new.py 2>&1); rc=$?
[[ $rc -eq 2 && $err == *"no successful measured run of new.py"* ]] && ok "-m auto refuses unmeasured" || bad "-m auto refuses unmeasured" "rc=$rc err=$err"
err=$(LIMITED_LOG=$log "$L" -m auto -- sh -c true /r/k.py 2>&1); rc=$?
[[ $rc -eq 2 && $err == *"no successful measured run of k.py"* ]] && ok "-m auto refuses killed-only" || bad "-m auto refuses killed-only" "rc=$rc err=$err"
rm -f "$log"
# admission: a -m job waits while the running jobs' reservations leave no room for it, and starts when one ends; ls shows
# the reservation and the waiting job, its <unit>.fit the GB that fit now (idle-guard reads it); a job without -m reserves nothing (2026-12-14)
export LIMITED_STATE=$(mktemp -d)
"$L" -m $((gb - 1)) -i 0 -- sleep 4 2>/dev/null & a=$!
for _ in $(seq 50); do compgen -G "$LIMITED_STATE/*.deadline" >/dev/null && break; sleep 0.2; done
"$L" -- true 2>/dev/null; free_rc=$?
t0=$EPOCHSECONDS; "$L" -m 2 -- true 2>"$LIMITED_STATE/b.err" & b=$!
sleep 1.5; out=$("$L" ls); fit=$(cat "$LIMITED_STATE"/*.fit)
wait $b; rc=$?; dt=$(( EPOCHSECONDS - t0 )); wait $a
[[ $free_rc -eq 0 && $rc -eq 0 && $dt -ge 2 && $(<"$LIMITED_STATE/b.err") == "limited: waiting: running jobs reserve $((gb - 1)) of $gb GB, this one asks 2 GB, 1 GB fit now (true)"* \
   && $out == *waiting*" 2    true"* && $out == *" $((gb - 1))   "*"sleep 4"* && $fit == 1 && -z $(compgen -G "$LIMITED_STATE/*.fit") ]] && ok "admission" || bad "admission" "free=$free_rc rc=$rc dt=$dt fit=$fit err=$(<"$LIMITED_STATE/b.err") ls=$out"
# a reservation whose limited is gone does not block
echo "999999 $gb gone" > "$LIMITED_STATE/limited-999999-0.cap"
err=$("$L" -m 2 -- true 2>&1); rc=$?
[[ $rc -eq 0 && $err != *waiting* && ! -e $LIMITED_STATE/limited-999999-0.cap ]] && ok "dead reservation dropped" || bad "dead reservation dropped" "rc=$rc err=$err"
# a job running past LIMITED_SETTLE_S is charged 1.5 x its measured peak + 1 GB (rounded up, at most its -m), not its -m:
# 2026-12-15 two LightGBM jobs reserved 34 GB while using 12.6 and queued a walk-forward 13 min with 31 GB free
echo "$$ $gb live" > "$LIMITED_STATE/limited-$$-1.cap"; touch -d '-20 min' "$LIMITED_STATE/limited-$$-1.cap"
echo $((1 << 30)) > "$LIMITED_STATE/limited-$$-1.peak"
err=$(timeout 5 "$L" -m 2 -- true 2>&1); rc=$?
[[ $rc -eq 0 && $err != *waiting* ]] && ok "settled job charged by its peak" || bad "settled job charged by its peak" "rc=$rc err=$err"
rm -f "$LIMITED_STATE/limited-$$-1.peak"
err=$(timeout 3 "$L" -m 2 -- true 2>&1); rc=$?
[[ $rc -eq 124 && $err == *"reserve $gb of"* ]] && ok "unmeasured job charged its -m" || bad "unmeasured job charged its -m" "rc=$rc err=$err"
# an older waiting job's GB count as held, so smaller later jobs cannot starve it (2026-12-16: a 6 GB #800 gate check
# waited 48 min while 4 GB sweep fits took every freed slot); a waiter whose limited is gone does not block
rm -f "$LIMITED_STATE/limited-$$-1.cap"; echo "$$ $((gb - 1)) older" > "$LIMITED_STATE/limited-$$-2.wait"
err=$(timeout 3 "$L" -m 2 -- true 2>&1); rc=$?
[[ $rc -eq 124 && $err == *"reserve $((gb - 1)) of"* ]] && ok "older waiter holds its GB" || bad "older waiter holds its GB" "rc=$rc err=$err"
# a job without -m reserves nothing, so it runs even when reservations exceed the cap (2026-12-16: 62 of 39 GB held)
echo "$$ $((gb + 5)) over" > "$LIMITED_STATE/limited-$$-3.cap"
err=$(timeout 5 "$L" -- true 2>&1); rc=$?
[[ $rc -eq 0 && $err != *waiting* ]] && ok "job without -m never queues" || bad "job without -m never queues" "rc=$rc err=$err"
rm -f "$LIMITED_STATE/limited-$$-3.cap"
echo "999999 $((gb - 1)) gone" > "$LIMITED_STATE/limited-999999-2.wait"; rm -f "$LIMITED_STATE/limited-$$-2.wait"
err=$(timeout 5 "$L" -m 2 -- true 2>&1); rc=$?
[[ $rc -eq 0 && ! -e $LIMITED_STATE/limited-999999-2.wait ]] && ok "dead waiter dropped" || bad "dead waiter dropped" "rc=$rc err=$err"
rm -rf "$LIMITED_STATE"
rm -f "$LIMITED_LOG"; exit $fail
