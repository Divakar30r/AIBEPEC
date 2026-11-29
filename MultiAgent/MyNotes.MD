# XternalLoad

First chunking is done with external .csv file, note that column based chunking done (not row wise) as fields identification is primary for mapping. Chunks are stored in Postgres and a separate .env file being maintained for the same

Secondly , a RAG is done against the fields of the tables and the chunks, whichever relevant  
Run
1. ingest.py (no LLM, only embeddings/chunkings)
2. match_schema.py (this is the LLM one)
uv run --project .. python match_schema.py
This retrieves the matching chunks from Postgres, makes one call to the Hugging Face model, and prints JSON. The JSON has the CSV-to-FieldDesc.MD mappings, the unmapped columns and the data-quality issues.

match_schema.py needs ingest.py to have run first, because it reads the stored chunks. If you get a UnicodeEncodeError on the ₹ symbol, put PYTHONIOENCODING=utf-8 in front of the command.

# DAGRegistry

Generating a dump/registry based on the rules defined in json of PolRef.json and PolRefCount.json
Read the DAGRegistry/load_rules.txt for understanding JSON structure and idea behing Range_YYYYMMDD, Range_C , ListStr and such keywords
Final output is registry_dump.json (based on PolRef) and count_dump.json(based on PolRefCount). These both have to be re-generated if any changes in PolRef,PolRefCount, FieldDesc.MD and version numbers are maintained for the rules.
Based on these files data are generated in multiple rounds with attempts of self correction

_Claude code itself suggested the custom message for compact :)_

/compact Keep this project state (MultiAgent, branch MultiAgent, last pushed commit ec3d9b2 "UI upgrade to React"):
Agents (Supervisor/ LangGraph, rule-based router, no LLM in supervisor; run file = state): generate (Agent1 DataGenerator) -> repair (swaps whole related-table sets between halted units, never touches completed) -> llm (Agent2 LLMEffects: A conversions auto-applied, B count decisions, C suggestions) -> await_human (Agent3 = human in UI) -> audit (end of round only, report only; replaced values judged without cells that got values later).
DAGRegistry (one-time): PolRef.json/PolRefCount.json/FieldDesc -> registry_dump.json (levels, depends_on, ListStr/Range rules; rules = boundaries only) + count_dump.json.
XternalLoad (one-time): CSV profiling -> embeddings in vector DB -> LLM schema match -> mapping.json. DBHandler: all DB access (user manages .env; DB works, ignore DB issues).
LLM feedback = LLMEffects/LLMfeedback.json only (git-ignored): Value-based + Count-based pairs, Weightage -1..1, priority = row order; ONLY list-type (ListStr) fields allowed. Options: value pairs Remove/Archive (Archive = hidden, still applied at its priority); count pairs Remove/Only Possibility (exactly Count, share predicted from value pairs into parent value)/Max Possibility (at most Count, share = predicted x own weight); "Prediction not enforcement"; one draw per unit+parent value; unit notes say "probably due to". Applied by Agent1 for NEW runs (DataGenerator/weights.py).
ReviewUI (React+MUI Material React Table, FastAPI) is the main UI: uv run uvicorn ReviewUI.backend.main:app --port 8000 (serves built frontend/dist); tests: uv run python -m pytest ReviewUI/backend/test_api.py. Shared logic DataGenerator/review_logic.py (allowed_for, editor_spec, field_options = dropdown only when all depends_on fields have values, edit_plan). UI: All units list, Key link opens near-full-page unit window (edit if needs_review, view if completed; closes on completed re-run), per-record Edit dialog (pending until Save, then "Apply changes & re-run"; re-run keeps reviewer-set cells), Before/After LLM switch, Refresh lists, Group by, filters, row drag.
LLMEffects: HF router via LLMEffects/.env (API key there), session_log false in config.json.
Parked: seed (re-runs are unseeded), "Selective RULES context" (prompt is ~95% fixed rules; send only relevant rules / per error level).
Rules for me: commit/push only when asked, skip .env and ignored files; keep DataGenerator generic; don't write test data into the real LLMfeedback.json.


