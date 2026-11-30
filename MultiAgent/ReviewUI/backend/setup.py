"""Setup tab API: the one-time steps (XternalLoad, DAGRegistry dumps, rule compiling) as background jobs,
mapping.json review, and moderation of the compiled rule programs. Each step runs the existing script
unchanged, as a subprocess in its own folder (they import their neighbours by plain name)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from Tools import programs

ROOT = Path(__file__).resolve().parents[2]
MAPPING = ROOT / "XternalLoad" / "mapping.json"

STEPS: list[dict[str, Any]] = [
    {"id": "tools", "label": "0. Check Agent2 tool calling (LLM)", "cwd": "LLMEffects", "args": ["llm.py", "--probe-tools"],
     "outputs": ["LLMEffects/tool_support.json"],
     "help": "One real tool call with Agent2's model (LLMEffects/.env). Count-based rules are shown only when it works."},
    {"id": "profile", "label": "1. Profile + chunk CSV", "cwd": "XternalLoad", "args": ["chunker.py"],
     "outputs": [], "help": "Profiles the CSV columns and shows the chunks (no API / DB calls)."},
    {"id": "embed", "label": "2. Embed into the vector DB", "cwd": "XternalLoad", "args": ["ingest.py"],
     "outputs": [], "help": "Chunks, embeds and stores the CSV in the vector DB (embedding API + DB)."},
    {"id": "match", "label": "3. Schema match (LLM)", "cwd": "XternalLoad", "args": ["match_schema.py"],
     "outputs": ["XternalLoad/mapping.json"], "help": "Maps CSV columns to the target fields; review mapping.json below."},
    {"id": "rules", "label": "4a. Rule dump", "cwd": "DAGRegistry", "args": ["load_rules.py"],
     "outputs": ["DAGRegistry/registry_dump.json"], "help": "PolRef.json + FieldDesc -> levels, depends_on, field rules."},
    {"id": "counts", "label": "4b. Count dump", "cwd": "DAGRegistry", "args": ["load_count_rules.py"],
     "outputs": ["DAGRegistry/count_dump.json"], "help": "PolRefCount.json -> count rules."},
    {"id": "compile", "label": "5. Compile rule programs (LLM, once)", "cwd": "LLMEffects", "args": ["compile_rules.py"],
     "outputs": ["DAGRegistry/rule_programs.json"],
     "help": "The LLM writes JSON step programs for cross-field rules; they arrive as drafts to moderate below."},
    {"id": "evals", "label": "6. Run evals (schema match + rule contexts)", "cwd": ".",
     "args": ["-m", "Evals.run_evals", "--mapping", "--rules"], "outputs": ["Evals/results"],
     "help": "Before a batch: Schemamatch_context_Sufficiency, type_variations, Rule_Config_Deviation / violation. "
             "Judge = Evals/.env; results in Evals/results and, with a LangSmith key, as feedback on the traces."},
]
_JOBS: dict[str, dict[str, Any]] = {}
_JLOCK = threading.Lock()
router = APIRouter(prefix="/api")


def _out_info(rel: str) -> dict[str, Any]:
    p = ROOT / rel
    return {"path": rel, "exists": p.exists(),
            "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds") if p.exists() else None}


def _running() -> str | None:
    return next((k for k, j in _JOBS.items() if j["state"] == "running"), None)


def _work(step: dict[str, Any], job: dict[str, Any]) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.Popen([sys.executable, *step["args"]], cwd=ROOT / step["cwd"], env=env, text=True,
                                encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in proc.stdout:  # type: ignore[union-attr]
            job["log"].append(line.rstrip("\n"))
            del job["log"][:-400]  # keep the tail
        job["state"] = "ok" if proc.wait() == 0 else "failed"
        job["exit"] = proc.returncode
    except OSError as e:
        job["log"].append(f"could not start: {e}")
        job["state"] = "failed"
    job["ended"] = datetime.now().isoformat(timespec="seconds")


@router.get("/setup")
def setup() -> dict[str, Any]:
    return {"running": _running(), "steps": [
        {**{k: s[k] for k in ("id", "label", "help")}, "outputs": [_out_info(o) for o in s["outputs"]],
         "job": _JOBS.get(s["id"])} for s in STEPS]}


@router.post("/setup/{step_id}/run")
def run_step(step_id: str) -> dict[str, Any]:
    step = next((s for s in STEPS if s["id"] == step_id), None)
    if step is None:
        raise HTTPException(404, f"unknown step {step_id}")
    return _start(step_id, step)


def _start(key: str, step: dict[str, Any]) -> dict[str, Any]:
    """Run one job in the background; one job at a time (steps and Rechecks share the slot)."""
    with _JLOCK:
        if _running():
            raise HTTPException(409, f"{_running()} is still running")
        job = {"state": "running", "log": [], "started": datetime.now().isoformat(timespec="seconds"),
               "ended": None, "exit": None}
        _JOBS[key] = job
    threading.Thread(target=_work, args=(step, job), daemon=True).start()
    return {"started": key}


@router.get("/setup/jobs/{key}")
def job_of(key: str) -> dict[str, Any]:
    return {"job": _JOBS.get(key)}


# --------------------------------------------------------------------------- mapping.json review
@router.get("/setup/mapping")
def get_mapping() -> dict[str, Any]:
    return {"exists": MAPPING.exists(), "text": MAPPING.read_text(encoding="utf-8") if MAPPING.exists() else ""}


class Text(BaseModel):
    text: str


@router.put("/setup/mapping")
def put_mapping(body: Text) -> dict[str, Any]:
    try:
        data = json.loads(body.text)
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"not valid JSON: {e}") from e
    MAPPING.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"saved": True}


# --------------------------------------------------------------------------- rule programs
def tool_support() -> dict[str, Any]:
    """Saved Setup step 0 result for the CURRENT Agent2 model / provider (LLMEffects/.env)."""
    from dotenv import dotenv_values
    env = {**dotenv_values(ROOT / "LLMEffects" / ".env")}
    model = env.get("HF_MODEL_ID") or "deepseek-ai/DeepSeek-V4.1-Flash"
    provider = env.get("HF_PROVIDER") or ""
    try:
        saved = json.loads((ROOT / "LLMEffects" / "tool_support.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"supported": None, "model": model, "provider": provider, "detail": "not checked yet - run step 0"}
    if (saved.get("model"), saved.get("provider")) != (model, provider):
        return {**saved, "supported": None, "model": model, "provider": provider,
                "detail": f"checked for {saved.get('model')}:{saved.get('provider')} - re-run step 0"}
    return saved


@router.get("/programs")
def get_programs() -> dict[str, Any]:
    return {**programs.view(), "tool_support": tool_support()}


@router.put("/programs")
def put_programs(body: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        return programs.save(body, gate=True)  # approving needs an accepted Recheck + a concrete fix
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class ProgramTest(BaseModel):
    program: dict[str, Any]
    run_id: str


class Recheck(BaseModel):
    feedback: str = ""
    run_id: str | None = None


def make_test_endpoint(run_path):  # main.py passes its run-file resolver (same runs folder / overrides)
    @router.post("/programs/test")
    def test_program(body: ProgramTest) -> dict[str, Any]:
        return programs.test_on_run(body.program, run_path(body.run_id))

    @router.post("/programs/{pid}/recheck")
    def recheck(pid: str, body: Recheck) -> dict[str, Any]:
        """Send the program + feedback (+ earlier rounds, + samples from a run) to the LLM as a background job.
        The LLM's revision is stored as a proposal; nothing changes until Accept."""
        prog = _program(pid)
        samples = programs.samples(prog, run_path(body.run_id)) if body.run_id else []
        inp = Path(tempfile.gettempdir()) / f"reviewui_recheck_{os.getpid()}_{pid}.json"
        inp.write_text(json.dumps({"feedback": body.feedback, "samples": samples}, default=str), encoding="utf-8")
        key = f"recheck:{pid}"
        return {**_start(key, {"cwd": "LLMEffects", "args": ["compile_rules.py", "--recheck", pid, "--input", str(inp)]}),
                "samples": len(samples)}
    return test_program


def _program(pid: str) -> dict[str, Any]:
    try:
        return programs.get(pid)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/programs/{pid}/accept")
def accept(pid: str) -> dict[str, Any]:
    _program(pid)
    try:
        programs.accept(pid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return programs.view()


@router.post("/programs/{pid}/discard")
def discard(pid: str) -> dict[str, Any]:
    _program(pid)
    try:
        programs.discard(pid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return programs.view()


# --------------------------------------------------------------------------- field order (Nested dependencies)
@router.get("/field-order")
def field_order() -> dict[str, Any]:
    """Levels / ranks / children / derived per field: registry dump + the APPROVED rule programs (read-only)."""
    from Tools import fieldorder
    return {"order": fieldorder.ordered(programs.order())}
