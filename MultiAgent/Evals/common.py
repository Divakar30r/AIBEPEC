"""Shared paths and readers for the evaluators (plain file reads - no agent module is imported here)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
MAPPING = ROOT / "XternalLoad" / "mapping.json"
MAPPING_CONTEXT = ROOT / "XternalLoad" / "mapping_context.json"
REGISTRY_DUMP = ROOT / "DAGRegistry" / "registry_dump.json"
COUNT_DUMP = ROOT / "DAGRegistry" / "count_dump.json"
RULE_PROGRAMS = ROOT / "DAGRegistry" / "rule_programs.json"
FIELD_DESC = ROOT / "FieldDesc.MD"
DB_SAMPLE = ROOT / "DBHandler" / "sample_rows.json"
AGENT2_LOGS = ROOT / "LLMEffects" / "logs"
RUNS = ROOT / "DataGenerator" / "output"  # run_<id>.json + llm_review_<id>.json (LLMEffects config runs_dir)
RESULTS = Path(__file__).resolve().parent / "results"

Judge = Callable[[str, str], str]  # (system, user) -> reply text; None = code-only evaluation


def read_json(path: Path, default: Any = None) -> Any:
    try:
        text = Path(path).read_text(encoding="utf-8")
        return json.loads(text) if text.strip() else default
    except (OSError, json.JSONDecodeError):
        return default


def parse_json_reply(text: str) -> Any:
    """Tolerant: the outermost JSON object of an LLM reply (fences / prose around it are ignored)."""
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else {}


def target_fields() -> list[str]:
    """Every known Table.Field: registry_dump rules + fields, and the FieldDesc.MD fields."""
    d = read_json(REGISTRY_DUMP, {}) or {}
    out = set(d.get("rules", {})) | set(d.get("fields", []))
    try:
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from Tools.steps import parse_field_desc
        out |= {f"{t}.{f}" for t, fs in parse_field_desc(FIELD_DESC.read_text(encoding="utf-8")).items() for f in fs}
    except (ImportError, OSError):
        pass
    return sorted(out)


def allowed_values(field: str) -> set[str]:
    """Union of the ListStr values a field may take (registry_dump rules); empty = no list."""
    rule = ((read_json(REGISTRY_DUMP, {}) or {}).get("rules") or {}).get(field) or {}
    return {str(v) for b in rule.get("branches", []) if b.get("constraint") == "ListStr" for v in b.get("allowed") or []}


def db_type(field: str) -> str | None:
    table, _, col = field.partition(".")
    cols = (((read_json(DB_SAMPLE, {}) or {}).get("tables") or {}).get(table) or {}).get("columns") or {}
    return (cols.get(col) or {}).get("data_type")


def parent_table() -> str:
    """The parent (unit) table: the one count rules never count records of."""
    cd = read_json(COUNT_DUMP, {}) or {}
    children = {r.get("counts_records_of") for r in cd.get("rules", [])}
    tables = {f.split(".")[0] for f in (read_json(REGISTRY_DUMP, {}) or {}).get("rules", {})}
    rest = sorted(tables - children)
    return rest[0] if rest else "PolMaster"


def save_result(result: dict[str, Any]) -> Path:
    """Evals/results/<thread_id>.json, one key per evaluator (re-running an evaluator replaces its key)."""
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{result['thread_id']}.json"
    data = read_json(path, {}) or {}
    data[result["evaluation"]] = result
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path
