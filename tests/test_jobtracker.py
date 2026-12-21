from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from .support import Sandbox
from ame_toolkit.core import jobtracker as jt
from ame_toolkit.settings import Settings, config_file, load as load_settings, save as save_settings


class JobTrackerCoreTests(Sandbox):
    def test_read_only_browsing_creates_no_db(self):
        self.assertFalse(jt.jobs_path().exists())
        self.assertEqual(jt.list_applications(), ())
        self.assertEqual(jt.list_events(), ())
        self.assertEqual(jt.find_duplicates("Acme", "IT Support"), ())
        self.assertFalse(jt.jobs_path().exists())

    def test_missing_mutations_and_failed_first_add_leave_no_database(self):
        for mutate in (
            lambda: jt.update_status(1, "Interview"), lambda: jt.log_followup(1),
            lambda: jt.add_note_event(1, "note"), lambda: jt.delete_application(1),
        ):
            with self.subTest(mutate=mutate):
                with self.assertRaisesRegex(ValueError, "not found"):
                    mutate()
                self.assertFalse(jt.jobs_path().exists())
        with patch.object(jt, "_now_iso", side_effect=sqlite3.OperationalError("failed timeline")):
            with self.assertRaisesRegex(sqlite3.Error, "failed timeline"):
                jt.add_application("Acme", "IT")
        self.assertFalse(jt.jobs_path().exists())

    def test_concurrent_first_adds_preserve_both_timelines(self):
        from threading import Barrier

        publish = jt.publish_new
        barrier = Barrier(2, timeout=5)

        def publish_together(temporary, path):
            barrier.wait()
            return publish(temporary, path)

        with patch.object(jt, "publish_new", publish_together), ThreadPoolExecutor(2) as pool:
            apps = list(pool.map(lambda company: jt.add_application(company, "IT"), ("Acme", "Example")))
        stored, events = jt.read_snapshot()
        self.assertEqual({a.id for a in stored}, {a.id for a in apps})
        self.assertEqual(len(stored), 2)
        self.assertEqual([e.application_id for e in events], [1, 2])

    def test_applied_date_correction_preserves_real_contact(self):
        inferred = jt.add_application("Inferred", "IT", applied_at="2026-01-01")
        corrected = jt.update_application(inferred.id, applied_at="2026-01-10")
        self.assertEqual(corrected.last_contact_at, "2026-01-10")
        self.assertFalse(jt.detect_followups([corrected], today="2026-01-20")[0].likely_ghosted)
        contacted = jt.add_application("Explicit", "IT", applied_at="2026-01-01", last_contact_at="2026-01-01")
        followed = jt.add_application("Same-day follow-up", "IT", applied_at="2026-01-01")
        jt.log_followup(followed.id, today="2026-01-01")
        replied = jt.add_application("Same-day reply", "IT", applied_at="2026-01-01")
        jt.update_status(replied.id, "Screening", today="2026-01-01")
        for app in (contacted, followed, replied):
            self.assertEqual(jt.update_application(app.id, applied_at="2026-01-10").last_contact_at, "2026-01-01")
        app = jt.update_application(inferred.id, applied_at="2026-01-02", status="Interview", today="2026-01-06")
        self.assertEqual(app.last_contact_at, "2026-01-06")

    def test_legacy_contact_inference_uses_timeline(self):
        implicit = jt.add_application("Inferred", "IT", applied_at="2026-01-01")
        followed = jt.add_application("Followed", "IT", applied_at="2026-01-01")
        jt.log_followup(followed.id, today="2026-01-01")
        with sqlite3.connect(jt.jobs_path()) as db:
            db.execute("ALTER TABLE applications DROP COLUMN contact_is_inferred")
        self.assertEqual(jt.get_application(followed.id).last_contact_at, "2026-01-01")
        self.assertEqual(jt.update_application(implicit.id, applied_at="2026-01-02").last_contact_at, "2026-01-02")
        self.assertEqual(jt.update_application(followed.id, applied_at="2026-01-02").last_contact_at, "2026-01-01")

    def test_conversion_history_and_late_replies(self):
        initial = jt.add_application("Initial offer", "IT", status="Offer", applied_at="2026-01-01")
        jt.update_status(initial.id, "Withdrawn", today="2026-01-08")
        late = jt.add_application("Late reply", "IT", applied_at="2026-01-01")
        jt.update_status(late.id, "Ghosted", today="2026-01-15")
        jt.update_status(late.id, "Screening", today="2026-01-24")
        jt.update_status(late.id, "Interview", today="2026-01-26")
        jt.update_status(late.id, "Rejected", today="2026-01-27")
        stats = jt.compute_stats(jt.list_applications(), jt.list_events(), today="2026-01-28")
        self.assertEqual((stats.replied, stats.interviewed_ever, stats.offered_ever), (2, 2, 1))
        self.assertEqual((stats.avg_days_to_reply, stats.rejected, stats.ghosted), (23.0, 1, 0))
        self.assertEqual(stats.by_platform[0].interviews, 2)

    def test_crud_and_timeline_audit_log(self):
        app = jt.add_application(
            "Acme Corp",
            "IT Support",
            platform="JobStreet",
            work_setup="Onsite",
            location="Makati",
            shift="Day",
            salary_range="25k-30k",
            resume_path="/tmp/Resume-IT-Support.pdf",
            follow_up_at="2026-01-10",
            today=date(2026, 1, 1),
        )
        self.assertEqual(app.resume_version, "Resume-IT-Support.pdf")
        self.assertEqual(jt.jobs_path().stat().st_mode & 0o777, 0o600)
        self.assertEqual(jt.jobs_path().parent.stat().st_mode & 0o777, 0o700)

        # Update status records timeline event and updates last_contact_at
        app = jt.update_status(app.id, "Screening", today=date(2026, 1, 4))
        self.assertEqual(app.status, "Screening")
        self.assertEqual(app.last_contact_at, "2026-01-04")

        # Follow-up clears overdue date and appends event
        app = jt.log_followup(app.id, "Sent polite email", today=date(2026, 1, 12))
        self.assertEqual(app.last_contact_at, "2026-01-12")
        self.assertIsNone(app.follow_up_at)

        jt.add_note_event(app.id, "Recruiter prefers morning calls", today=date(2026, 1, 13))

        events = jt.list_events(app.id)
        self.assertEqual(
            [e.event_type for e in events],
            ["created", "status_change", "follow_up", "note"],
        )
        self.assertEqual(events[1].old_status, "Applied")
        self.assertEqual(events[1].new_status, "Screening")

        # Cascade delete removes events too
        jt.delete_application(app.id)
        self.assertEqual(jt.list_applications(), ())
        self.assertEqual(jt.list_events(app.id), ())

    def test_duplicate_detection_is_case_insensitive_and_non_blocking(self):
        first = jt.add_application("Contoso Ltd", "SOC Analyst", today=date(2026, 1, 1))
        dups = jt.find_duplicates("  contoso ltd ", "soc analyst")
        self.assertEqual([d.id for d in dups], [first.id])
        self.assertEqual(jt.find_duplicates("Contoso Ltd", "SOC Analyst", exclude_id=first.id), ())

        # Re-applying is allowed (warns without blocking)
        second = jt.add_application("contoso ltd", "soc analyst", today=date(2026, 2, 1))
        self.assertEqual(len(jt.find_duplicates("Contoso Ltd", "SOC Analyst")), 2)
        self.assertNotEqual(first.id, second.id)

    def test_symlink_and_hardlink_safety(self):
        path = jt.jobs_path()
        path.parent.mkdir(parents=True, mode=0o700)
        victim = self.downloads / "victim.sqlite3"
        victim.write_text("do not touch")
        path.symlink_to(victim)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            jt.add_application("Acme", "Dev")
        self.assertEqual(victim.read_text(), "do not touch")
        path.unlink()

        # Hard link (st_nlink > 1) rejected
        real_file = self.downloads / "real.sqlite3"
        real_file.write_bytes(b"")
        os.link(real_file, path)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            jt.list_applications()
        path.unlink()

        # Symlink parent directory rejected
        real_dir = self.home / "real-data-dir"
        real_dir.mkdir()
        path.parent.rmdir()
        path.parent.symlink_to(real_dir)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            jt.add_application("Acme", "Dev")

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            jt.add_application("", "Role")
        with self.assertRaises(ValueError):
            jt.add_application("Company", "   ")
        with self.assertRaises(ValueError):
            jt.add_application("Company", "Role", status="Imaginary")
        with self.assertRaises(ValueError):
            jt.add_application("Company", "Role", applied_at="2026-99-99")
        with self.assertRaises(ValueError):
            jt.add_application("Company\0Evil", "Role")
        with self.assertRaises(ValueError):
            jt.get_application(999)

    def test_ghost_detector_threshold_edge_cases(self):
        today = date(2026, 1, 20)
        a_13 = jt.add_application("A13", "Dev", applied_at="2026-01-07", today=today)
        a_14 = jt.add_application("A14", "Dev", applied_at="2026-01-06", today=today)
        iv_9 = jt.add_application("IV9", "Dev", status="Interview", applied_at="2026-01-11", today=today)
        iv_10 = jt.add_application("IV10", "Dev", status="Screening", applied_at="2026-01-10", today=today)
        overdue = jt.add_application("OD", "Dev", applied_at="2026-01-19", follow_up_at="2026-01-20", today=today)
        rejected = jt.add_application("REJ", "Dev", status="Rejected", applied_at="2025-12-01", follow_up_at="2025-12-10", today=today)

        flags = {f.application.id: f for f in jt.detect_followups(jt.list_applications(), today=today)}
        self.assertFalse(flags[a_13.id].likely_ghosted)
        self.assertEqual(flags[a_13.id].days_silent, 13)
        self.assertTrue(flags[a_14.id].likely_ghosted)
        self.assertEqual(flags[a_14.id].days_silent, 14)
        self.assertFalse(flags[iv_9.id].likely_ghosted)
        self.assertTrue(flags[iv_10.id].likely_ghosted)
        self.assertTrue(flags[overdue.id].overdue_followup)
        self.assertFalse(flags[overdue.id].likely_ghosted)
        self.assertFalse(flags[rejected.id].likely_ghosted)
        self.assertFalse(flags[rejected.id].overdue_followup)

        # Sorting by most silent puts active apps ahead of closed apps
        sorted_apps = jt.filter_applications(jt.list_applications(), sort="most_silent", today=today)
        self.assertEqual(sorted_apps[0].id, a_14.id)
        self.assertEqual(sorted_apps[-1].id, rejected.id)

        # Ghosted filter returns likely ghosted
        ghosts = jt.filter_applications(jt.list_applications(), status="Likely Ghosted", today=today)
        self.assertEqual({a.id for a in ghosts}, {a_14.id, iv_10.id})

    def test_stats_funnel_and_breakdowns(self):
        ref = date(2026, 2, 10)
        # App 1: JobStreet, Onsite, CV-A -> Screening (4d) -> Interview (6d) -> Offer (10d)
        a1 = jt.add_application("Co1", "R1", platform="JobStreet", work_setup="Onsite", resume_version="CV-A", applied_at="2026-01-20", today=ref)
        jt.update_status(a1.id, "Screening", today=date(2026, 1, 24))
        jt.update_status(a1.id, "Interview", today=date(2026, 1, 26))
        jt.update_status(a1.id, "Offer", today=date(2026, 1, 30))

        # App 2: JobStreet, Remote, CV-A -> Ghosted
        a2 = jt.add_application("Co2", "R2", platform="JobStreet", work_setup="Remote", resume_version="CV-A", applied_at="2026-01-01", today=ref)
        jt.update_status(a2.id, "Ghosted", today=date(2026, 1, 20))

        # App 3: LinkedIn, Hybrid, CV-B -> Rejected (2d reply)
        a3 = jt.add_application("Co3", "R3", platform="LinkedIn", work_setup="Hybrid", resume_version="CV-B", applied_at="2026-02-05", today=ref)
        jt.update_status(a3.id, "Rejected", today=date(2026, 2, 7))

        # App 4: Indeed, Onsite, CV-B -> Applied (this week)
        jt.add_application("Co4", "R4", platform="Indeed", work_setup="Onsite", resume_version="CV-B", applied_at="2026-02-09", today=ref)

        stats = jt.compute_stats(jt.list_applications(), jt.list_events(), today=ref)
        self.assertEqual(stats.total, 4)
        self.assertEqual(stats.active, 1)
        self.assertEqual(stats.replied, 2)  # Co1 + Co3
        self.assertEqual(stats.interviewed_ever, 1)
        self.assertEqual(stats.offered_ever, 1)
        self.assertEqual(stats.ghosted, 1)
        self.assertEqual(stats.response_rate, 50.0)
        self.assertEqual(stats.interview_rate, 25.0)
        self.assertEqual(stats.offer_rate, 25.0)
        self.assertEqual(stats.ghost_rate, 25.0)
        self.assertEqual(stats.avg_days_to_reply, 3.0)  # (4 + 2) / 2
        self.assertEqual(stats.this_week, 2)  # Feb 5 & Feb 9
        self.assertEqual(stats.weekly_avg_4w, 0.8)  # 3 apps in last 28d (Jan 20, Feb 5, Feb 9) / 4 = 0.75 -> 0.8

        plat = {r.label: r for r in stats.by_platform}
        self.assertEqual(plat["JobStreet"].applied, 2)
        self.assertEqual(plat["JobStreet"].response_rate, 50.0)
        self.assertEqual(plat["JobStreet"].ghost_rate, 50.0)

        res = {r.label: r for r in stats.by_resume}
        self.assertEqual(res["CV-A"].applied, 2)
        self.assertEqual(res["CV-B"].applied, 2)

        setup = {r.label: r for r in stats.by_setup}
        self.assertEqual(setup["Onsite"].applied, 2)

    def test_exports_are_atomic_and_never_overwrite(self):
        app = jt.add_application("Acme", "Engineer", platform="LinkedIn", resume_version="CV-2026", today=date(2026, 2, 1))
        jt.update_status(app.id, "Interview", today=date(2026, 2, 3))
        apps = jt.list_applications()
        events = jt.list_events()

        csv_out = self.downloads / "jobs.csv"
        md_out = self.downloads / "jobs.md"
        json_out = self.downloads / "jobs.json"

        jt.export_jobs_csv(apps, csv_out)
        jt.export_jobs_markdown(apps, md_out)
        jt.export_jobs_json(apps, events, json_out)

        self.assertIn("Acme", csv_out.read_text(encoding="utf-8"))
        self.assertIn("| Acme | Engineer | Interview |", md_out.read_text(encoding="utf-8"))
        data = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "ame-sync-v1")
        self.assertEqual(len(data["applications"]), 1)
        self.assertEqual(len(data["events"]), 2)

        # Refuse to overwrite existing files
        for existing in (csv_out, md_out, json_out):
            with self.assertRaisesRegex(ValueError, "already exists"):
                if existing.suffix == ".csv":
                    jt.export_jobs_csv(apps, existing)
                elif existing.suffix == ".md":
                    jt.export_jobs_markdown(apps, existing)
                else:
                    jt.export_jobs_json(apps, events, existing)

    def test_unicode_duplicates_csv_formula_neutralization_and_url_validation(self):
        app = jt.add_application("Über GmbH", "Café IT", notes=" =1+1", location="+63", salary_range="-100", contact="@hr")
        self.assertEqual([d.id for d in jt.find_duplicates("über gmbh", "café it")], [app.id])

        csv_out = self.downloads / "safe.csv"
        jt.export_jobs_csv([app], csv_out)
        text = csv_out.read_text(encoding="utf-8")
        self.assertIn("'=1+1", text)
        self.assertIn("'+63", text)
        self.assertIn("'-100", text)
        self.assertIn("'@hr", text)

        # Direct call with leading whitespace formula string is also neutralized
        from ame_toolkit.core.jobtracker import _csv_cell
        self.assertEqual(_csv_cell(" =1+1"), "' =1+1")
        self.assertEqual(_csv_cell("\t@cmd"), "'\t@cmd")

        self.assertTrue(jt.is_safe_job_url("https://example.com/job/1"))
        self.assertTrue(jt.is_safe_job_url("http://example.com/job/2"))
        self.assertFalse(jt.is_safe_job_url("file:///etc/passwd"))
        self.assertFalse(jt.is_safe_job_url("javascript:alert(1)"))
        self.assertFalse(jt.is_safe_job_url("https://"))
        self.assertFalse(jt.is_safe_job_url("http://[bad"))

    def test_cli_respects_persisted_ghost_thresholds(self):
        save_settings(Settings(job_ghost_applied_days=3, job_ghost_interview_days=2))
        from datetime import timedelta
        old_date = (date.today() - timedelta(days=5)).isoformat()
        jt.add_application("QuickGhost", "Dev", applied_at=old_date)

        ls_out = self.ame("jobs", "list", "--ghosted")
        self.assertIn("QuickGhost", ls_out)
        self.assertIn("likely ghosted", ls_out)
        stats_out = self.ame("jobs", "stats")
        self.assertIn("Likely Ghosted: 1", stats_out)

    def test_settings_persist_ghost_thresholds(self):
        self.assertEqual(load_settings().job_ghost_applied_days, 14)
        self.assertEqual(load_settings().job_ghost_interview_days, 10)
        save_settings(Settings(job_ghost_applied_days=21, job_ghost_interview_days=7))
        loaded = load_settings()
        self.assertEqual(loaded.job_ghost_applied_days, 21)
        self.assertEqual(loaded.job_ghost_interview_days, 7)

    def test_cli_surfaces_settings_and_duplicate_check_errors(self):
        path = config_file()
        path.parent.mkdir(parents=True)
        path.write_text('{"job_ghost_applied_days": 0}')
        self.assertIn("Could not read job tracker settings", self.ame("jobs", "stats", status=1))
        self.assertFalse(jt.jobs_path().exists())
        db = jt.jobs_path()
        db.parent.mkdir(parents=True)
        db.write_text("not SQLite")
        self.assertIn("Could not check for duplicate applications", self.ame("jobs", "add", "Acme", "IT", status=1))
        self.assertEqual(db.read_text(), "not SQLite")

    def test_cli_jobs_commands(self):
        self.assertIn("No matching", self.ame("jobs", "list"))
        self.assertFalse(jt.jobs_path().exists())

        out = self.ame(
            "jobs", "add", "Northwind", "IT Helpdesk",
            "--platform", "Indeed", "--setup", "Hybrid",
            "--location", "Cebu", "--shift", "Night",
            "--salary", "28k", "--resume", "CV-Helpdesk.pdf",
            "--notes", "Applied via referral",
        )
        self.assertIn("Added #1: Northwind", out)

        # Duplicate warning on stderr without blocking
        dup_out = self.ame("jobs", "add", "northwind", "it helpdesk")
        self.assertIn("possible duplicate", dup_out.lower())
        self.assertIn("Added #2:", dup_out)

        ls_out = self.ame("jobs", "list", "--platform", "Indeed", "--search", "helpdesk")
        self.assertIn("Northwind", ls_out)

        self.ame("jobs", "update", "1", "--status", "Interview", "--follow-up", "2026-12-31")
        show_out = self.ame("jobs", "show", "1")
        self.assertIn("Interview", show_out)
        self.assertIn("Timeline:", show_out)

        fu_out = self.ame("jobs", "followup", "1", "--note", "Checked in via email")
        self.assertIn("Logged follow-up for #1", fu_out)

        stats_out = self.ame("jobs", "stats")
        self.assertIn("Total Applied: 2", stats_out)
        self.assertIn("By Platform:", stats_out)

        for fmt, ext in (("csv", ".csv"), ("md", ".md"), ("json", ".json")):
            target = self.downloads / f"cli-jobs{ext}"
            exp_out = self.ame("jobs", "export", str(target), "--format", fmt)
            self.assertIn("Exported 2 application(s)", exp_out)
            self.assertTrue(target.is_file())

        self.assertIn("--yes", self.ame("jobs", "delete", "2", status=1))
        self.assertEqual(len(jt.list_applications()), 2)
        del_out = self.ame("jobs", "delete", "2", "--yes")
        self.assertIn("Deleted application #2", del_out)
        self.assertEqual(len(jt.list_applications()), 1)

    def test_symlinked_ancestor_and_sidecar_rejected(self):
        real_data = self.home / "real-data"
        real_data.mkdir()
        link_data = self.home / "link-data"
        link_data.symlink_to(real_data)
        with patch.dict("os.environ", {"XDG_DATA_HOME": str(link_data)}):
            with self.assertRaises(ValueError):
                jt.add_application("Symlink Co", "Analyst")
            with self.assertRaises(ValueError):
                jt.list_applications()

        jt.add_application("Sidecar Co", "Analyst")
        db = jt.jobs_path()
        outside = self.home / "outside"
        outside.write_text("bad")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = db.with_name(db.name + suffix)
            sidecar.symlink_to(outside)
            try:
                with self.assertRaises(ValueError):
                    jt.list_applications()
                with self.assertRaises(ValueError):
                    jt.add_application("Another", "Role")
            finally:
                sidecar.unlink()

    def test_datetime_normalization_unknown_fields_crlf_and_threshold_bounds(self):
        from datetime import datetime

        dt_applied = datetime(2026, 12, 10, 14, 30, 59)
        dt_followup = datetime(2026, 12, 20, 9, 15, 0)
        app = jt.add_application(
            "DateTime\r\nCo", "Support\rEng",
            applied_at=dt_applied,
            follow_up_at=dt_followup,
            today=datetime(2026, 12, 25, 23, 59, 59),
        )
        self.assertEqual(app.applied_at, "2026-12-10")
        self.assertEqual(app.last_contact_at, "2026-12-10")
        self.assertEqual(app.follow_up_at, "2026-12-20")

        with self.assertRaises(ValueError):
            jt.update_application(app.id, nonexistent_field="boom")

        # Markdown export escapes \r\n and \r so table rows stay intact
        md_path = self.downloads / "crlf-export.md"
        jt.export_jobs_markdown([app], md_path)
        md_text = md_path.read_text(encoding="utf-8")
        self.assertNotIn("\r", md_text)
        self.assertIn("| DateTime Co | Support Eng |", md_text)

        # Threshold bounds 1..365 enforced consistently
        for bad in (0, 366, -1):
            with self.assertRaises(ValueError):
                jt.detect_followups([app], applied_days=bad)
            with self.assertRaises(ValueError):
                jt.detect_followups([app], interview_days=bad)
        cfg = config_file()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('{"job_ghost_applied_days": 366}')
        with self.assertRaises(ValueError):
            load_settings()

    def test_search_includes_status_and_precomputed_flags_reused(self):
        app1 = jt.add_application("Alpha", "Dev", status="Withdrawn", applied_at="2026-12-01")
        app2 = jt.add_application("Beta", "Dev", status="Applied", applied_at="2026-12-01")
        found = jt.filter_applications([app1, app2], search="withdrawn")
        self.assertEqual([a.id for a in found], [app1.id])
        flags = {f.application.id: f for f in jt.detect_followups([app1, app2], today="2026-12-20")}
        with patch.object(jt, "detect_followups", side_effect=AssertionError("should reuse flags")):
            filtered = jt.filter_applications([app1, app2], status="Likely Ghosted", flags=flags)
        self.assertEqual([a.id for a in filtered], [app2.id])

    def test_cli_parity_and_validation(self):
        out = self.ame(
            "jobs", "add", "Parity Co", "SOC Analyst",
            "--contact", "recruiter@parity.test",
            "--applied", "2026-12-01",
            "--resume-path", "/tmp/resume.pdf",
        )
        self.assertIn("Added #1: Parity Co", out)
        app = jt.get_application(1)
        self.assertEqual(app.contact, "recruiter@parity.test")
        self.assertEqual(app.applied_at, "2026-12-01")
        self.assertEqual(app.resume_path, "/tmp/resume.pdf")
        self.assertEqual(app.resume_version, "resume.pdf")

        # --next-follow-up on followup
        self.ame("jobs", "followup", "1", "--note", "Pinged", "--next-follow-up", "2026-12-30")
        self.assertEqual(jt.get_application(1).follow_up_at, "2026-12-30")

        # ame jobs note ID TEXT
        note_out = self.ame("jobs", "note", "1", "Recruiter asked for portfolio")
        self.assertIn("Added note to #1", note_out)
        self.assertTrue(any(e.event_type == "note" and "portfolio" in e.detail for e in jt.list_events(1)))

        # Reject invalid --status in list
        self.assertIn("Invalid status filter", self.ame("jobs", "list", "--status", "Bogus", status=1))
        # Valid status filter aliases still work
        self.assertIn("Parity Co", self.ame("jobs", "list", "--status", "Active"))

        # Require at least one update flag
        self.assertIn("Specify at least one field to update", self.ame("jobs", "update", "1", status=1))

        # --resume filter on list
        self.assertIn("Parity Co", self.ame("jobs", "list", "--resume", "resume.pdf"))
        self.assertIn("No matching", self.ame("jobs", "list", "--resume", "other.pdf"))

    def test_resume_filter_closed_group_urgent_sort_and_batch_status(self):
        today = date(2026, 12, 20)
        overdue = jt.add_application(
            "Overdue Co", "IT", applied_at="2026-12-18", follow_up_at="2026-12-19",
            resume_version="CV-Support.pdf", today=today,
        )
        stale = jt.add_application(
            "Stale Co", "IT", applied_at="2026-12-01",
            resume_version="CV-SOC.pdf", today=today,
        )
        fresh = jt.add_application(
            "Fresh Co", "IT", applied_at="2026-12-19",
            resume_version="CV-Support.pdf", today=today,
        )
        closed_rej = jt.add_application("Rej Co", "IT", status="Rejected", applied_at="2026-12-10", today=today)
        closed_wd = jt.add_application("WD Co", "IT", status="Withdrawn", applied_at="2026-12-11", today=today)
        apps = jt.list_applications()

        # Resume version filter
        cv_sup = jt.filter_applications(apps, resume_version="cv-support.pdf", today=today)
        self.assertEqual({a.id for a in cv_sup}, {overdue.id, fresh.id})

        # Closed group includes Rejected, Ghosted, Withdrawn
        closed = jt.filter_applications(apps, status="Closed", today=today)
        self.assertEqual({a.id for a in closed}, {closed_rej.id, closed_wd.id})

        # Needs Follow-Up includes overdue and likely ghosted
        need_fu = jt.filter_applications(apps, status="Needs Follow-Up", today=today)
        self.assertEqual({a.id for a in need_fu}, {overdue.id, stale.id})

        # Urgent sort: overdue first, then likely ghosted, then active, then closed
        urgent = jt.filter_applications(apps, sort="urgent", today=today)
        self.assertEqual([a.id for a in urgent[:3]], [overdue.id, stale.id, fresh.id])

        # Batch status update records events atomically
        updated = jt.mark_status_batch([stale.id, fresh.id], "Ghosted", detail="Batch triage", today=today)
        self.assertEqual(len(updated), 2)
        self.assertTrue(all(a.status == "Ghosted" for a in updated))
        self.assertTrue(any(e.event_type == "status_change" and e.detail == "Batch triage" for e in jt.list_events(stale.id)))
        closed_after = jt.filter_applications(jt.list_applications(), status="Closed", today=today)
        self.assertEqual({a.id for a in closed_after}, {closed_rej.id, closed_wd.id, stale.id, fresh.id})

    def test_job_url_validation_on_write_and_dir_mode_tightening(self):
        # Unsafe URLs rejected on add and update
        for bad_url in ("javascript:alert(1)", "file:///etc/passwd", "https://", "http://[bad"):
            with self.assertRaisesRegex(ValueError, "http:// or https://"):
                jt.add_application("BadURL Co", "IT", job_url=bad_url)
        self.assertFalse(jt.jobs_path().exists())

        app = jt.add_application("GoodURL Co", "IT", job_url="https://example.com/jobs/1")
        self.assertEqual(app.job_url, "https://example.com/jobs/1")
        with self.assertRaisesRegex(ValueError, "http:// or https://"):
            jt.update_application(app.id, job_url="javascript:evil()")
        self.assertEqual(jt.get_application(app.id).job_url, "https://example.com/jobs/1")

        # Empty URL is allowed on add and update (clears URL)
        cleared = jt.update_application(app.id, job_url="")
        self.assertEqual(cleared.job_url, "")

        # Existing overly permissive parent directory is tightened to 0o700 on write
        os.chmod(jt.jobs_path().parent, 0o755)
        self.assertEqual(jt.jobs_path().parent.stat().st_mode & 0o777, 0o755)
        jt.add_application("Tighten Co", "IT")
        self.assertEqual(jt.jobs_path().parent.stat().st_mode & 0o777, 0o700)

    def test_reverted_misclick_does_not_inflate_reply_stats(self):
        ref = date(2026, 2, 10)
        # Mis-clicked Screening then reverted back to Applied
        reverted = jt.add_application("Oops Co", "IT", applied_at="2026-02-01", today=ref)
        jt.update_status(reverted.id, "Screening", today=date(2026, 2, 2))
        jt.update_status(reverted.id, "Applied", today=date(2026, 2, 2))

        stats = jt.compute_stats(jt.list_applications(), jt.list_events(), today=ref)
        self.assertEqual(stats.replied, 0)
        self.assertEqual(stats.response_rate, 0.0)
        self.assertIsNone(stats.avg_days_to_reply)

        # Later real reply uses the post-revert transition date
        jt.update_status(reverted.id, "Interview", today=date(2026, 2, 7))
        stats = jt.compute_stats(jt.list_applications(), jt.list_events(), today=ref)
        self.assertEqual(stats.replied, 1)
        self.assertEqual(stats.interviewed_ever, 1)
        self.assertEqual(stats.response_rate, 100.0)
        self.assertEqual(stats.avg_days_to_reply, 6.0)

        # App added by mistake as Screening then reverted to Applied does not stay counted as replied
        wrong_init = jt.add_application("WrongInit Co", "IT", status="Screening", applied_at="2026-02-01", today=ref)
        jt.update_status(wrong_init.id, "Applied", today=date(2026, 2, 2))
        stats_after = jt.compute_stats([jt.get_application(wrong_init.id)], jt.list_events(wrong_init.id), today=ref)
        self.assertEqual(stats_after.replied, 0)
        self.assertEqual(stats_after.response_rate, 0.0)
        self.assertIsNone(stats_after.avg_days_to_reply)

    def test_import_jobs_json_round_trip_dedupe_and_validation(self):
        a1 = jt.add_application(
            "Alpha Co", "IT Support", platform="LinkedIn", job_url="https://example.com/1",
            contact="hr@alpha.test", applied_at="2026-01-10", today=date(2026, 1, 10),
        )
        jt.update_status(a1.id, "Interview", today=date(2026, 1, 15))
        jt.add_note_event(a1.id, "Technical round", today=date(2026, 1, 16))
        a2 = jt.add_application("Beta Co", "SOC Analyst", applied_at="2026-01-12", today=date(2026, 1, 12))

        export_path = self.downloads / "roundtrip.json"
        jt.export_jobs_json(jt.list_applications(), jt.list_events(), export_path)

        # Reset DB cleanly to test fresh import
        jt.jobs_path().unlink()
        self.assertFalse(jt.jobs_path().exists())

        # Dry-run creates no DB
        preview = jt.import_jobs_json(export_path, apply=False)
        self.assertFalse(preview.applied)
        self.assertEqual((preview.total, preview.added, preview.skipped, preview.invalid), (2, 2, 0, 0))
        self.assertEqual(preview.events_added, 4)  # a1: 3 events, a2: 1 event
        self.assertFalse(jt.jobs_path().exists())

        # Apply imports everything and remaps events cleanly
        done = jt.import_jobs_json(export_path, apply=True)
        self.assertTrue(done.applied)
        self.assertEqual((done.added, done.events_added), (2, 4))
        imported = {a.company: a for a in jt.list_applications()}
        self.assertEqual(set(imported), {"Alpha Co", "Beta Co"})
        alpha_events = jt.list_events(imported["Alpha Co"].id)
        self.assertEqual([e.event_type for e in alpha_events], ["created", "status_change", "note"])
        self.assertEqual(len(jt.list_events(imported["Beta Co"].id)), 1)

        # Re-importing skips duplicates safely
        dup_run = jt.import_jobs_json(export_path, apply=True)
        self.assertEqual((dup_run.added, dup_run.skipped, dup_run.events_added), (0, 2, 0))
        self.assertEqual(len(jt.list_applications()), 2)

        # Reject bad schema
        bad_schema = self.downloads / "bad-schema.json"
        bad_schema.write_text(json.dumps({"schema": "other-v1", "applications": []}))
        with self.assertRaisesRegex(ValueError, "Unsupported import schema"):
            jt.import_jobs_json(bad_schema)

        # Mixed valid/invalid payload skips bad URL and bad date rows safely
        mixed = self.downloads / "mixed.json"
        mixed.write_text(json.dumps({
            "schema": jt.SYNC_SCHEMA,
            "applications": [
                {"id": 10, "company": "BadURL", "role": "Dev", "applied_at": "2026-01-20", "job_url": "javascript:alert(1)"},
                {"id": 11, "company": "BadDate", "role": "Dev", "applied_at": "not-a-date"},
                {"id": 12, "company": "Valid New", "role": "Dev", "applied_at": "2026-01-20"},
            ],
            "events": [
                {"application_id": 12, "event_type": "created", "new_status": "Applied", "detail": "ok", "created_at": "2026-01-20T10:00:00+08:00"},
            ],
        }))
        res = jt.import_jobs_json(mixed, apply=True)
        self.assertEqual((res.added, res.invalid, res.events_added), (1, 2, 1))
        self.assertTrue(any(a.company == "Valid New" for a in jt.list_applications()))

        # Malformed field types and duplicate ids in JSON do not crash or misattach events
        malformed = self.downloads / "malformed.json"
        malformed.write_text(json.dumps({
            "schema": jt.SYNC_SCHEMA,
            "applications": [
                {"id": 1, "company": 123, "role": "Dev", "applied_at": "2026-01-21"},
                {"id": [1], "company": "BadId", "role": "Dev", "applied_at": "2026-01-21"},
                {"id": 50, "company": "BadStatus", "role": "Dev", "status": 42, "applied_at": "2026-01-21"},
                {"id": 51, "company": "BadDateType", "role": "Dev", "applied_at": 20260121},
                {"id": 52, "company": "FalsyContact", "role": "Dev", "applied_at": "2026-01-21", "last_contact_at": 0},
                {"id": 53, "company": "FalsyFollowUp", "role": "Dev", "applied_at": "2026-01-21", "follow_up_at": False},
                {"id": 77, "company": "First ID77", "role": "Dev", "applied_at": "2026-01-21"},
                {"id": 77, "company": "Dup ID77", "role": "QA", "applied_at": "2026-01-22"},
            ],
            "events": [
                {"application_id": {"bad": 1}, "event_type": "note", "detail": "x", "created_at": "2026-01-21T10:00:00+08:00"},
                {"application_id": 77, "event_type": "note", "detail": "belongs to first", "created_at": "2026-01-21T10:00:00+08:00"},
            ],
        }))
        mal_res = jt.import_jobs_json(malformed, apply=True)
        self.assertEqual((mal_res.added, mal_res.invalid, mal_res.events_added), (1, 7, 1))
        self.assertFalse(any(a.company in ("FalsyContact", "FalsyFollowUp") for a in jt.list_applications()))
        first_77 = next(a for a in jt.list_applications() if a.company == "First ID77")
        self.assertFalse(any(a.company == "Dup ID77" for a in jt.list_applications()))
        self.assertEqual([e.detail for e in jt.list_events(first_77.id)], ["belongs to first"])

    def test_cli_full_update_sort_json_import_and_ghost_stale(self):
        from datetime import timedelta

        old_applied = (date.today() - timedelta(days=20)).isoformat()
        fresh_applied = date.today().isoformat()
        jt.add_application("Stale CLI Co", "Support", applied_at=old_applied, follow_up_at="2026-12-31")
        jt.add_application("Fresh CLI Co", "Analyst", applied_at=fresh_applied)

        # Full update parity + --clear-follow-up
        self.ame(
            "jobs", "update", "1",
            "--company", "Updated Co", "--role", "Senior Support",
            "--platform", "Referral", "--setup", "Remote",
            "--location", "Cebu", "--shift", "Mid",
            "--salary", "40k", "--url", "https://example.com/updated",
            "--contact", "recruiter@updated.test", "--resume", "CV-v2.pdf",
            "--clear-follow-up",
        )
        updated = jt.get_application(1)
        self.assertEqual(updated.company, "Updated Co")
        self.assertEqual(updated.role, "Senior Support")
        self.assertEqual(updated.platform, "Referral")
        self.assertEqual(updated.work_setup, "Remote")
        self.assertEqual(updated.location, "Cebu")
        self.assertEqual(updated.shift, "Mid")
        self.assertEqual(updated.salary_range, "40k")
        self.assertEqual(updated.job_url, "https://example.com/updated")
        self.assertEqual(updated.contact, "recruiter@updated.test")
        self.assertEqual(updated.resume_version, "CV-v2.pdf")
        self.assertIsNone(updated.follow_up_at)

        # list --sort urgent --json
        raw_json = self.ame("jobs", "list", "--sort", "urgent", "--json")
        rows = json.loads(raw_json)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["company"], "Updated Co")
        self.assertTrue(rows[0]["likely_ghosted"])

        # ghost-stale preview then apply
        preview_ghost = self.ame("jobs", "ghost-stale")
        self.assertIn("Preview: 1 stale", preview_ghost)
        self.assertEqual(jt.get_application(1).status, "Applied")
        applied_ghost = self.ame("jobs", "ghost-stale", "--apply")
        self.assertIn("Marked 1 application(s) as Ghosted", applied_ghost)
        self.assertEqual(jt.get_application(1).status, "Ghosted")

        # Export -> fresh DB -> CLI import preview -> CLI import --apply
        exp_path = self.downloads / "cli-sync.json"
        self.ame("jobs", "export", str(exp_path), "--format", "json")
        jt.jobs_path().unlink()
        imp_preview = self.ame("jobs", "import", str(exp_path))
        self.assertIn("Preview: 2 added", imp_preview)
        self.assertFalse(jt.jobs_path().exists())
        imp_done = self.ame("jobs", "import", str(exp_path), "--apply")
        self.assertIn("Imported: 2 added", imp_done)
        self.assertEqual(len(jt.list_applications()), 2)


if __name__ == "__main__":
    unittest.main()
