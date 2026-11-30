#!/usr/bin/env bash
# Stop the UI server (port 8000) and clear every file the Setup steps, runs and evals generated, for a fresh start.
# Inputs are never touched: PolRef*.json, FieldDesc.MD, the CSV, .env files, code.
#
#   bash reset_generated.sh        list what exists, ask, then delete
#   bash reset_generated.sh -y     delete without asking
set -euo pipefail

cd "$(dirname "$0")"   # MultiAgent/, wherever the script is called from

FILES=(
  "LLMEffects/tool_support.json"                 # step 0
  "XternalLoad/mapping.json"                     # step 3
  "XternalLoad/mapping.raw.txt"
  "XternalLoad/mapping_context.json"
  "DBHandler/sample_rows.json"
  "DAGRegistry/registry_dump.json"               # step 4a
  "DAGRegistry/count_dump.json"                  # step 4b
  "DAGRegistry/rule_programs.json"               # step 5 (approvals, contexts, Recheck history)
  "DAGRegistry/rule_programs.raw.txt"
  "DAGRegistry/rule_programs.recheck.raw.txt"
  "DAGRegistry/rule_programs.before-merge.json"
  "DAGRegistry/rule_programs.before-reset.json"
  "LLMEffects/LLMfeedback.json"                  # LLM feedback
)
FOLDERS=(                                        # emptied, the folder itself stays
  "Evals/results"                                # step 6
  "DataGenerator/output"                         # run_*.json, llm_review_*.json
  "LLMEffects/logs"                              # Agent2 session logs
)

PORT=8000  # the ReviewUI server (uvicorn) - stopped first so no step writes while files are cleared
pids=$(netstat -ano 2>/dev/null | awk -v p=":$PORT" '$2 ~ p"$" && $4 == "LISTENING" {print $5}' | sort -u | tr '\n' ' ')

found=()
[[ -n "${pids// }" ]] && found+=("server on port $PORT: kill PID(s) $pids")
for f in "${FILES[@]}"; do [[ -e "$f" ]] && found+=("$f"); done
for d in "${FOLDERS[@]}"; do
  [[ -d "$d" ]] && [[ -n "$(ls -A "$d")" ]] && found+=("$d/* ($(ls -A "$d" | wc -l | tr -d ' ') item(s))")
done

if [[ ${#found[@]} -eq 0 ]]; then
  echo "Nothing to clear."
  exit 0
fi

echo "Will stop / delete:"
printf '  %s\n' "${found[@]}"
if [[ "${1:-}" != "-y" ]]; then
  read -r -p "Type yes to delete: " answer
  [[ "$answer" == "yes" ]] || { echo "Cancelled, nothing deleted."; exit 1; }
fi

for pid in $pids; do  # /T: also uvicorn's child processes
  taskkill //PID "$pid" //T //F >/dev/null 2>&1 && echo "Stopped PID $pid (port $PORT)" || echo "Could not stop PID $pid"
done
for f in "${FILES[@]}"; do rm -f -- "$f"; done
for d in "${FOLDERS[@]}"; do [[ -d "$d" ]] && find "$d" -mindepth 1 -delete; done
echo "Cleared. Start again with Setup step 0 in the UI:"
echo "  uv run uvicorn ReviewUI.backend.main:app --port 8000"
