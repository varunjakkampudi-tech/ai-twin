import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from meeting_modes import (
    MeetingMode, PreMeetingBrief, check_escalation, follow_up_draft, mode_allows_speech,
)


def test_listen_mode_only_disclosure_and_escalation():
    assert not mode_allows_speech(MeetingMode.LISTEN)
    assert mode_allows_speech(MeetingMode.LISTEN, is_disclosure=True)
    assert mode_allows_speech(MeetingMode.LISTEN, is_escalation_notice=True)
    assert mode_allows_speech(MeetingMode.PARTICIPATE)
    assert mode_allows_speech(MeetingMode.PRESENT)


def test_escalation_triggers_multilingual():
    assert check_escalation("What is the price for this?").urgency == "normal"
    assert check_escalation("Can we sign the contract today?").urgency == "high"
    assert check_escalation("ధర ఎంత?") is not None
    assert check_escalation("Tell me about your services") is None


def test_pre_meeting_brief_disclosure_and_forbidden():
    brief = PreMeetingBrief(title="Discovery", attendees=["Client"], approved_topics=["services"])
    text = brief.render()
    assert "AI representative" in text and "pricing" in text


def test_follow_up_draft_no_pricing_commitment():
    draft = follow_up_draft(title="Discovery", requirements=["Website"], next_steps=["Proposal"], open_questions=[])
    assert "Website" in draft and "confirm scope, timeline and pricing separately" in draft
