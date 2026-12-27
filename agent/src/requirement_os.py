"""Client Requirement OS — deterministic, offline, zero provider credits.

Turns meeting notes/transcript into a structured client brief (scope,
budget, timeline, decision-maker, objections, approvals, next actions),
a confidence score and human-review flags, then feeds a proposal outline,
follow-up draft, task list and CRM export JSON. Agency templates
(web/ads/branding/support), calendar-invite pre-brief generation and
meeting-memory search over (decrypted, owner-scoped) notes.

Rules: client's own words only, never invent amounts/dates; budget and
timeline mentions are captured for human review, never committed to.
Sensitive numbers are redacted via notes.redact_sensitive.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

from .meeting_modes import MeetingMode, PreMeetingBrief, follow_up_draft
from .notes import redact_sensitive

# ---------------------------------------------------------------- templates
@dataclass(frozen=True)
class AgencyTemplate:
    id: str
    label: str
    scope_keywords: tuple
    discovery_questions: tuple
    proposal_sections: tuple

TEMPLATES = {
    "web": AgencyTemplate(
        "web", "Website / web app",
        ("website", "web site", "landing page", "e-commerce", "ecommerce",
         "online store", "booking", "portal", "dashboard", "redesign", "seo"),
        ("Who are your customers and what should they do on the site?",
         "Which pages or features are must-have for launch?",
         "Do you have content, logo and photos ready?"),
        ("Goals and audience", "Scope and pages", "Design direction",
         "Content readiness", "Launch checklist", "Support after launch")),
    "ads": AgencyTemplate(
        "ads", "Ads / lead generation",
        ("ads", "advertising", "google ads", "meta ads", "instagram ads",
         "leads", "lead generation", "campaign", "marketing"),
        ("Which product or service should the campaign promote?",
         "Which city or audience should we target?",
         "How will you handle and follow up new leads?"),
        ("Campaign goal", "Audience and targeting", "Creative plan",
         "Lead handling", "Reporting", "Optimisation cycle")),
    "branding": AgencyTemplate(
        "branding", "Branding / identity",
        ("logo", "branding", "brand identity", "brochure", "visiting card",
         "social media creatives", "packaging"),
        ("What should customers feel when they see your brand?",
         "Where will the brand appear first?",
         "Any colours or styles you like or dislike?"),
        ("Brand goals", "Identity scope", "Design directions",
         "Deliverables", "Usage guidelines", "Rollout support")),
    "support": AgencyTemplate(
        "support", "Support / maintenance",
        ("support", "maintenance", "bug", "issue", "not working", "update",
         "hosting", "domain", "renewal"),
        ("What exactly is not working, and since when?",
         "How urgent is it for your customers?",
         "Who should we update once it is fixed?"),
        ("Issue summary", "Impact", "Fix plan", "Testing",
         "Prevention", "Ongoing support")),
}

def detect_template(text: str) -> AgencyTemplate:
    low = (text or "").lower()
    best, score = TEMPLATES["web"], 0
    for tpl in TEMPLATES.values():
        hits = sum(low.count(k) for k in tpl.scope_keywords)
        if hits > score:
            best, score = tpl, hits
    return best

# ---------------------------------------------------------------- brief
_BUDGET = re.compile(
    r"(₹|rs\.?|inr|budget|లక్ష|వేలు|लाख|हजार)[^\n]{0,40}", re.I)
_AMOUNT = re.compile(
    r"(?:₹|rs\.?|inr)\s?([\d,]+(?:\.\d+)?)\s*(lakh|lac|k|thousand|crore)?"
    r"|([\d,]+(?:\.\d+)?)\s*(lakh|lac|crore)\b", re.I)
_TIMELINE = re.compile(
    r"((?:within|in|by|before|next|this)\s+(?:\d+\s*)?"
    r"(?:days?|weeks?|months?|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|january|february|march|april|may|june|july|august|"
    r"september|october|november|december)|"
    r"\d+\s*(?:days?|weeks?|months?)|urgent(?:ly)?|asap|"
    r"వారంలో|నెలలో|हफ्ते में|महीने में)", re.I)
_DECISION = re.compile(
    r"((?:i am|i'm|myself)\s+(?:the\s+)?(?:owner|founder|director|"
    r"decision maker)|(?:my|our)\s+(?:partner|director|manager|boss|"
    r"father|brother)\s+(?:will\s+)?(?:decide|approve|finalise|finalize)|"
    r"final decision[^\n]{0,40}|approval from[^\n]{0,40})", re.I)
_OBJECTION = re.compile(
    r"((?:too|very)\s+(?:expensive|costly|high|much)|concern(?:ed)?|"
    r"worried|not sure|doubt|previous (?:agency|vendor)[^\n]{0,60}|"
    r"already (?:have|tried)[^\n]{0,60}|ఖరీదు|महंगा)", re.I)
_APPROVAL = re.compile(
    r"((?:approved|approval (?:given|done)|go ahead|proceed|confirmed|"
    r"finalised|finalized|agreed|okay proceed|సరే|ठीक है)[^\n]{0,60})", re.I)
_ACTION = re.compile(
    r"((?:send|share|schedule|book|arrange|call|follow up|prepare|"
    r"review)[^\n]{0,80})", re.I)
_SCOPE = re.compile(
    r"((?:we|i)\s+(?:need|want|require|are looking for)[^\n]{0,120}|"
    r"requirement is[^\n]{0,120})", re.I)

@dataclass
class ClientBrief:
    client: str = ""
    template: str = "web"
    scope: list = field(default_factory=list)
    budget_mentions: list = field(default_factory=list)
    budget_amount_inr: float | None = None
    timeline_mentions: list = field(default_factory=list)
    decision_maker: str = ""
    objections: list = field(default_factory=list)
    approvals: list = field(default_factory=list)
    next_actions: list = field(default_factory=list)
    open_questions: list = field(default_factory=list)
    confidence: int = 0
    human_review_flags: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)

def _amount_inr(text: str):
    m = _AMOUNT.search(text or "")
    if not m:
        return None
    raw = (m.group(1) or m.group(3) or "").replace(",", "")
    unit = (m.group(2) or m.group(4) or "").lower()
    try:
        value = float(raw)
    except ValueError:
        return None
    mult = {"k": 1_000, "thousand": 1_000, "lakh": 100_000,
            "lac": 100_000, "crore": 10_000_000}.get(unit, 1)
    return value * mult

def _lines(text):
    return [ln.strip(" -•\t") for ln in re.split(r"[\n.;]+", text or "")
            if ln.strip()]

def _collect(pattern, lines, limit=8):
    out = []
    for ln in lines:
        if pattern.search(ln):
            clean = redact_sensitive(ln)[:240]
            if clean not in out:
                out.append(clean)
        if len(out) >= limit:
            break
    return out

def extract_brief(source, *, client="", template_id=None) -> ClientBrief:
    """source: transcript text, or SessionNotes dict."""
    if isinstance(source, dict):
        client = client or source.get("client", "")
        parts = list(source.get("requirements", []))
        parts += [q.get("question", "") for q in source.get("qa", [])]
        parts += list(source.get("next_steps", []))
        parts += list(source.get("follow_ups", []))
        parts += [a.get("task", "") for a in source.get("action_items", [])]
        text = "\n".join(str(p) for p in parts)
        open_q = [redact_sensitive(str(q)) for q in source.get("follow_ups", [])]
    else:
        text, open_q = str(source or ""), []
    tpl = TEMPLATES.get(template_id or "", None) or detect_template(text)
    lines = _lines(text)
    brief = ClientBrief(client=client, template=tpl.id)
    brief.scope = _collect(_SCOPE, lines) or [
        ln for ln in lines if any(k in ln.lower() for k in tpl.scope_keywords)][:5]
    brief.budget_mentions = _collect(_BUDGET, lines)
    brief.budget_amount_inr = _amount_inr(text)
    brief.timeline_mentions = _collect(_TIMELINE, lines)
    dm = _collect(_DECISION, lines, 1)
    brief.decision_maker = dm[0] if dm else ""
    brief.objections = _collect(_OBJECTION, lines)
    brief.approvals = _collect(_APPROVAL, lines)
    brief.next_actions = _collect(_ACTION, lines)
    brief.open_questions = open_q
    # confidence: evidence-weighted, never inflated
    score = 0
    score += 25 if brief.scope else 0
    score += 15 if brief.budget_mentions else 0
    score += 15 if brief.timeline_mentions else 0
    score += 15 if brief.decision_maker else 0
    score += 15 if brief.next_actions else 0
    score += 15 if (brief.approvals or brief.objections) else 0
    brief.confidence = score
    flags = []
    if brief.budget_mentions:
        flags.append("budget mentioned — owner must confirm pricing in writing; twin never commits")
    if brief.timeline_mentions:
        flags.append("timeline mentioned — owner must confirm dates before promising")
    if brief.objections:
        flags.append("objection/concern raised — owner follow-up recommended")
    if not brief.decision_maker:
        flags.append("decision-maker not identified — confirm who approves")
    if not brief.scope:
        flags.append("scope unclear — discovery questions still open")
    if brief.confidence < 60:
        flags.append(f"low confidence ({brief.confidence}/100) — human review before proposal")
    brief.human_review_flags = flags
    return brief

# ---------------------------------------------------------------- outputs
def proposal_outline(brief: ClientBrief) -> str:
    tpl = TEMPLATES[brief.template]
    lines = [f"# Proposal outline — {brief.client or 'Client'} ({tpl.label})",
             "", "Prepared from AI-representative meeting notes. "
             "Owner reviews and adds pricing/timeline before sending.", ""]
    for section in tpl.proposal_sections:
        lines.append(f"## {section}")
        if section.lower().startswith(("scope", "campaign goal", "identity", "issue")):
            lines += [f"- {s}" for s in brief.scope] or ["- To confirm with client"]
        elif "lead" in section.lower() or "rollout" in section.lower():
            lines += [f"- {a}" for a in brief.next_actions] or ["- To confirm"]
        else:
            lines.append("- Owner to complete from approved knowledge")
        lines.append("")
    if brief.human_review_flags:
        lines += ["## Human review before sending", ""]
        lines += [f"- {f}" for f in brief.human_review_flags]
    return "\n".join(lines).strip() + "\n"

def brief_follow_up(brief: ClientBrief) -> str:
    return follow_up_draft(
        title=brief.client or "Client meeting",
        requirements=brief.scope,
        next_steps=brief.next_actions,
        open_questions=brief.open_questions or
        [f for f in brief.human_review_flags if "confirm" in f])

def brief_tasks(brief: ClientBrief) -> list:
    tasks = [{"task": a, "owner": "team", "source": "meeting"} for a in brief.next_actions]
    for flag in brief.human_review_flags:
        tasks.append({"task": f"Review: {flag}", "owner": "owner", "source": "human-review"})
    if not tasks:
        tasks.append({"task": "Owner review of meeting brief", "owner": "owner",
                      "source": "human-review"})
    return tasks

def crm_export(brief: ClientBrief) -> dict:
    """Generic CRM/task JSON — importable, no vendor lock-in."""
    stage = "proposal" if brief.confidence >= 60 and brief.scope else "discovery"
    if brief.approvals and brief.confidence >= 75:
        stage = "negotiation-owner-review"
    return {
        "schema": "ai-twin.crm-export/v1",
        "contact": {"name": brief.client or None, "decision_maker": brief.decision_maker or None},
        "deal": {"template": brief.template, "stage": stage,
                 "budget_amount_inr": brief.budget_amount_inr,
                 "budget_mentions": brief.budget_mentions,
                 "timeline_mentions": brief.timeline_mentions,
                 "confidence": brief.confidence},
        "scope": brief.scope, "objections": brief.objections,
        "approvals": brief.approvals, "open_questions": brief.open_questions,
        "human_review_flags": brief.human_review_flags,
        "tasks": brief_tasks(brief),
        "disclosure": "Captured by disclosed AI representative; owner review required.",
    }

def crm_export_json(brief: ClientBrief) -> str:
    return json.dumps(crm_export(brief), indent=2, ensure_ascii=False)

# ---------------------------------------------------------------- pre-brief
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PLATFORM = re.compile(r"(zoom|google meet|microsoft teams|teams|meet)", re.I)
_WHEN = re.compile(
    r"((?:mon|tue|wed|thu|fri|sat|sun)[a-z]*[^\n,]{0,40}|"
    r"\d{1,2}[:.]\d{2}\s*(?:am|pm)?[^\n,]{0,30}|"
    r"\d{4}-\d{2}-\d{2}[^\n,]{0,30})", re.I)

def calendar_prebrief(invite_text: str, *, mode=MeetingMode.PARTICIPATE) -> dict:
    """Parse pasted calendar invite text into a pre-meeting brief."""
    text = invite_text or ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    title = ""
    for ln in lines:
        m = re.match(r"(?:title|subject|meeting)\s*[:\-]\s*(.+)", ln, re.I)
        if m:
            title = m.group(1).strip(); break
    if not title and lines:
        title = lines[0][:120]
    attendees = sorted(set(_EMAIL.findall(text)))
    platform_m = _PLATFORM.search(text)
    when_m = _WHEN.search(text)
    goal_m = re.search(r"(?:agenda|goal|purpose)\s*[:\-]\s*([^\n]+)", text, re.I)
    tpl = detect_template(text)
    lang = "te" if re.search(r"[\u0c00-\u0c7f]", text) else \
        "hi" if re.search(r"[\u0900-\u097f]", text) else "en"
    brief = PreMeetingBrief(
        title=title or "Client meeting", attendees=attendees,
        goal=goal_m.group(1).strip() if goal_m else
        f"{tpl.label} discovery and requirement capture",
        approved_topics=[tpl.label] + list(tpl.discovery_questions),
        language=lang, mode=mode)
    return {"brief": brief, "rendered": brief.render(),
            "platform": platform_m.group(1) if platform_m else "",
            "when": when_m.group(1).strip() if when_m else "",
            "template": tpl.id, "attendees": attendees}

# ---------------------------------------------------------------- memory
_STOP = set("the a an and or to of for in on is are do does you your we our i me my it this that with from will would what how when where who why".split())

def search_memory(notes, query: str, *, limit=10) -> list:
    """Rank owner notes (dicts with title/body or SessionNotes dicts)."""
    terms = [t for t in re.findall(r"[a-z0-9\u0c00-\u0c7f\u0900-\u097f]+",
             (query or "").lower()) if len(t) > 2 and t not in _STOP]
    if not terms:
        return []
    results = []
    for note in notes or []:
        if not isinstance(note, dict):
            continue
        title = str(note.get("title") or note.get("client") or "")
        body = str(note.get("body") or "")
        if not body and note.get("requirements"):
            body = "\n".join(map(str, note["requirements"] +
                                 note.get("next_steps", [])))
        hay = f"{title}\n{body}".lower()
        score = sum(hay.count(t) * (3 if t in title.lower() else 1) for t in terms)
        if not score:
            continue
        snippet = ""
        for ln in _lines(body):
            if any(t in ln.lower() for t in terms):
                snippet = redact_sensitive(ln)[:200]; break
        results.append({"id": note.get("id"), "title": title,
                        "score": score, "snippet": snippet,
                        "created_at": note.get("created_at", "")})
    return sorted(results, key=lambda r: -r["score"])[:limit]
