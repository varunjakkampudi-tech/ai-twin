from src.meeting_link import parse_meeting_link


def test_meet_link():
    p = parse_meeting_link("Join: https://meet.google.com/urg-nwyp-uez please")
    assert p.valid and p.platform == "google_meet" and p.meeting_id == "urg-nwyp-uez"
    assert "disclosed AI" in p.display_name and p.consent_gates


def test_zoom_link_passcode_warning():
    p = parse_meeting_link("https://us05web.zoom.us/j/12345678901")
    assert p.valid and p.platform == "zoom" and p.warnings
    p2 = parse_meeting_link("https://zoom.us/j/12345678901?pwd=abc")
    assert p2.valid and not any("passcode" in w for w in p2.warnings)


def test_teams_and_unknown():
    assert parse_meeting_link("https://teams.microsoft.com/l/meetup-join/19%3Aabc").platform == "teams"
    bad = parse_meeting_link("https://example.com/meeting")
    assert not bad.valid and bad.warnings
