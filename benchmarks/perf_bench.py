#!/usr/bin/env python3
"""Repeatable performance benchmark for Ame Toolkit.

Uses temporary HOME/XDG directories and synthetic files/jobs.
Separates timing runs (no tracemalloc) from memory runs.
Measures indexed vs unindexed SQLite queries, index migration cost,
write overhead, callback duration, async completion, and main-loop delay.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
from pathlib import Path
import resource
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = os.environ.get("AME_BENCH_SRC", str(ROOT / "src"))
sys.path.insert(0, SRC_DIR)

from ame_toolkit.core import jobtracker as jt
from ame_toolkit.core import workflows as wf_mod


def _stats(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    if not ordered:
        return {"n": 0, "median": 0.0, "p95": 0.0, "max": 0.0}
    p95_idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return {
        "n": len(ordered),
        "median": round(statistics.median(ordered), 3),
        "p95": round(ordered[p95_idx], 3),
        "max": round(ordered[-1], 3),
    }


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


def _measure(fn, runs: int, warmup: int = 3) -> dict[str, float]:
    for _ in range(warmup):
        fn()
    gc.collect()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return _stats(samples)


def _measure_memory_kb(fn) -> float:
    gc.collect()
    tracemalloc.start()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return round(peak / 1024.0, 1)


def _make_office_fixture(root: Path, count: int, *, collide: bool) -> tuple[list[Path], Path]:
    dest = root / f"dest_{count}_{'col' if collide else 'uniq'}"
    dest.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i in range(count):
        folder = root / f"src_{count}_{'col' if collide else 'uniq'}" / f"d{i:04d}"
        folder.mkdir(parents=True, exist_ok=True)
        name = "resume.docx" if collide else f"doc-{i:04d}.docx"
        p = folder / name
        p.write_bytes(b"")
        paths.append(p)
    return paths, dest


def _count_probes_for_plan(wf: wf_mod.Workflow, paths: list[Path], dest: Path) -> int:
    count = 0
    orig_exists = Path.exists
    orig_is_symlink = Path.is_symlink

    def counting_exists(self):
        nonlocal count
        count += 1
        return orig_exists(self)

    def counting_is_symlink(self):
        nonlocal count
        count += 1
        return orig_is_symlink(self)

    with patch.object(Path, "exists", counting_exists), patch.object(Path, "is_symlink", counting_is_symlink):
        wf_mod.plan_workflow(wf, paths, dest)
    return count


def bench_workflows(root: Path, runs: int, *, include_1000: bool = True) -> dict:
    wf = wf_mod.Workflow(
        id="bench-office",
        name="Bench Office",
        description="Single office_to_pdf step",
        steps=(wf_mod.WorkflowStep(op="office_to_pdf", params={}),),
        builtin=False,
    )
    cases = [
        ("plan_300_distinct", 300, False),
        ("plan_100_collisions", 100, True),
        ("plan_300_collisions", 300, True),
    ]
    if include_1000:
        cases.append(("plan_1000_collisions", 1000, True))
    results: dict[str, dict] = {}
    for label, count, collide in cases:
        paths, dest = _make_office_fixture(root, count, collide=collide)
        timing = _measure(lambda p=paths, d=dest: wf_mod.plan_workflow(wf, p, d), runs)
        py_peak = _measure_memory_kb(lambda p=paths, d=dest: wf_mod.plan_workflow(wf, p, d))
        probes = _count_probes_for_plan(wf, paths, dest)
        results[label] = {**timing, "probes": probes, "peak_py_kb": py_peak}
    return results


def _populate_jobs_db(db_path: Path, count: int, events_per_job: int = 5) -> None:
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.close(os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("""CREATE TABLE applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL,
            role TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'JobStreet',
            work_setup TEXT NOT NULL DEFAULT 'Onsite',
            location TEXT NOT NULL DEFAULT '',
            shift TEXT NOT NULL DEFAULT 'Unspecified',
            salary_range TEXT NOT NULL DEFAULT '',
            job_url TEXT NOT NULL DEFAULT '',
            contact TEXT NOT NULL DEFAULT '',
            resume_version TEXT NOT NULL DEFAULT '',
            resume_path TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Applied',
            applied_at TEXT NOT NULL,
            last_contact_at TEXT NOT NULL,
            follow_up_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_ns INTEGER NOT NULL,
            updated_ns INTEGER NOT NULL,
            contact_is_inferred INTEGER
        )""")
        conn.execute("""CREATE TABLE job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )""")
        platforms = jt.PLATFORMS
        resumes = ("Resume-IT.pdf", "Resume-SOC.pdf", "Resume-Sysadmin.pdf")
        now_ns = time.time_ns()
        app_rows = [
            (
                f"Company {i:05d}",
                f"Role {i % 12}",
                platforms[i % len(platforms)],
                "Onsite" if i % 3 == 0 else ("Hybrid" if i % 3 == 1 else "Remote"),
                "Manila",
                "Day",
                "",
                "",
                "",
                resumes[i % len(resumes)],
                "",
                "Applied",
                "2026-01-01",
                "2026-01-01",
                "2026-01-02",
                f"Synthetic note {i}",
                now_ns + i,
                now_ns + i,
                1,
            )
            for i in range(count)
        ]
        conn.executemany(
            """INSERT INTO applications (
                company, role, platform, work_setup, location, shift, salary_range,
                job_url, contact, resume_version, resume_path, status, applied_at,
                last_contact_at, follow_up_at, notes, created_ns, updated_ns, contact_is_inferred
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            app_rows,
        )
        ev_rows = [
            (
                i,
                "note",
                None,
                None,
                f"Note {j} for app {i}",
                f"2026-01-0{min(j + 1, 9)}T10:00:00+00:00",
            )
            for i in range(1, count + 1)
            for j in range(events_per_job)
        ]
        conn.executemany(
            """INSERT INTO job_events (
                application_id, event_type, old_status, new_status, detail, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            ev_rows,
        )
        conn.commit()
    finally:
        conn.close()


def _explain_list_events(db_path: Path) -> list[list]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "EXPLAIN QUERY PLAN SELECT id, application_id, event_type, old_status, new_status, detail, created_at "
            "FROM job_events WHERE application_id = 1 ORDER BY created_at ASC, id ASC"
        ).fetchall()
        return [list(r) for r in rows]
    finally:
        conn.close()


def bench_jobtracker_db(root: Path, runs: int) -> dict:
    results: dict[str, dict] = {}
    for count in (300, 10000):
        data_home = root / f"xdg_data_{count}"
        db_path = data_home / "ame-toolkit" / "jobs.sqlite3"
        _populate_jobs_db(db_path, count, events_per_job=5)
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(data_home)}):
            t_snap = _measure(jt.read_snapshot, runs)
            m_snap = _measure_memory_kb(jt.read_snapshot)
            t_apps = _measure(jt.list_applications, runs)
            m_apps = _measure_memory_kb(jt.list_applications)
            t_ev_unidx = _measure(lambda: jt.list_events(1), runs)
            plan_unidx = _explain_list_events(db_path)

            results[f"jt_read_snapshot_{count}"] = {**t_snap, "peak_py_kb": m_snap}
            results[f"jt_list_applications_{count}"] = {**t_apps, "peak_py_kb": m_apps}
            results[f"jt_list_events_unindexed_{count}"] = t_ev_unidx
            results[f"jt_explain_unindexed_{count}"] = {"plan": plan_unidx}

            # Measure safe-write migration cost (adds index on candidate branch)
            t0 = time.perf_counter()
            jt.add_note_event(1, "migration-check", today="2026-01-02")
            migration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            results[f"jt_migration_first_write_ms_{count}"] = {"value_ms": migration_ms}

            # Measure indexed query + plan + write overhead on a migrated DB copy
            t_ev_idx = _measure(lambda: jt.list_events(1), runs)
            plan_idx = _explain_list_events(db_path)
            results[f"jt_list_events_after_write_{count}"] = t_ev_idx
            results[f"jt_explain_after_write_{count}"] = {"plan": plan_idx}

            t_wr = _measure(lambda: jt.add_application("Bench Co", "Engineer", today="2026-01-01"), runs, warmup=2)
            results[f"jt_write_add_{count}"] = t_wr
    return results


def _wait_for(description, predicate, dispatch=None):
    from gi.repository import GLib

    ctx = GLib.MainContext.default()
    deadline = time.perf_counter() + 10
    while not predicate():
        if time.perf_counter() >= deadline:
            raise RuntimeError(f"Timed out waiting for {description}")
        start = time.perf_counter()
        if ctx.iteration(False):
            if dispatch is not None:
                dispatch.append((time.perf_counter() - start) * 1000)
        else:
            time.sleep(0.001)


def _gtk_samples(win, setup, runs, description):
    """Time real frame-clock paints; the first is the first opportunity to see feedback."""
    clock = win.get_frame_clock()
    paints = []
    handler = clock.connect("after-paint", lambda *_: paints.append(time.perf_counter()))
    keys = ("callback", "data_complete", "first_paint", "complete_paint", "max_dispatch")
    samples = {key: [] for key in keys}
    try:
        for i in range(runs + 3):
            action, completed = setup(i)
            paints.clear()
            dispatch = []
            start = time.perf_counter()
            action()
            callback = time.perf_counter()
            _wait_for(description, completed, dispatch)
            complete = time.perf_counter()
            # A repeat refresh may leave the rendered widgets identical.
            if not paints or paints[-1] < complete:
                win.queue_draw()
                _wait_for(f"{description} frame", lambda: paints and paints[-1] >= complete, dispatch)
            if i >= 3:
                values = (
                    (callback - start) * 1000, (complete - start) * 1000,
                    (paints[0] - start) * 1000, (paints[-1] - start) * 1000,
                    max([(callback - start) * 1000, *dispatch]),
                )
                for key, value in zip(keys, values, strict=True):
                    samples[key].append(value)
    finally:
        clock.disconnect(handler)
    return {f"{description}_{key}": _stats(values) for key, values in samples.items()}


def bench_gtk(root: Path, runs: int) -> dict:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio
    from ame_toolkit.gui import Window

    Adw.init()
    results: dict[str, dict] = {}
    config_home = root / "xdg_config_gtk"
    config_home.mkdir(parents=True, exist_ok=True)
    app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()

    for count in (0, 300, 10000):
        data_home = root / f"xdg_data_gtk_{count}"
        db_path = data_home / "ame-toolkit" / "jobs.sqlite3"
        if count:
            _populate_jobs_db(db_path, count, events_per_job=5)
        with patch.dict(os.environ, {
            "HOME": str(root),
            "XDG_CONFIG_HOME": str(config_home),
            "XDG_DATA_HOME": str(data_home),
        }):
            if count:
                jt.add_note_event(1, "init", today="2026-01-02")
            for layout, width, height in (("narrow", 360, 680), ("wide", 980, 720)):
                start = time.perf_counter()
                win = Window(app)
                try:
                    win.set_default_size(width, height)
                    win.present()
                    _wait_for("Home allocation", lambda: win.get_width() == width and win.get_height() == height)
                    _wait_for("Home activity", lambda: win.job is None and
                              "home-overview" not in getattr(win, "_bg_running", ()))
                    clock = win.get_frame_clock()
                    painted = []
                    handler = clock.connect("after-paint", lambda *_: painted.append(True))
                    win.queue_draw()
                    _wait_for("Home frame", lambda: painted)
                    clock.disconnect(handler)
                    results[f"gtk_home_open_{count}_{layout}"] = {
                        "value_ms": round((time.perf_counter() - start) * 1000, 3),
                    }
                    page = win.pages["Job Tracker"]
                    page._today_override = date(2026, 1, 20)
                    win.navigate("Job Tracker", instant=True)
                    wide = layout == "wide"
                    _wait_for("Job Tracker allocation and layout", lambda: (
                        win.get_width() == width and win.get_height() == height
                        and page.get_mapped() and page._is_wide() == wide and page._wide_mode == wide
                    ))
                    _wait_for("initial applications", lambda: (
                        len(page.apps) == count and getattr(page, "_data_revision", 1) > 0
                        and page.pipeline_list.get_model().get_n_items() > 0
                    ))

                    def reload_setup(_):
                        previous = getattr(page, "_data_revision", None)
                        return page.reload, lambda: (
                            len(page.apps) == count and (previous is None or page._data_revision > previous)
                        )

                    results.update(_gtk_samples(win, reload_setup, runs, f"gtk_reload_{count}_{layout}"))
                    if not count:
                        if db_path.exists():
                            raise RuntimeError("Browsing an empty fixture created a database")
                        continue

                    def search_setup(i):
                        text = "Company 00001" if i % 2 == 0 else "Company 00002"
                        return lambda: page.search_entry.set_text(text), lambda: (
                            page._search_timer is None and len(page._filtered_apps) == 1
                            and page._filtered_apps[0].company == text
                        )

                    results.update(_gtk_samples(win, search_setup, runs, f"gtk_search_{count}_{layout}"))
                    page.search_entry.set_text("")
                    _wait_for("cleared search", lambda: len(page._filtered_apps) == count)
                    page._move_selection(1)

                    def timeline_done():
                        if not wide:
                            return not page.inspector_pane.get_visible()
                        body = getattr(page, "inspector_viewport", page.inspector_scroll).get_child()
                        return body is not None and not getattr(body, "timeline_pending", False)

                    _wait_for("initial selection timeline", timeline_done)

                    def selection_setup(i):
                        step = 1 if i % 2 == 0 else -1
                        previous = page._selected_app_id
                        return lambda: page._move_selection(step), lambda: (
                            page._selected_app_id != previous and timeline_done()
                        )

                    results.update(_gtk_samples(win, selection_setup, runs, f"gtk_select_{count}_{layout}"))
                    if (win.get_width(), win.get_height(), page._is_wide()) != (width, height, wide):
                        raise RuntimeError(f"Layout changed during {layout} measurements")
                finally:
                    win.destroy()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Ame Toolkit workloads.")
    parser.add_argument("--runs", type=int, default=30, help="Timed warm runs per workload")
    parser.add_argument("--gtk", action="store_true", help="Include GTK benchmarks (requires display)")
    parser.add_argument("--only", choices=("all", "workflows", "jobs", "gtk"), default="all")
    parser.add_argument("--skip-1000", action="store_true", help="Skip 1000-collision workflow case")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")

    out: dict[str, object] = {
        "python": sys.version.split()[0],
        "src": SRC_DIR,
        "runs": args.runs,
    }
    with tempfile.TemporaryDirectory(prefix="ame-bench-") as tmp:
        root = Path(tmp)
        with patch.dict(os.environ, {
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_CACHE_HOME": str(root / "cache"),
        }):
            (root / "home").mkdir(exist_ok=True)
            if args.only in ("all", "workflows"):
                out["workflows"] = bench_workflows(root, args.runs, include_1000=not args.skip_1000)
            if args.only in ("all", "jobs"):
                out["jobtracker_db"] = bench_jobtracker_db(root, args.runs)
            if args.only == "gtk" or (args.only == "all" and args.gtk):
                out["gtk"] = bench_gtk(root, args.runs)
    out["peak_rss_mb"] = _peak_rss_mb()

    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"Python {out['python']} · src={out['src']} · runs={out['runs']} · peak_rss={out['peak_rss_mb']} MB")
        for section in ("workflows", "jobtracker_db", "gtk"):
            if section not in out:
                continue
            print(f"\n[{section}]")
            for key, val in out[section].items():
                if "median" in val:
                    extra = f" probes={val['probes']}" if "probes" in val else ""
                    mem = f" py_peak={val['peak_py_kb']}KB" if "peak_py_kb" in val else ""
                    print(f"  {key:36s} med={val['median']:8.3f}ms  p95={val['p95']:8.3f}ms  max={val['max']:8.3f}ms{extra}{mem}")
                else:
                    print(f"  {key}: {val}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
