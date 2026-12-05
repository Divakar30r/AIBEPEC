"""Local user name <-> Slack user, from UserMgmt/users.json ({"users": [{"local", "slack_email", "role"}]}).
Slack ids are looked up by email (users.lookupByEmail) and cached - never stored by hand."""
from __future__ import annotations

import json
import os
from pathlib import Path

USERS_PATH = Path(os.environ.get("SLACK_USERS_PATH") or Path(__file__).resolve().parent.parent / "UserMgmt" / "users.json")


def load_users() -> list[dict]:
    return json.loads(USERS_PATH.read_text(encoding="utf-8")).get("users", [])


class Directory:
    """Maps Slack user ids to local users; built once per bot start."""

    def __init__(self, client) -> None:
        self.by_slack: dict[str, dict] = {}
        self.missing: list[str] = []
        for u in load_users():
            try:
                sid = client.users_lookupByEmail(email=u["slack_email"])["user"]["id"]
                self.by_slack[sid] = u
            except Exception:  # not in the workspace / bad email
                self.missing.append(u.get("local", "?"))

    def local(self, slack_id: str) -> str | None:
        u = self.by_slack.get(slack_id)
        return u["local"] if u else None

    def slack_id(self, local: str) -> str | None:
        return next((sid for sid, u in self.by_slack.items() if u["local"].lower() == local.lower()), None)

    def role(self, slack_id: str) -> str | None:
        u = self.by_slack.get(slack_id)
        return u.get("role") if u else None

    def admins(self) -> list[str]:
        return [sid for sid, u in self.by_slack.items() if u.get("role") == "Admin"]
