"""CaseBOT - Slack bot for unit assignments (Bolt, Socket Mode: no public URL / webhook needed).

    uv run python -m Slack.bot          (from MultiAgent/; needs Slack/.env - see Slack/.env.example)

Flow
  Admin, as a DM to CaseBOT:  Case <Policy#> assign it to 'CI'    (local name from UserMgmt/users.json)
  (also works as a channel mention, with @User or the local name)
  The Policy# (unit key) is looked up in the run files (newest run first); unknown -> told, nothing posted.
  CaseBOT -> DM to User with Accept / Reject buttons
  Accept  -> Slack/assignments.json["<RunID>:<UnitID>"] = User's local name (UserMgmt/users.json)
  Reject  -> a post in SLACK_REVIEW_CHANNEL titled "Case <Policy#> - Run <RunID>:<UnitID>", tagging the admin
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (ROOT / "DataGenerator", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
load_dotenv(HERE / ".env")

from Slack import assignments  # noqa: E402

ASSIGN_RE = re.compile(
    r"case\s+['\"‘’“”]?(?P<policy>[\w\-/]+)['\"‘’“”]?\s+assign\s+it\s+to\s+['\"‘’“”]?"
    r"(?:<@(?P<user>[A-Z0-9]+)(?:\|[^>]*)?>|(?P<name>[\w.\-]+))",
    re.IGNORECASE,
)


def parse_assign(text: str) -> dict | None:
    """"Case P1001 assign it to 'CI'" -> {"policy": "P1001", "user": None, "name": "CI"};
    with a mention (<@U123>) instead: "user": "U123", "name": None."""
    m = ASSIGN_RE.search(text or "")
    return {"policy": m["policy"], "user": m["user"], "name": m["name"]} if m else None


def find_policy(policy: str) -> tuple[str, int] | None:
    """(run_id, unit_id) of the unit whose key is this Policy#, newest run first; None when it exists nowhere."""
    from settings import load_config

    runs = Path(os.environ.get("REVIEWUI_RUNS_DIR") or load_config().output_dir)
    for p in sorted(runs.glob("run_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for u in d.get("units", []):
            if str(u.get("key")) == policy:
                return str(d.get("run_id", p.stem[4:])), int(u["unit_id"])
    return None


def offer_blocks(case: str, key: str, admin: str, value: str) -> list[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn",
                                     "text": f"<@{admin}> assigned you *Case {key}* (Run {case}) for review."}},
        {"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": "Accept"}, "style": "primary",
             "action_id": "case_accept", "value": value},
            {"type": "button", "text": {"type": "plain_text", "text": "Reject"}, "style": "danger",
             "action_id": "case_reject", "value": value},
        ]},
    ]


def build_app():
    from slack_bolt import App

    from Slack.users import Directory

    app = App(token=os.environ["SLACK_BOT_TOKEN"])
    users = Directory(app.client)
    if users.missing:
        print(f"CaseBOT: not found in Slack by email: {', '.join(users.missing)}")
    review_channel = os.environ.get("SLACK_REVIEW_CHANNEL", "")

    def handle(event, say, client):
        admin, thread = event["user"], event.get("thread_ts") or event["ts"]
        cmd = parse_assign(event.get("text", ""))
        if not cmd:
            say(text="Usage: `Case <Policy#> assign it to '<user>'`", thread_ts=thread)
            return
        if cmd["name"]:
            cmd["user"] = users.slack_id(cmd["name"])
            if not cmd["user"]:
                say(text=f"'{cmd['name']}' is not a user in UserMgmt/users.json (or not found in Slack).",
                    thread_ts=thread)
                return
        if users.role(admin) != "Admin":
            say(text=f"<@{admin}> only an Admin can assign cases.", thread_ts=thread)
            return
        if not users.local(cmd["user"]):
            say(text=f"<@{cmd['user']}> is not in UserMgmt/users.json.", thread_ts=thread)
            return
        key = cmd["policy"]
        found = find_policy(key)
        if found is None:
            say(text=f"Policy {key} not found in any run.", thread_ts=thread)
            return
        run_id, unit_id = found
        case = f"{run_id}:{unit_id}"
        value = json.dumps({"run": run_id, "unit": unit_id, "key": key, "to": cmd["user"], "by": admin,
                            "ch": event["channel"], "ts": thread})
        dm = client.conversations_open(users=cmd["user"])["channel"]["id"]
        client.chat_postMessage(channel=dm, text=f"Case {key} (Run {case}) assigned to you - Accept or Reject",
                                blocks=offer_blocks(case, key, admin, value))
        say(text=f"Case {key} (Run {case}) offered to <@{cmd['user']}>.", thread_ts=thread)

    @app.event("app_mention")
    def on_mention(event, say, client):
        handle(event, say, client)

    @app.event("message")
    def on_dm(event, say, client):
        if event.get("channel_type") == "im" and not event.get("bot_id") and not event.get("subtype"):
            handle(event, say, client)

    def _answer(body, client, accepted: bool):
        v = json.loads(body["actions"][0]["value"])
        clicker, case = body["user"]["id"], f"{v['run']}:{v['unit']}"
        if clicker != v["to"]:
            return
        verdict = "Accepted" if accepted else "Rejected"
        client.chat_update(channel=body["channel"]["id"], ts=body["message"]["ts"],
                           text=f"Case {v['key']} (Run {case}) - {verdict}", blocks=[
                               {"type": "section", "text": {"type": "mrkdwn",
                                                            "text": f"*Case {v['key']}* (Run {case}) - {verdict}"}}])
        if accepted:
            assignments.assign(v["run"], v["unit"], users.local(clicker))
            client.chat_postMessage(channel=v["ch"], thread_ts=v["ts"],
                                    text=f"Case {v['key']} accepted by <@{clicker}> - assigned.")
        else:
            client.chat_postMessage(channel=review_channel or v["ch"], text=f"Case {v['key']} - Run {case} rejected",
                                    blocks=[
                                        {"type": "header", "text": {"type": "plain_text",
                                                                    "text": f"Case {v['key']} - Run {case}"}},
                                        {"type": "section", "text": {"type": "mrkdwn",
                                                                     "text": f"<@{v['by']}> <@{clicker}> rejected this case - please reassign."}},
                                    ])

    @app.action("case_accept")
    def on_accept(ack, body, client):
        ack()
        _answer(body, client, True)

    @app.action("case_reject")
    def on_reject(ack, body, client):
        ack()
        _answer(body, client, False)

    return app


def main() -> None:
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    print("CaseBOT running (Socket Mode). Ctrl+C to stop.")
    SocketModeHandler(build_app(), os.environ["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