_My compact notes_
  Agent1: DataGenerator, Repair agent swapping related tables set for suitable one,Agent 2: LLM model , Agent 3: LLM feedback , Audit agent reporting violation
  Operational keywords: Drafts[Units}, Units[Table & Related tables], Supervisor managing Langgraph with 5 agents , LLM on Agent2 ,  Value and count based weight pairs of LLM feedback  from Agent 3 to Agent 1
  DAGGenarator(one time)
   - Referring files - PolRef(Dependencies), PolRefcount(Count Dependencies), FieldDesc
   - Process: DAG and generate json dumps to be considered as rules , registry-dump.json stored as differnt levels, counts_dump.json - allowed counts for combination
  XternalLoad(One time)
   - Referring files - External csv,
   - Processing:One time run ,  VectorDB database and chunking column wise, determining column type, ranges and LLM comparing csv & tables columns with formatting per DB schema
   - O/p: mapping.json
      -  Option to run on Unit level invokes multiple times and bloats context, remember feature 'Selective Rules...'
  DBHandler
   - For all DB operations including fetching related tables,schema and column type details
  Supervisor
   - Establishing Langgraph between agents and managing flow, no LLM
  DataGenerator
   - Agent 1:Load values based on json dumps from csv and random data(using py libs)
   - From second run, consider weights fed by Human (Agent 3) aligning to rules in json dumps
   - Manages Streamlit UI
   - Remember 'OnlyPossibility' and 'MaxPossibility' features of LLM feedback sections
  LLMEffects
   -  AGent 2: (A)Exact conversions(auto implemented) (B) Count decisions and (C) other suggestions
   -  Message token is quite high as PolRef rules occupy much memory, need to plan for filtering seletive rules based on contetxt
   -  Option to run on Unit level invokes multiple times and bloats context, remember feature 'Selective Rules...'
  Review UI
   - Additional UI built on React with FastAPI integratin
   - APIs probably for each node invocation with additional one for pulling up selective rules based on filters


# Refactoring - Custom scritping

# Plan: LLM writes the steps, the app runs them (OprDS + compiled rule programs + one-time setup UI)

## Context
Today the LLM gets the whole unit plus about 95% fixed rules for every review, and it is inconsistent at dates and counts. The app already does exact counting and checking (weighted pairs, count rules, field rules). The new design:
- The LLM writes **step programs** (sequences of tool functions) only **once**, from the rules. A human moderates them, and the **app executes them**. The LLM never invokes the tools.
- With approved programs, most of A) conversions and B) count decisions are handled without an LLM.
- The per-unit LLM call keeps only what the programs can't handle, with the **selected referring fields** (the parked "Selective RULES context"), plus general judgement checks (e.g. RPU with no payment records; a cancelled policy whose PolStakes are still active).
- The one-time tasks (XternalLoad, DAGRegistry dumps, rule compiling) move to a **separate setup UI**.

Nothing is executed until this plan is approved; each phase can be approved on its own.

## Phase 1: `Tools/OprDS`, the unit data vocabulary
- `Tools/OprDS/data.py`:
  - **Unit binding:** the functions are bound to one unit by the app, through a small `UnitView(draft, parent)`. Programs pass only names like `"PolStakes.StakerCodes"`, never data.
  - `get_value(field, record?)`: one cell. The record defaults to the parent row.
  - `get_values(field, where?)`: values in a table. `where` is a `{field: value}` filter.
  - `count_values(field, value?, where?)`: the number of records, or `{value: count}` for all values.
  - `exists(table, where?)`: are there any records? This covers checks like "RPU but no payment records".
- `Tools/OprDS/registry.py` uses `Tools/toolkit.py`, the same as OprDate and OprCodes. Docstrings stay concise.
- `test_data.py` runs on a small in-memory draft. No DB.

## Phase 2: step-program format + executor (`Tools/steps.py`)
- **Program format (JSON, never `eval`):**
  - `{"fn": name, args...}`; an argument can itself be a step, so steps nest.
  - `{"get": "T.F"}` as shorthand for `get_value`.
  - Control: `{"if": cond, "then": step, "else": step}`. Compare: `{"op": "eq|ne|lt|le|gt|ge|in|and|or|not", ...}`.
  - Fix: `{"set": "T.F", "record"?, "to": step}`.
- **Rule program:** `{"id", "rule" (source text), "fields": [...], "check": step, "fix": step|null, "status": draft|approved|rejected}`.
- **Validator:** checks every function against the merged registries (OprDS + OprDate + OprCodes), every field against registry_dump.json, and the argument types. A program that fails validation is rejected with its reason and never runs.
- **Executor:**
  - Runs `check` on a unit and gives `{"ok": bool, "trace": [...]}`.
  - If `check` fails, `fix` produces proposed changes, shaped like Agent2's A) conversions (`table/record/field/from/to`).
  - Every proposed change goes through the existing rule screen before it is applied.
- Tests cover format errors, unknown functions or fields, nesting, and both branches of a fix (the EffectiveDate = SystemDate - 10 example).

