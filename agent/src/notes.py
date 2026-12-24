"""Structured session notes: attendees, Q&A, requirements, actions, follow-ups.

Written as JSON (machine) + Markdown (human) after every session. This is the
record the human team acts on - pricing and commitments happen from here, in
writing, never live from the twin.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class SessionNotes:
    session_id: str
    platform: str = ""            # zoom | teams | meet | livekit
    client: str = ""
    goal: str = ""
    attendees: list = field(default_factory=list)
    started_at: str = field(default_factory=_now)
    ended_at: str = ""
    disclosure_given: bool = False
    qa: list = field(default_factory=list)            # {question, answer, source}
    requirements: list = field(default_factory=list)  # strings
    action_items: list = field(default_factory=list)  # {task, owner, due}
    follow_ups: list = field(default_factory=list)    # open questions owed an answer
    latency_summary: dict = field(default_factory=dict)
    minutes_used: float = 0.0

    def add_qa(self, question, answer, source="knowledge"):
        self.qa.append({"question": question.strip(), "answer": answer.strip(), "source": source})

    def add_requirement(self, text):
        text = text.strip()
        if text and text not in self.requirements:
            self.requirements.append(text)

    def add_action(self, task, owner="team", due=""):
        if task.strip():
            self.action_items.append({"task": task.strip(), "owner": owner, "due": due})

    def add_follow_up(self, question):
        question = question.strip()
        if question and question not in self.follow_ups:
            self.follow_ups.append(question)

    def finish(self, latency_summary=None, minutes_used=0.0):
        self.ended_at = _now()
        if latency_summary:
            self.latency_summary = latency_summary
        self.minutes_used = round(float(minutes_used), 2)
        return self

    def to_dict(self):
        return {
            "session_id": self.session_id, "platform": self.platform,
            "client": self.client, "goal": self.goal,
            "attendees": self.attendees, "started_at": self.started_at,
            "ended_at": self.ended_at, "disclosure_given": self.disclosure_given,
            "qa": self.qa, "requirements": self.requirements,
            "action_items": self.action_items, "follow_ups": self.follow_ups,
            "latency_summary": self.latency_summary,
            "minutes_used": self.minutes_used,
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Meeting notes - {self.client or 'Client meeting'}",
            "",
            f"- Session: `{self.session_id}` ({self.platform or 'platform not recorded'})",
            f"- Started: {self.started_at}  Ended: {self.ended_at or 'in progress'}",
            f"- Attendees: {', '.join(self.attendees) or 'not recorded'}",
            f"- AI disclosure given: {'yes' if self.disclosure_given else 'NO - check recording'}",
            f"- Goal: {self.goal or 'not recorded'}",
            f"- Minutes used: {self.minutes_used}",
            "", "## Requirements", "",
        ]
        lines += [f"- {r}" for r in self.requirements] or ["- None captured"]
        lines += ["", "## Questions and answers", ""]
        for item in self.qa:
            lines += [f"**Q:** {item['question']}", f"**A ({item['source']}):** {item['answer']}", ""]
        if not self.qa:
            lines.append("- None captured")
        lines += ["", "## Action items", ""]
        lines += [
            f"- [ ] {a['task']} (owner: {a['owner']}{', due: ' + a['due'] if a['due'] else ''})"
            for a in self.action_items
        ] or ["- None captured"]
        lines += ["", "## Follow-ups owed (answer in writing)", ""]
        lines += [f"- {q}" for q in self.follow_ups] or ["- None"]
        if self.latency_summary:
            lines += ["", "## Latency", "", f"```json\n{json.dumps(self.latency_summary, indent=2)}\n```"]
        return "\n".join(lines) + "\n"

    def write(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.session_id).strip("-") or "session"
        json_path = directory / f"{safe}.json"
        md_path = directory / f"{safe}.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        md_path.write_text(self.to_markdown(), encoding="utf-8")
        return json_path, md_path
