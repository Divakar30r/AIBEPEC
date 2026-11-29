"""Field list (FieldDesc.MD), rules (registry_dump.json) and the level plan derived from the rule DAG."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from settings import Config

Node = tuple[str, str]  # (table, field) - field may be dotted, e.g. StakerCodes.Unique


def split_ref(ref: str) -> Node:
    table, _, field = ref.partition(".")
    return table, field


def parse_field_desc(text: str) -> dict[str, list[str]]:
    """Tolerant parser for the pseudo-JSON in FieldDesc.MD -> {table: [dotted field names]}."""
    tables: dict[str, list[str]] = {}
    cur: str | None = None
    stack: list[str | None] = []
    for line in text.splitlines():
        s = line.strip()
        head = re.match(r"^#+\s*(\w+)\s*$", s)
        if head:
            cur, stack = head.group(1), []
            tables[cur] = []
            continue
        if cur is None:
            continue
        key = re.match(r'^"(\w+)"\s*:\s*(.*)$', s)
        if key:
            name, rest = key.groups()
            if rest.strip() in ("[", "{"):
                stack.append(name)
            else:
                path = ".".join([x for x in stack if x] + [name])
                if path not in tables[cur]:
                    tables[cur].append(path)
        elif s.startswith(("{", "[")):
            stack.append(None)
        elif s.startswith(("}", "]")) and stack:
            stack.pop()
    return tables


@dataclass(frozen=True)
class Branch:
    guards: tuple[tuple[Node, Any], ...]
    constraint: str
    allowed: Any


@dataclass(frozen=True)
class Plan:
    version: str
    rules: dict[Node, tuple[Branch, ...]]
    levels: tuple[tuple[Node, ...], ...]  # fields per topological level; level 0 has no dependencies
    deps: dict[Node, tuple[Node, ...]] = None  # field -> fields it depends on (from dependency_graph)
    count_rules: dict[str, Any] | None = None  # count_dump.json
    count_version: str | None = None
    derived: dict[Node, dict[str, Any]] = None  # approved derived links: node -> {"from": [nodes], "value": formula}

    def attempted(self, levels_done: int, key_fields: set[str]) -> set[str]:
        """'Table.Field' of everything generated so far (including fields left blank)."""
        return key_fields | {f"{t}.{f}" for lv in self.levels[:levels_done] for t, f in lv}

    def level_of(self, node: Node) -> int:
        return next(i for i, lv in enumerate(self.levels) if node in lv)

    def ancestors(self, node: Node) -> set[Node]:
        """Every field `node` depends on, directly or through other fields (dependency_graph)."""
        out: set[Node] = set()
        todo = list((self.deps or {}).get(node, ()))
        while todo:
            n = todo.pop()
            if n not in out:
                out.add(n)
                todo.extend((self.deps or {}).get(n, ()))
        return out

    def descendants(self, nodes: set[Node]) -> set[Node]:
        """Every field that depends on any of `nodes`, directly or indirectly."""
        return {n for lv in self.levels for n in lv if self.ancestors(n) & set(nodes)}


def approved_links(path: Path | None) -> list[dict[str, Any]]:
    """Derivations ({field, from, value?}) of the APPROVED entries in the rule-programs file (Setup -> Rule
    programs, "derives"). Missing / unreadable file = none (generation then follows the registry dump only).
    Older files with a separate "implied" block are read too."""
    if not path or not Path(path).exists():
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = [p["derives"] for p in data.get("programs", [])
           if p.get("status") == "approved" and isinstance(p.get("derives"), dict)]
    out += [d for d in (data.get("implied") or {}).get("derived", []) if d.get("status") == "approved"]
    return [d for d in out if isinstance(d.get("field"), str) and d.get("from")]


def build_plan(cfg: Config) -> Plan:
    dump = json.loads(cfg.registry_dump.read_text(encoding="utf-8"))
    rules: dict[Node, tuple[Branch, ...]] = {}
    deps: dict[Node, list[Node]] = {}
    for ref, r in dump["rules"].items():
        node = split_ref(ref)
        rules[node] = tuple(
            Branch(tuple((split_ref(g), v) for g, v in b["guards"].items()), b["constraint"], b["allowed"])
            for b in r["branches"])
        deps[node] = [split_ref(d) for d in r["depends_on"]]

    fields = parse_field_desc(cfg.field_desc.read_text(encoding="utf-8"))
    nodes: list[Node] = [(t, f) for t, fs in fields.items() if t in cfg.tables for f in fs
                         if f != cfg.tables[t].get("key_field", cfg.key_field) and f != cfg.key_field]
    for n in dump.get("fields", []):  # rule fields missing from FieldDesc.MD (e.g. Gender) are still generated
        if split_ref(n) not in nodes and split_ref(n)[0] in cfg.tables:
            nodes.append(split_ref(n))

    graph_deps: dict[Node, list[Node]] = {}
    for src, dependents in dump.get("dependency_graph", {}).items():
        for d in dependents:
            graph_deps.setdefault(split_ref(d), []).append(split_ref(src))
    # approved derived links (Field order): the field is computed from / generated after its inputs
    derived: dict[Node, dict[str, Any]] = {}
    for link in approved_links(getattr(cfg, "rule_programs", None)):
        node, src = split_ref(link["field"]), [split_ref(f) for f in link["from"]]
        if node[0] not in cfg.tables:
            continue
        derived[node] = {"from": src, "value": link.get("value")}
        for d in src:
            for target in (deps, graph_deps):
                if d not in target.setdefault(node, []):
                    target[node].append(d)

    level: dict[Node, int] = {}

    def lvl(n: Node, seen: frozenset = frozenset()) -> int:  # longest path from a field with no dependencies
        if n not in level:
            if n in seen:
                return 0  # a cycle in the links: stop climbing
            level[n] = 1 + max((lvl(d, seen | {n}) for d in deps.get(n, [])), default=-1)
        return level[n]
    for n in nodes:
        lvl(n)
    top = max((level[n] for n in nodes), default=0)
    levels = tuple(tuple(n for n in nodes if level[n] == i) for i in range(top + 1))
    count_rules = None
    if cfg.count_dump and cfg.count_dump.exists():
        count_rules = json.loads(cfg.count_dump.read_text(encoding="utf-8"))
    return Plan(dump["version"], rules, levels, {n: tuple(d) for n, d in graph_deps.items()},
                count_rules, count_rules.get("version") if count_rules else None, derived)