## Phase 3: one-time setup UI (ReviewUI, new "Setup" tab)
| Step | Runs (existing code) | Output |
|---|---|---|
| 1. Profile + chunk CSV | `XternalLoad/profiler.py`, `chunker.py` | profile shown |
| 2. Embed to vector DB | `XternalLoad/embedder.py` / `ingest.py` | status |
| 3. Schema match (LLM) | `XternalLoad/match_schema.py` | `mapping.json`; review and edit before saving |
| 4. Rule dumps | `DAGRegistry/load_rules.py`, `load_count_rules.py` | `registry_dump.json`, `count_dump.json` |
| 5. Compile rules (LLM, once) | new `LLMEffects/compile_rules.py`. Context: FieldDesc + the dumps + the tool schemas. Asks for programs only | `rule_programs.json` (draft) |
| 6. Moderate | grid of programs: Approve / Edit JSON / Reject. "Test on run" dry-runs a program on the units of a chosen run and shows pass/fail and the proposed fixes | approved programs |

- **How it runs:**
  - The backend runs each step as a background job and shows its log.
  - Each step shows when its output was last produced.
  - Steps run in order.
- **What is kept:**
  - `rule_programs.json` lives next to the dumps, in DAGRegistry.
  - Each program is tied to the dump version it was compiled from. A rebuilt dump marks the affected programs as "needs review".

## Phase 4: use the approved programs in the flow
- **Agent1 / generation:** after each level, approved programs whose fields are complete run, and their fixes are applied with a note like "rule program <id>". This sits next to `Weights.remap` / `adjust_counts`, and weighted pairs still come first.
- **Before Agent2:**
  - Programs run on halted units. Violations they fix never reach the LLM.
  - Count violations covered by a program or a count pair are B) decisions taken by the app.
- **Agent2 prompt:** only the remaining violations, plus their referring fields and those fields' rules, plus a short judgement check list.
  - This implements "Selective RULES context".
  - A config flag (`programs_first`) lets the old full prompt be compared with the new one.
- **Audit:** it judges a program's changes like any author's, under the author name `program:<id>`.

## Leveraging existing logic
From **Weighted pairs** (`DataGenerator/weights.py`):
- `Weights.adjust_counts`: its inner helpers `holders(v)` (records with a value), `free_for`, `blocked` and `repick` move into OprDS as `count_values`, `get_values` and the count-fix steps. `adjust_counts` itself then calls the shared versions, so the app and the programs count the same way.
- `Weights._parent_matches`: the parent-value filter, which becomes the `where` filter in OprDS.
- `Weights.remap`: the pattern for a value fix (from → to, with a note). Program fixes use the same note style and keep the "probably due to" wording.
- `predicted_share`, `is_only`, `is_max`: these stay in weights. A program can't replace a weighted pair, so pairs run first and programs only fix what is still wrong.
- `load_weights` / `Weights.norm`: the value normalisation, which programs use for comparisons.

From the rest of the code:
- `LLMEffects/feedback.py`:
  - `norm` and `value_key` / `count_key`.
  - `value_pairs` / `count_pairs`: they let program fixes, as UI or program sources, feed LLM feedback.
  - `list_fields`, so that only list-type fields go into feedback.
- `LLMEffects/review.py`: `_validate` (the field and count checks on a draft), `_screen` (a fix is applied only if the new value passes its rule) and `_apply`. Program fixes go through `_screen` too.
- `DataGenerator/count_rules.py`: `check_draft_counts` and `_records` / `_match`, the count checks that decide what is still broken.
- `DataGenerator/review_logic.py`: `row_of`, `cell_value`, `allowed_for` (rule options for a row context) and `rules_dump`.
- `DAGRegistry/load_rules.py`: `_to_date` / `_shift` (date parsing and shifting in the rules) and `Registry.validate_row`.
- `Tools/toolkit.py`, `Tools/OprDate`, `Tools/OprCodes`: the schemas and the step vocabulary.
- `LLMEffects/context.py`: `compact_rules`, `compact_counts`, `unit_payload`. They're cut down to send only the selected fields in Phase 4.

## Order
Phase 1 → 2 (both standalone, with tests) → 3 (setup UI; compile + moderate) → 4 (wired in behind `programs_first`).

## Verification
- `uv run python -m pytest Tools DAGRegistry ReviewUI/backend` after each phase.
- **Phase 2:** hand-written programs for 3 real FieldDesc rules pass and fail on chosen units from an existing run, read-only on copies.
- **Phase 3:**
  - Compile on the real rules, then check the share that validates.
  - "Test on run" on a past run gives the same violations as the current checks.
- **Phase 4:**
  - The same run with `programs_first` off and on is compared on: violations sent to the LLM, prompt tokens, final audit violations, and human edits needed.
  - Feedback tests use a temp feedback path, never the real `LLMfeedback.json`.


