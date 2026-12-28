import unittest
from datetime import date, datetime, timezone

from src.consent import ConsentStore
from src.meeting_toolkit import (
    Glossary,
    GlossaryTerm,
    action_items_to_csv,
    action_items_to_ics,
    build_consent_receipt,
    caption_cues,
    consent_receipt_to_text,
    default_glossary,
    forecast_usage,
    reminder_messages,
    reminder_schedule,
    summary_to_text,
    transcript_to_srt,
    transcript_to_vtt,
    verify_consent_receipt,
)

TODAY = date(2026, 12, 28)  # Monday
ACTIONS = [
    {"task": "Send proposal", "owner": "Priya", "due": "2026-12-27"},
    {"task": "Confirm scope", "owner": "Ravi", "due": "2026-12-28"},
    {"task": "Share invoice", "owner": "Priya", "due": "2026-12-30"},
    {"task": "Plan launch", "owner": "team", "due": "2027-01-15"},
    {"task": "Decide pricing", "owner": "unassigned", "due": ""},
    {"task": "Old task", "owner": "Ravi", "due": "2026-12-01",
     "status": "done"},
    {"task": "Broken date", "owner": "Ravi", "due": "next Friday-ish"},
]


class TestExports(unittest.TestCase):
    def test_csv_columns_unassigned_and_formula_guard(self):
        out = action_items_to_csv([
            {"task": "=SUM(A1:A9)", "owner": "", "due": "2027-01-05"},
            {"task": "Send, then call", "owner": "Priya", "due": ""},
            "not-a-dict",
        ])
        lines = out.strip().split("\n")
        self.assertEqual(lines[0], "task,owner,due,status")
        self.assertIn("'=SUM(A1:A9),unassigned,2027-01-05,open", lines[1])
        self.assertIn('"Send, then call",Priya,,open', lines[2])
        self.assertEqual(len(lines), 3)

    def test_csv_redacts_sensitive_numbers(self):
        out = action_items_to_csv(
            [{"task": "Call about 1234 5678 9012", "owner": "Ravi"}])
        self.assertNotIn("1234 5678 9012", out)
        self.assertIn("[redacted]", out)

    def test_srt_timed_and_untimed(self):
        srt = transcript_to_srt([
            {"speaker": "Client", "text": "Hello there.",
             "start_s": 0, "end_s": 2.5},
            {"speaker": "Twin", "text": "Namaste, how can I help?"},
        ])
        self.assertIn("1\n00:00:00,000 --> 00:00:02,500\nClient: Hello there.",
                      srt)
        self.assertIn("2\n00:00:02,500 -->", srt)  # sequential fallback
        self.assertEqual(transcript_to_srt([]), "")

    def test_vtt_voice_tags_and_markup_escaped(self):
        vtt = transcript_to_vtt([
            {"speaker": "Client", "text": "Use <b>bold</b> & co",
             "start_s": 61, "end_s": 63}])
        self.assertTrue(vtt.startswith("WEBVTT\n"))
        self.assertIn("00:01:01.000 --> 00:01:03.000", vtt)
        self.assertIn("<v Client>", vtt)
        self.assertIn("&lt;b&gt;", vtt)
        self.assertNotIn("<b>bold</b>", vtt)

    def test_ics_only_dated_items_deterministic_uid_alarm(self):
        stamp = datetime(2026, 12, 28, tzinfo=timezone.utc)
        ics = action_items_to_ics(ACTIONS, generated_at=stamp)
        self.assertEqual(ics.count("BEGIN:VEVENT"), 4)  # dated + open only
        self.assertIn("DTSTART;VALUE=DATE:20261227", ics)
        self.assertIn("TRIGGER:-P1D", ics)
        self.assertIn("SUMMARY:Send proposal", ics)
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))
        # Re-export is byte-identical: re-import updates, never duplicates.
        self.assertEqual(ics, action_items_to_ics(ACTIONS,
                                                  generated_at=stamp))

    def test_ics_escapes_and_folds_long_lines(self):
        ics = action_items_to_ics([{
            "task": "Review; approve, then send " + "very " * 30 + "long",
            "owner": "Priya", "due": "2027-01-05"}],
            generated_at=datetime(2026, 12, 28, tzinfo=timezone.utc))
        self.assertIn("Review\\; approve\\, then", ics)
        for line in ics.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_summary_text_disclosure_and_actions(self):
        text = summary_to_text({
            "client": "Acme", "disclosure_given": True,
            "consent_scope": "meeting,notes", "goal": "New website",
            "requirements": ["Online booking"],
            "action_items": ACTIONS[:2],
            "follow_ups": ["Final price?"], "next_steps": []})
        self.assertIn("AI disclosure given: yes", text)
        self.assertIn("- [ ] Send proposal (owner: Priya, due 2026-12-27)",
                      text)
        self.assertIn("Follow-ups owed", text)
        self.assertNotIn("|", text)  # no markdown tables to break paste

    def test_summary_text_warns_when_disclosure_missing(self):
        self.assertIn("NO - check before sharing",
                      summary_to_text({"client": "Acme"}))
        self.assertIn("None captured", summary_to_text(None))


