"""Prompt templates for the Slack thread summary (case post -> unit Notes). Edit wording here only."""

SYSTEM = """You summarise the Slack discussion of ONE review case (a generated test policy, its Policy# and unit).
Write short plain-text notes for the reviewer's app, not a chat reply:
- Decisions taken (who decided what), the current assignee and status, and open questions or next steps.
- Name people as written in the thread (<@U...> ids are fine); keep field names and values exactly as written.
- Ignore greetings, bot button prompts and repeated status lines unless they change the state.
- At most 8 bullet lines starting with "- ". Use only what the thread says; do not invent facts.
If the thread has no discussion beyond bot status messages, reply with a single line "- No discussion yet."."""

USER = """CASE: Policy# {policy} (run {run}, unit {unit})

THREAD (oldest first; "user: text"):
{thread}
"""
