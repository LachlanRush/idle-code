"""Tools (SPEC.md §13): a chat that works through stages, like a skill, and leaves a document in the project's repo.

Each tool is a Markdown file in tools/ in idle-code's own repo: a few `key: value` lines at the top (name, folder…),
then what every stage is told, then one `## <Stage> (chat|work)` section per stage. A chat stage is answered like a
Plan chat; a work stage is queued like a build and writes the document in the tool's folder."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .config import REPO

TOOLS = REPO / "tools"
STAGE = re.compile(r"^## (.+?) \((chat|work)\)\s*$", re.M)


@dataclass
class Stage:
    name: str
    kind: str                   # chat: answered straight away, read-only | work: queued, writes the document
    text: str


@dataclass
class Tool:
    slug: str
    label: str
    description: str
    folder: str                 # where its documents go in the project, e.g. docs/research
    ask: str = ""               # the message box's placeholder on a new chat with this tool picked
    intro: str = ""             # what every stage is told
    stages: list[Stage] = field(default_factory=list)

    def stage(self, i: int) -> Stage | None:
        return self.stages[i] if 0 <= i < len(self.stages) else None

    def owns(self, path: str) -> bool:
        """A file in this tool's folder (where its documents go)."""
        return path.startswith(self.folder.rstrip("/") + "/")


def parse(slug: str, text: str) -> Tool:
    head, _, body = text.partition("\n---\n") if text.startswith("---\n") else ("", "", text)
    meta = {}
    for line in head.removeprefix("---\n").splitlines():
        k, sep, v = line.partition(":")
        if sep:
            meta[k.strip()] = v.strip()
    parts = STAGE.split(body)
    stages = [Stage(parts[i].strip(), parts[i + 1], parts[i + 2].strip()) for i in range(1, len(parts) - 2, 3)]
    if not stages or not meta.get("folder"):
        raise ValueError(f"tools/{slug}.md needs a folder and at least one stage")
    return Tool(slug=slug, label=meta.get("name", slug), description=meta.get("description", ""),
                folder=meta["folder"].strip("/"), ask=meta.get("ask", ""), intro=parts[0].strip(), stages=stages)


_cache: dict = {}


def load(folder: Path = TOOLS) -> dict[str, Tool]:
    """Every tool, read again only when a file in tools/ changed (the board asks every few seconds)."""
    files = sorted(folder.glob("*.md"))
    key = (str(folder), tuple((f.name, f.stat().st_mtime_ns) for f in files))
    if _cache.get("key") != key:
        _cache.update(key=key, tools={f.stem: parse(f.stem, f.read_text()) for f in files})
    return _cache["tools"]


def get(slug: str | None) -> Tool | None:
    return load().get(slug) if slug else None


def for_page() -> list[dict]:
    return [{"slug": t.slug, "label": t.label, "description": t.description, "ask": t.ask,
             "stages": [{"name": s.name, "kind": s.kind} for s in t.stages]} for t in load().values()]


def note(t: Tool, i: int, building: bool) -> str:
    """What a run on a tool chat is told: the tool, where it's up to, and what this stage is for. Given with every
    run, since the stage moves on between them."""
    s = t.stage(i)
    if not s:
        return ""
    names = " → ".join(f"{x.name} ({x.kind})" for x in t.stages)
    nxt = t.stage(i + 1)
    lines = [f"## Tool: {t.label}, stage {i + 1} of {len(t.stages)}: {s.name} ({s.kind})",
             f"Stages: {names}.",
             f"Documents go in `{t.folder}/` in the project, as Markdown. I read them on idle-code's page, shown under "
             "the reply that wrote them, so don't paste them into your reply.",
             "", t.intro, "", f"### This stage: {s.name}", s.text]
    if building and s.kind == "chat":
        lines += ["", "This is a build in a chat stage: I've asked for a change to the document. Make it in the same "
                      f"file in `{t.folder}/`, then say in a few lines what changed."]
    if building:
        lines += ["", f"Change nothing outside `{t.folder}/`. End with the build JSON block: review_point null, "
                      "then \"plan\"."]
    elif nxt:
        lines += ["", f"When this stage has what it needs, tell me to press **Next: {nxt.name}**"
                      + (" (it's queued like a build)." if nxt.kind == "work" else ".")]
    return "\n".join(lines).strip()