class TestReminders(unittest.TestCase):
    def test_buckets_counts_and_unassigned_flag(self):
        schedule = reminder_schedule(ACTIONS, today=TODAY, lead_days=2)
        self.assertEqual(schedule["counts"], {
            "overdue": 1, "due_today": 1, "due_soon": 1, "upcoming": 1,
            "needs_review": 2, "unassigned": 1})
        overdue = schedule["overdue"][0]
        self.assertEqual(overdue["days_until_due"], -1)
        self.assertEqual(overdue["next_reminder_on"], "2026-12-28")
        self.assertEqual(schedule["upcoming"][0]["next_reminder_on"],
                         "2027-01-13")  # due - lead_days
        reasons = {e["task"]: e["reason"]
                   for e in schedule["needs_review"]}
        self.assertEqual(reasons["Decide pricing"], "no due date")
        self.assertEqual(reasons["Broken date"], "unparseable due date")
        # Done items never remind.
        all_tasks = [e["task"] for b in schedule.values()
                     if isinstance(b, list) for e in b]
        self.assertNotIn("Old task", all_tasks)

    def test_messages_grouped_by_owner_never_auto_send(self):
        messages = reminder_messages(
            reminder_schedule(ACTIONS, today=TODAY))
        by_owner = {m["owner"]: m for m in messages}
        self.assertEqual(set(by_owner), {"Priya", "Ravi"})
        self.assertIn("overdue since 2026-12-27", by_owner["Priya"]["text"])
        self.assertIn("due today", by_owner["Ravi"]["text"])
        self.assertTrue(all(m["auto_send"] is False for m in messages))

    def test_empty_and_bad_lead_days(self):
        schedule = reminder_schedule([], today=TODAY)
        self.assertEqual(schedule["counts"]["overdue"], 0)
        with self.assertRaises(ValueError):
            reminder_schedule([], today=TODAY, lead_days=-1)


class TestGlossary(unittest.TestCase):
    def test_corrects_known_mishearings_only(self):
        glossary = default_glossary()
        fixed, corrections = glossary.correct(
            "Viswa tra will send the quote station in Tenehu.")
        self.assertEqual(
            fixed, "Viswatra will send the quotation in Telugu.")
        self.assertEqual(len(corrections), 3)
        untouched, none = glossary.correct("A completely unrelated line.")
        self.assertEqual(untouched, "A completely unrelated line.")
        self.assertEqual(none, [])

    def test_longest_mishearing_wins_and_word_boundaries(self):
        glossary = Glossary([
            GlossaryTerm("Viswatra", ["viswa", "viswa tra"])])
        fixed, _ = glossary.correct("viswa tra and viswatrax")
        self.assertEqual(fixed, "Viswatra and viswatrax")

    def test_keyterms_merge_dedupe_cap_and_scripts(self):
        glossary = default_glossary()
        keyterms = glossary.keyterms(extra=["Telugu", "website"], limit=5)
        self.assertEqual(keyterms[:2], ["Telugu", "website"])
        self.assertEqual(len(keyterms), 5)
        full = glossary.keyterms()
        self.assertIn("తెలుగు", full)
        self.assertIn("हिंदी", full)
        self.assertEqual(len(full), len({k.lower() for k in full}))

    def test_add_merges_duplicates_and_round_trips(self):
        glossary = Glossary([GlossaryTerm("Acme", ["ac me"])])
        glossary.add(GlossaryTerm("acme", ["ackme"], telugu="ఆక్మీ"))
        self.assertEqual(len(glossary.terms), 1)
        restored = Glossary.from_dict(glossary.to_dict())
        self.assertEqual(restored.terms[0].mishearings, ["ac me", "ackme"])
        self.assertEqual(restored.terms[0].telugu, "ఆక్మీ")
        with self.assertRaises(ValueError):
            glossary.add(GlossaryTerm("  "))

    def test_caption_cues_corrected_wrapped_timed(self):
        cues = caption_cues(
            [{"speaker": "Client",
              "text": "Please send the quote station on whats app today "
                      "itself without any further delay at all please",
              "start_s": 0, "end_s": 4}],
            glossary=default_glossary(), language="en")
        self.assertIn("quotation", cues[0]["text"])
        self.assertIn("WhatsApp", cues[0]["text"])
        self.assertEqual(len(cues[0]["corrections"]), 2)
        for line in cues[0]["display"].split("\n"):
            self.assertLessEqual(len(line), 42)
        self.assertLessEqual(len(cues[0]["display"].split("\n")), 2)


