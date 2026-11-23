#!/bin/sh
# PreToolUse(Agent): refuse a subagent launch that
# - leaves the model at its default: the orchestrator must pick the cheapest model that does the job with quality (haiku:
#   search/read/mechanical edits; sonnet: normal coding/review; opus/fable: only hard reasoning). Forks always inherit the
#   parent model, so they are exempt from this check;
# - has no wall-time budget: the prompt must hold `Budget: <N> min`, 1 <= N <= $max. monitors/subagents.sh reports the
#   agent when it passes N and demands a stop at N + 5 (owner 2026-11-23: a reviewer ran 41 min against a 15-min rule).
max=20
in=$(cat)
type=$(printf '%s' "$in" | jq -r '.tool_input.subagent_type // ""')
model=$(printf '%s' "$in" | jq -r '.tool_input.model // ""')
budget=$(printf '%s' "$in" | jq -r '.tool_input.prompt // "" | capture("Budget: (?<n>[0-9]+) min").n // ""')
if [ "$type" != fork ] && [ -z "$model" ]; then
  echo "Agent call refused: set an explicit 'model' (cheapest that does the job with quality: haiku for search/read/mechanical work, sonnet for coding/review, opus/fable only for hard reasoning)." >&2
  exit 2
fi
if [ -z "$budget" ] || [ "$budget" -lt 1 ] || [ "$budget" -gt $max ]; then
  echo "Agent call refused: the prompt must state 'Budget: <N> min' with N from 1 to $max (wall time; the watchdog reports it at N and demands a stop at N + 5). Split larger work into smaller agents." >&2
  exit 2
fi
