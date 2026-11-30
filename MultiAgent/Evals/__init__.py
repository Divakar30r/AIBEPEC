"""LangSmith monitoring + custom evaluators for the MultiAgent app.

    tracing.py          LangSmith setup (root .env); no key / tracing off = every hook is a no-op
    evaluators/         mapping.py (XternalLoad), rules.py (Rule programs context), agent2.py (Agent2 reviews)
    run_evals.py        CLI: uv run python -m Evals.run_evals --all
"""
