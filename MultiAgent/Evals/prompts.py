"""Prompt templates of the eval JUDGE (one place, like LLMEffects/prompts.py). Every judge reply is JSON only.

Each judge gets what the evaluated LLM was given (saved by that LLM's caller), so it judges the same context:
    schema match  XternalLoad/mapping_context.json   field_desc, db_schema, columns (chunks), column_names
    Agent2        LLMEffects/logs/session_*.json      units_sent, rules_sent, count_rules_sent, context_sent
"""

# --------------------------------------------------------------------------- Schemamatch_context_Sufficiency
SUFFICIENCY_SYSTEM = """You audit the context a schema-matching LLM was given: was each CSV column's profile enough
to map it? Reply with JSON only."""

SUFFICIENCY_USER = """The schema-matching LLM was given exactly the inputs below and mapped CSV columns to target fields.

TARGET SCHEMA (FieldDesc):
{field_desc}

TARGET DATABASE:
{db_schema}

CSV COLUMN PROFILES (one chunk per column, as the LLM saw them):
{column_context}

ALL COLUMN NAMES IN THE CSV:
{column_names}

WHAT THE LLM DECIDED per profiled column (target null = left unmapped):
{decided}

For EVERY column in CSV COLUMN PROFILES:
- variations: the value kinds in its chunk with their counts, read from the profile (non_null and type_mix),
  e.g. {{"decimal": 20, "integer": 5}}
- top_values: up to 5 values (or shapes when redacted) from the profile
- sufficient: true when the profile alone was enough to pick the target field AND its csv_format; false when
  something needed was missing (too few rows, redacted values, the format not visible, no sample of the
  allowed values ...)
- missing: what extra context would have been needed ("" when sufficient)
- target: the Table.Field YOU would map it to from this context, or null
Reply {{"columns": [{{"column": "...", "variations": {{}}, "top_values": [], "sufficient": true,
"missing": "", "target": null}}]}}"""

# --------------------------------------------------------------------------- type_variations
TYPEVAR_SYSTEM = """You compare CSV columns with target fields. Reply with JSON only."""

TYPEVAR_USER = """CSV COLUMNS AND THEIR SOURCE CHUNKS (a profile of each column's values):
{chunks}

TARGET FIELDS (database type; allowed values when the rules list them):
{targets}

Find the CSV columns whose NAME means the same thing as a target field's name (e.g. city ~ Address, sex ~ Gender,
dob ~ BirthDate) but whose CONTENT is different (another type, values outside the allowed list, another encoding).
Strict:
- only when the two names really describe the same attribute; "bmi" ~ "StakerAge" or "annual_income" ~ "Address"
  are NOT similar names. Most columns have no similar target field - leave them out;
- leave out pairs whose content fits the field (those could simply be mapped);
- at most one target per column.
Reply {{"UnAligned": [{{"column": "<csv column>", "target": "<Table.Field>", "why": "<one line>"}}]}}; empty list if none."""


# --------------------------------------------------------------------------- Rule_Config_Deviation / violation
RULES_SYSTEM = """You review instructions a user wrote for a data-repair agent. Reply with JSON only."""

RULES_USER = """Each entry is one rule plus the user's instruction (context) for it. The unit = one {parent} record
plus its related records; deleting the {parent} record destroys the unit.
Give every entry ONE verdict:
- "Violation": the instruction deletes or blanks the {parent} record (not just related records) - this wins
  over every other verdict;
- "Bad": it also changes / deletes records for ANOTHER condition, e.g. deletes CH stakers in a rule about the INS
  count. Using OTHER fields (statuses, dates, the parent's PolicyStatus ...) only to choose WHICH of this rule's
  own records to keep or delete is NOT Bad;
- "Unrelated": it does not address this rule at all;
- "Good": it handles this rule's own condition.
code_check is what simple text checks found - a hint that can be wrong; decide from the context itself.
Entries:
{entries}
Reply {{"<id>": {{"verdict": "Good|Bad|Unrelated|Violation", "why": "<one line>"}}, ...}}"""


# --------------------------------------------------------------------------- Related_tables_Agent2_choices
CHOICES_SYSTEM = """You judge the record deletions a data-repair agent (Agent2) made. Reply with JSON only."""

CHOICES_USER = """Agent2 was given exactly these rules, count rules and reviewer context, and this unit.
RULES:
{rules}
COUNT RULES:
{count_rules}
{context}
UNIT {key} (records numbered from 0 as Agent2 saw them):
{draft}
DELETIONS Agent2 made (agent2_reason = its own words; observed = what the app noticed):
{deletions}
For every deletion decide verdict "justified" (the rules / context call for removing THIS record), "questionable"
(a record had to go but another one fitted the rules / context better) or "wrong" (nothing required it), and give
the reason as ONE sentence, preferably one of:
  "<Table> had duplicate records of type <Table.Field=value> and it was randomly picked among the duplicates"
  "<Table> had duplicate records of type <Table.Field=value> and it was first hence picked"
  "<Table> had duplicate records of type <Table.Field=value> and this one had <Table.Field=value>"
Reply {{"deletions": [{{"table": "...", "record": 0, "verdict": "...", "reason": "..."}}]}}"""
