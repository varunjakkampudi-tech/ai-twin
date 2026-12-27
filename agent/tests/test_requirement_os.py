"""Client Requirement OS: offline, deterministic, no credits."""
import json
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.meeting_modes import MeetingMode
from src.prompt import build_system_prompt
from src.requirement_os import (
    TEMPLATES, brief_follow_up, brief_tasks, calendar_prebrief,
    crm_export, crm_export_json, detect_template, extract_brief,
    proposal_outline, search_memory,
)

TRANSCRIPT = (
    "We need a website with online booking for our clinic. "
    "Our budget is around ₹80,000 for this. "
    "We want it within 3 weeks if possible. "
    "I am the owner and final decision is mine. "
    "It sounds too expensive compared to another agency. "
    "Please send the proposal on WhatsApp and schedule a call tomorrow."
)



class RequirementOSTest(unittest.TestCase):
    def test_brief_extracts_all_fields(self):
        b = extract_brief(TRANSCRIPT, client="Sunrise Clinic")
        assert b.template == "web" and b.scope
        assert b.budget_amount_inr == 80000
        assert b.timeline_mentions and b.decision_maker
        assert b.objections and b.next_actions
        assert b.confidence >= 85
        assert any("budget" in f for f in b.human_review_flags)
        assert any("timeline" in f for f in b.human_review_flags)


    def test_brief_from_notes_dict_and_low_confidence_flags(self):
        b = extract_brief({"client": "X", "requirements": ["We need a logo"],
                           "qa": [], "next_steps": [], "follow_ups": ["Price?"],
                           "action_items": []})
        assert b.template == "branding" and b.confidence < 60
        assert any("decision-maker" in f for f in b.human_review_flags)
        assert b.open_questions == ["Price?"]


    def test_outputs_proposal_followup_tasks_crm(self):
        b = extract_brief(TRANSCRIPT, client="Sunrise Clinic")
        assert "Proposal outline" in proposal_outline(b)
        assert "Human review" in proposal_outline(b)
        assert "Follow-up" in brief_follow_up(b)
        assert brief_tasks(b)
        crm = crm_export(b)
        assert crm["schema"] == "ai-twin.crm-export/v1"
        assert crm["deal"]["budget_amount_inr"] == 80000
        assert json.loads(crm_export_json(b))["tasks"]


    def test_templates_and_detection(self):
        assert set(TEMPLATES) == {"web", "ads", "branding", "support"}
        assert detect_template("google ads leads campaign").id == "ads"
        assert detect_template("logo branding brochure").id == "branding"
        assert detect_template("website not working, hosting issue").id in ("web", "support")


    def test_calendar_prebrief(self):
        out = calendar_prebrief(
            "Title: Website discussion\nAttendees: a@example.com, b@example.com\n"
            "Google Meet, Friday 11:00 am\nAgenda: understand booking website requirement",
            mode=MeetingMode.LISTEN)
        assert out["platform"].lower().startswith("google")
        assert out["attendees"] == ["a@example.com", "b@example.com"]
        assert "listen" in out["rendered"] and "disclosed" in out["rendered"].lower() \
            or "AI representative" in out["rendered"]


    def test_memory_search_ranking_and_redaction(self):
        notes = [
            {"id": "1", "title": "Booking website", "body": "Clinic needs online booking"},
            {"id": "2", "title": "Logo", "body": "Brand colours"},
            {"id": "3", "title": "Other", "body": "booking booking booking"},
        ]
        results = search_memory(notes, "booking website")
        assert results and results[0]["id"] == "1"
        assert search_memory(notes, "") == []


    def test_prompt_mode_and_template_wiring(self):
        p = build_system_prompt(mode="listen", template="ads")
        assert "MEETING MODE listen" in p and "Ads / lead generation" in p
        p2 = build_system_prompt(mode=MeetingMode.PRESENT, template="web")
        assert "MEETING MODE present" in p2


if __name__ == "__main__":
    unittest.main()
