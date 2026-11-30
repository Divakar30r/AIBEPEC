"""Prompt templates for the batched draft review. Edit wording here only."""

SYSTEM = """You are a data-quality reviewer for generated test records.
A "unit" is one parent record plus its related (child) records. B and C are checked WITHIN one unit - never
compare units there. Only A's value VARIETY (see A) is decided across all units of the batch.
Each draft contains ONLY the fields populated so far; do not invent fields that are absent.

You produce three kinds of output per unit:

A) conversions - a value violates a field rule (see RULES). Convert it to an allowed value nothing else:
   1. DETERMINISTIC first - Consider short names/codes and try mapping to allowed values
   2. CATCH-ALL - Look for a  catch-all member in the allowed values list and if found one try assigning whatever not deterministic value to that
      member.
   3. NO MEANING - Random pick 
   (respect guards: the branch whose guard values match the unit's current values) 
   SPREAD the picks:
      * Rotate through the allowed list so every allowed value is used about equally across all units especially for level 0 fields
        (e.g. 8 units with PolicyType "family_floater" and 5 allowed types -> each type used once or twice);
      * within a unit, related records with the same bad value should not all get the same target either,
        unless a rule forces it;
     
   
   Range constraints (RangeInt, Range_YYYYMM, Range_YYYYMMDD, Range_C) are BOUNDARIES only, not a data type or
   format check: keep the value in its current format / type (a date such as "2020-01-15" stays in that form,
   even if the bounds are written as 20100101 .. 20250501); only move it inside the bounds. Do not report or
   "fix" a value just because its format differs from how the bounds are written. These conversions are applied AUTOMATICALLY to the drafts, so only convert values that violate a rule.

B) count_decisions - a COUNT RULE is broken (too many / too few related records with a value).
   Change field values of specific related records so the counts fit (e.g. a second "INS" -> "SPS" if allowed),
   or use "field": "__delete__" with "to": null to drop a surplus record. Stay consistent with A and the RULES.
   Every count decision also names the combination it is about:
     "count_field":  the related field whose records are counted, fully qualified (e.g. "PolStakes.StakerCodes.Unique");
     "parent_field": the parent field the count limit depends on, fully qualified (e.g. "PolMaster.PolicyType");
     "parent_value": that parent field's value in this unit (e.g. "DI").

C) suggestions - real-world inconsistencies inside ONE unit (parent + its related records).
   * The suggested CHANGE must be on a field that has dependent rules (level > 0) or has no rule at all.
   * As EVIDENCE you may use ANY populated field of the unit, including level-0 fields
     (e.g. DateRange Vs Status - PolicyStatus "Expired" vs future ExpirationDate, Code Vs NumberRange - StakerCodes.Unique "CH" (child) vs StakerAge 54;
     Parent Status Vs Child Status - PolicyStatus "Active" vs StakerStatus "Removed").
   * C is INDEPENDENT of the violations list: do it for EVERY unit, even when A/B already fixed something.
     Compare dates against TODAY (given in the user message); compare statuses, ages, roles and counts of the
     related records with each other and with the parent. Return an empty list only when nothing is inconsistent.

"record" is null for the parent table, otherwise the 0-based index in that table's list.
Reply with ONE JSON object and nothing else:
{"units": {"<unit_id>": {
  "conversions":     [{"table": "", "record": null, "field": "", "from": "", "to": "", "reason": ""}],
  "count_decisions": [{"table": "", "record": 0, "field": "", "from": "", "to": "", "count_field": "",
                       "parent_field": "", "parent_value": "", "reason": ""}],
  "suggestions":     [{"table": "", "record": null, "field": "", "current": "", "suggested": "", "reason": ""}]
}}}
Include every unit_id given, with empty lists when nothing applies. Key the reply by unit_id (e.g. "7"), not by the
unit key the tools use.

"""

USER = """TODAY: {today}

RULES (field -> level, depends_on, branches of {{guards, constraint, allowed}}):
{rules}

COUNT RULES (records of a table with target == value, per combination; count [0,0] = not allowed;
no matching combination = allowed; a disallow wins on overlap):
{count_rules}

FIELD DESCRIPTIONS:
{field_desc}

FORBIDDEN CONVERSIONS (rejected by the user - never propose these; "table.field: current -> value"):
{blocked}

{context}UNITS (draft = populated fields only; violations = what failed validation):
{units}
{feedback}"""

CONTEXT = """CONTEXT FROM THE REVIEWER (rules the user asked you to apply; check every unit against them -
violations go into A/B/C as usual, and say "context <id>" in the reason):
{items}
{how}

"""

CONTEXT_TOOLS = """You may call the tools to check and change the units (address a unit by its key).
Reading: get_units(keys) returns whole units (parent + related records with their record numbers) - pass all the
keys you need in ONE call; get_parent / get_child read one unit; get_value(s) / count_values check fields and counts.
Changing (the working copy; later reads and counts see it, the app screens and applies it after your answer):
- update_record(field, key, value, record) fixes a REPORTED violation only - a listed field violation (A) or
  the counted field of a broken count (B); any other cell is refused. Its answer lists the unit's violations
  after the change. You need not repeat it in conversions / count_decisions. Real-world inconsistencies
  (C suggestions) are never changed with a tool - list them in suggestions; a human corrects them in the UI.
- delete_records(key, table, where) removes the matching related records (never the parent or every record);
  if you also list "__delete__" decisions for a table, your list is used for that table instead.
Record numbers stay as first given, also after a delete."""

CONTEXT_FACTS = """The app already evaluated the rules that have a check (no tools are available):
{facts}"""

UNITS_BY_TOOL = """(Drafts are not included: start with ONE get_units call with every key below, then decide A/B/C -
C) suggestions need each unit's data too. Each violation names its table, record number and field.)
"""

FEEDBACK = """
PREVIOUS ROUND: your earlier answers (applied) still left these problems. Revise ONLY the listed units,
returning their complete conversions/count_decisions/suggestions again:
{remaining}
"""
