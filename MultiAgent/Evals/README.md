# Evals - LangSmith monitoring + custom evaluators

## Setup
Copy `MultiAgent/.env.example` to `MultiAgent/.env` and fill in `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT`.
Without a key, tracing is off and the app runs as before.

Judge LLM: copy `Evals/.env.example` to `Evals/.env` (same HF keys as LLMEffects: `HUGGINGFACEHUB_API_TOKEN`,
`HF_MODEL_ID`, `HF_PROVIDER`, `HF_BASE_URL`, `EVALS_MAX_TOKENS`, `HF_TEMPERATURE`). Read only by `Evals/llm.py`;
without a token the evals run their code checks only. The judge is used by Related_tables_Agent2_choices,
Rule_Config_Deviation / violation and (name meanings only) type_variations.
The Agent2 evals read LangSmith only (no session logs): each unit in `llm_review_<run_id>.json` has the
`trace_id` / `thread_id` of the last Agent2 call that reviewed it. That `agent2_review` trace holds what Agent2 was
given (inputs: units, violations, rules, count_rules, context) and one tool run per tool call (name, arguments,
result). Related_tables_Agent2_choices judges each deletion against those inputs and the records Agent2 read with
`get_units` / `get_child`, and returns a verdict (justified / questionable / wrong) with the reason.
Without LangSmith tracing the Agent2 evals are skipped with a message.

## What is traced
Every LLM call goes through `tracing.client(...)` (wrap_openai) in `XternalLoad/llm.py` and `LLMEffects/llm.py`.
Calls are grouped in LangSmith threads (metadata `thread_id`):

| Thread | Where | Saved in |
|---|---|---|
| `mapping_<timestamp>` | XternalLoad schema match | `XternalLoad/mapping_context.json` (+ what the LLM saw per column) |
| `agent2_<run_id>` | every Agent2 call of a run (one trace per call, a tool run per tool call; metadata `unit_keys`) | `llm_review_<run_id>.json` per unit (`thread_id`, `trace_id`) |
| `rules_<timestamp>` | the rules evaluation itself (judge calls) | `Evals/results/` |

## Evaluators
| Evaluator | Reads | Output |
|---|---|---|
| Schemamatch_context_Sufficiency | judge gets the mapper's inputs (`mapping_context.json`) + its decisions; `data_quality_issues` only double-checked | per column `Variations [{"decimal":20},...]`, sufficient, missing, score |
| type_variations | judge gets every column's source chunk + the target fields; the mapper's mapping only double-checked | `UnAligned [{"gender": "PolStakes.Gender"}]` |
| Rule_Config_Deviation | Setup context entries (status `context`); one judge verdict per entry, code checks sent as hints | `{"context <id>": "Good" / "Bad" / "Unrelated" / "Violation"}` |
| Rule_Config_violation | same verdicts | only the `{"context <id>": "Violation"}` entries (deletes the parent record) |
| Related_tables_Agent2_choices | review `__delete__` decisions + the unit's trace (inputs + records read by tools) | per unit key, why each record was the one deleted |
| Agent2Stats | `llm_review_<run_id>.json` | per unit key `{"A":2,"B":1,"C":0}` |
| Agent2Toolstats | the tool runs in the run's Agent2 traces | per unit key `{"get":2,"delete":1,"count":1}`, plus per call |

## Run
```
uv run python -m Evals.run_evals --all            # mapping + rules + latest run
uv run python -m Evals.run_evals --run 20261129_185042
uv run python -m Evals.run_evals --rules --no-llm  # code checks only, no judge call
```
Results go to `Evals/results/<thread_id>.json` and, with tracing on, to LangSmith as feedback on the judged trace.
Tests: `uv run python -m pytest Evals -q`.