class TestConsentReceipt(unittest.TestCase):
    def _receipt(self, tmp):
        store = ConsentStore(tmp / "consent.json")
        when = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
        records = [store.grant("client@example.com", "meeting",
                               method="onboarding-ui", when=when),
                   store.grant("client@example.com", "notes",
                               method="onboarding-ui", when=when)]
        store.revoke("client@example.com", "notes", when=when)
        records[1] = store.record_for("client@example.com", "notes")
        return build_consent_receipt(records, session_id="sess-1",
                                     issued_at=when)

    def test_receipt_scopes_hash_only_and_fingerprint(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            receipt = self._receipt(Path(tmp))
        self.assertTrue(receipt["scopes"]["meeting"]["granted"])
        self.assertFalse(receipt["scopes"]["notes"]["granted"])
        self.assertTrue(receipt["scopes"]["notes"]["revoked_at"])
        # Never-granted scope is explicit, not omitted.
        self.assertEqual(receipt["scopes"]["recording"], {"granted": False})
        self.assertNotIn("client@example.com", str(receipt))
        self.assertEqual(len(receipt["scopes"]["meeting"]["subject_hash"]),
                         64)
        self.assertTrue(verify_consent_receipt(receipt))

    def test_tampered_receipt_fails_verification(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            receipt = self._receipt(Path(tmp))
        receipt["scopes"]["recording"] = {"granted": True}
        self.assertFalse(verify_consent_receipt(receipt))
        self.assertFalse(verify_consent_receipt({}))
        self.assertFalse(verify_consent_receipt(None))

    def test_receipt_text_multilingual_disclosure(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            receipt = self._receipt(Path(tmp))
        text = consent_receipt_to_text(receipt)
        self.assertIn("disclosed AI representative", text)
        self.assertIn("Audio/video recording: NO", text)
        self.assertIn("REVOKED", text)
        self.assertIn("not used to train models", text)
        self.assertIn("AI ప్రతినిధి",
                      consent_receipt_to_text(receipt, language="te"))
        self.assertIn("AI प्रतिनिधि",
                      consent_receipt_to_text(receipt, language="hi"))


class TestForecast(unittest.TestCase):
    def forecast(self, **overrides):
        kwargs = dict(included_minutes=300, used_minutes=60,
                      period_start=date(2026, 12, 1),
                      period_end=date(2026, 12, 31), today=TODAY)
        kwargs.update(overrides)
        return forecast_usage(**kwargs)

    def test_ok_usage_no_false_alarm(self):
        result = self.forecast()
        self.assertEqual(result["alert_level"], "ok")
        self.assertEqual(result["used_pct"], 20.0)
        self.assertEqual(result["thresholds_crossed_pct"], [])
        self.assertIsNone(result["projected_exhaustion_on"])
        self.assertEqual(result["remaining_minutes"], 240.0)

    def test_burn_rate_projects_overage_and_exhaustion(self):
        result = self.forecast(used_minutes=270,
                               daily_minutes=[20, 22, 18, 25],
                               overage_rate_inr_per_minute=10)
        self.assertEqual(result["alert_level"], "critical")
        self.assertEqual(result["thresholds_crossed_pct"], [50, 80, 95][:2]
                         if result["used_pct"] < 95 else [50, 80, 95])
        self.assertGreater(result["projected_overage_minutes"], 0)
        self.assertEqual(result["projected_overage_inr"],
                         round(result["projected_overage_minutes"] * 10, 2))
        self.assertIsNotNone(result["projected_exhaustion_on"])
        self.assertEqual(result["confidence"], "high")

    def test_exhausted_and_threshold_levels(self):
        self.assertEqual(self.forecast(used_minutes=300)["alert_level"],
                         "exhausted")
        # 85% used but projection stays inside the period: warning.
        self.assertEqual(self.forecast(used_minutes=255)["alert_level"],
                         "warning")
        # Same usage with a recent burn spike: critical.
        self.assertEqual(
            self.forecast(used_minutes=255,
                          daily_minutes=[30, 30, 30])["alert_level"],
            "critical")
        self.assertEqual(
            self.forecast(used_minutes=160, today=date(2026, 12, 30))
            ["alert_level"], "watch")

    def test_low_data_confidence_is_honest(self):
        result = self.forecast(used_minutes=0, today=date(2026, 12, 2))
        self.assertEqual(result["confidence"], "low")
        self.assertIsNone(result["projected_exhaustion_on"])
        self.assertEqual(result["projected_total_minutes"], 0.0)

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            self.forecast(included_minutes=0)
        with self.assertRaises(ValueError):
            self.forecast(used_minutes=-1)
        with self.assertRaises(ValueError):
            self.forecast(period_end=date(2026, 12, 1))
        with self.assertRaises(ValueError):
            self.forecast(overage_rate_inr_per_minute=-5)


class TestWiringHardening(unittest.TestCase):
    """Competitor-P1 wiring regressions: no silent data loss/leaks."""

    def test_long_caption_split_never_truncated(self):
        text = " ".join(f"word{i}" for i in range(60))
        srt = transcript_to_srt(
            [{"speaker": "Client", "text": text, "start_s": 0, "end_s": 30}])
        for i in range(60):
            self.assertIn(f"word{i}", srt)
        self.assertNotIn("…", srt)
        cues = caption_cues(
            [{"speaker": "Client", "text": text, "start_s": 0, "end_s": 30}])
        self.assertGreater(len(cues), 1)
        joined = " ".join(c["text"] for c in cues)
        for i in range(60):
            self.assertIn(f"word{i}", joined)
        starts = [c["start_s"] for c in cues]
        self.assertEqual(starts, sorted(starts))

    def test_vtt_speaker_escaped_and_arrow_neutralised(self):
        vtt = transcript_to_vtt([{
            "speaker": "Eve> <script>", "text": "a --> b",
            "start_s": 0, "end_s": 2}])
        self.assertNotIn("<script>", vtt)
        self.assertIn("&lt;script&gt;", vtt)
        self.assertEqual(vtt.count("-->"), 1)  # timing line only
        srt = transcript_to_srt([{
            "speaker": "Eve", "text": "a --> b", "start_s": 0, "end_s": 2}])
        self.assertEqual(srt.count("-->"), 1)

    def test_glossary_replacement_escapes_and_keyterm_limit(self):
        glossary = Glossary([GlossaryTerm(r"C:\path\g<0>", ["see path"])])
        fixed, _ = glossary.correct("see path now")
        self.assertEqual(fixed, r"C:\path\g<0> now")
        self.assertEqual(glossary.keyterms(limit=0), [])

    def test_receipt_raw_subject_hashed_expired_and_latest_wins(self):
        issued = datetime(2026, 12, 28, tzinfo=timezone.utc)
        receipt = build_consent_receipt([
            {"subject": "client@example.com", "scope": "meeting",
             "granted_at": "2026-12-01T00:00:00+00:00",
             "expires_at": "2026-12-10T00:00:00+00:00",
             "revoked_at": "", "method": "ui"},
            {"subject": "client@example.com", "scope": "notes",
             "granted_at": "2026-12-01T00:00:00+00:00",
             "expires_at": "2027-01-01T00:00:00+00:00",
             "revoked_at": "2026-12-05T00:00:00+00:00", "method": "ui"},
            {"subject": "client@example.com", "scope": "notes",
             "granted_at": "2026-12-20T00:00:00+00:00",
             "expires_at": "2027-01-20T00:00:00+00:00",
             "revoked_at": "", "method": "ui"},
        ], issued_at=issued)
        self.assertNotIn("client@example.com", str(receipt))
        self.assertEqual(
            len(receipt["scopes"]["meeting"]["subject_hash"]), 64)
        self.assertFalse(receipt["scopes"]["meeting"]["granted"])  # expired
        self.assertTrue(receipt["scopes"]["notes"]["granted"])  # re-grant
        self.assertIn("EXPIRED", consent_receipt_to_text(receipt))
        self.assertTrue(verify_consent_receipt(receipt))

    def test_forecast_low_data_no_exhaustion_and_bad_daily(self):
        result = forecast_usage(
            included_minutes=300, used_minutes=290,
            period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
            today=date(2026, 12, 2), daily_minutes=[290])
        self.assertEqual(result["confidence"], "low")
        self.assertIsNone(result["projected_exhaustion_on"])
        with self.assertRaises(ValueError):
            forecast_usage(
                included_minutes=300, used_minutes=10,
                period_start=date(2026, 12, 1),
                period_end=date(2026, 12, 31), today=TODAY,
                daily_minutes=[5, -1])

    def test_summary_done_checkbox_and_duplicate_ics_uids(self):
        text = summary_to_text({"action_items": [
            {"task": "Sent", "status": "done"},
            {"task": "Pending", "status": "open"}]})
        self.assertIn("- [x] Sent", text)
        self.assertIn("- [ ] Pending", text)
        stamp = datetime(2026, 12, 28, tzinfo=timezone.utc)
        item = {"task": "Same", "owner": "Priya", "due": "2027-01-05"}
        ics = action_items_to_ics([item, dict(item)], generated_at=stamp)
        uids = [ln for ln in ics.split("\r\n") if ln.startswith("UID:")]
        self.assertEqual(len(uids), 2)
        self.assertNotEqual(uids[0], uids[1])


if __name__ == "__main__":
    unittest.main()
