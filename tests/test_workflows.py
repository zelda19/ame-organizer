from io import StringIO
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.support import TemporaryHome
from tests.test_media import _make_text_pdf

from ame_toolkit import cli
from ame_toolkit.core import sandbox, workflows


def _have_sandboxed(*tools: str) -> bool:
    return sandbox.is_bwrap_available() and all(sandbox.system_tool(t) for t in tools)
from ame_toolkit.core.jobs import Cancelled, Job

try:
    from PIL import Image
except ImportError:
    Image = None


class WorkflowTests(TemporaryHome):
    def test_workflow_store_rejects_link_without_changing_target(self):
        target = self.downloads / "workflows.json"
        target.write_text("{}")
        store = workflows.workflows_file()
        store.parent.mkdir(parents=True)
        store.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            workflows.list_workflows()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            workflows.duplicate_workflow("prepare-resume")
        self.assertEqual(target.read_text(), "{}")
        self.assertTrue(store.is_symlink())

    def test_builtin_workflows_and_allowlist(self):
        items = workflows.list_workflows()
        ids = {wf.id for wf in items}
        self.assertEqual(
            ids,
            {
                "prepare-resume",
                "share-photos-safely",
                "submit-schoolwork",
                "share-project",
                "prepare-gaming-clip",
            },
        )
        for wf in items:
            self.assertTrue(wf.builtin)
            workflows.validate_workflow(wf)
            for step in wf.steps:
                self.assertIn(step.op, workflows.ALLOWED_OPERATIONS)

    def test_disallowed_operation_rejected(self):
        bad = workflows.Workflow(
            id="bad-shell",
            name="Bad Shell",
            description="Should fail",
            steps=(workflows.WorkflowStep(op="rm_rf", params={"cmd": "echo hi"}),),
        )
        with self.assertRaisesRegex(ValueError, "Disallowed workflow operation"):
            workflows.validate_workflow(bad)
        with self.assertRaisesRegex(ValueError, "Disallowed workflow operation"):
            workflows.save_workflow(bad)
        with self.assertRaisesRegex(ValueError, "Disallowed workflow operation"):
            workflows.run_workflow(bad, [self.home / "a.txt"])

        cfg = workflows.workflows_file()
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({
            "custom": [{
                "id": "injected",
                "name": "Injected",
                "description": "Unsafe",
                "steps": [{"op": "shell_exec", "params": {"cmd": "id"}}],
            }],
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Disallowed workflow operation"):
            workflows.list_workflows()

    def test_crud_rename_duplicate_delete_and_persistence(self):
        wf = workflows.Workflow(
            id="my-flow",
            name="My Flow",
            description="Custom archive flow",
            steps=(workflows.WorkflowStep(op="create_archive", params={"fmt": "zip", "skip_dev_caches": True}),),
        )
        workflows.save_workflow(wf)
        self.assertTrue(workflows.workflows_file().is_file())
        self.assertEqual(workflows.get_workflow("my-flow").name, "My Flow")
        self.assertEqual(workflows.get_workflow("my flow").id, "my-flow")

        renamed = workflows.rename_workflow("my-flow", "Renamed Flow")
        self.assertEqual(renamed.name, "Renamed Flow")
        self.assertEqual(workflows.get_workflow("my-flow").name, "Renamed Flow")

        dup = workflows.duplicate_workflow("my-flow", "Renamed Copy")
        self.assertNotEqual(dup.id, "my-flow")
        self.assertEqual(dup.name, "Renamed Copy")
        self.assertFalse(dup.builtin)

        workflows.delete_workflow(dup.id)
        with self.assertRaisesRegex(ValueError, "not found"):
            workflows.get_workflow(dup.id)

        with self.assertRaisesRegex(ValueError, "(?i)built-in"):
            workflows.delete_workflow("prepare-resume")

        edited_builtin = workflows.Workflow(
            id="prepare-resume",
            name="Prepare Resume Custom",
            description="Custom limit",
            steps=(workflows.WorkflowStep(op="compress_pdf_target", params={"target_bytes": 1024 * 1024}),),
            builtin=True,
        )
        workflows.save_workflow(edited_builtin)
        self.assertTrue(workflows.is_builtin_overridden("prepare-resume"))
        self.assertEqual(workflows.get_workflow("prepare-resume").name, "Prepare Resume Custom")

        workflows.delete_workflow("prepare-resume")
        self.assertFalse(workflows.is_builtin_overridden("prepare-resume"))
        self.assertEqual(workflows.get_workflow("prepare-resume").name, "Prepare Resume")

    def test_plan_and_run_share_project_skips_dev_caches(self):
        project = self.home / "demo-project"
        project.mkdir()
        (project / "main.py").write_text("print('ok')\n", encoding="utf-8")
        cache_dir = project / "node_modules"
        cache_dir.mkdir()
        (cache_dir / "pkg.js").write_text("ignored\n", encoding="utf-8")
        out_dir = self.home / "out"
        out_dir.mkdir()

        wf = workflows.get_workflow("share-project")
        plan = workflows.plan_workflow(wf, [project], output_dir=out_dir)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0].op, "create_archive")
        self.assertEqual(plan[0].outputs[0].parent, out_dir)

        result = workflows.run_workflow(wf, [project], output_dir=out_dir)
        self.assertFalse(result.cancelled)
        self.assertEqual(len(result.failed), 0)
        self.assertEqual(len(result.outputs), 1)
        archive = result.outputs[0]
        self.assertTrue(archive.is_file())
        import zipfile
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
        self.assertTrue(any("main.py" in n for n in names))
        self.assertFalse(any("node_modules" in n for n in names))

    @unittest.skipUnless(Image is not None, "Pillow not installed")
    def test_run_share_photos_safely_preserves_original(self):
        src = self.home / "pic.jpg"
        out_dir = self.home / "shared"
        out_dir.mkdir()
        img = Image.new("RGB", (200, 150), (30, 100, 200))
        exif = img.getexif()
        exif[0x010E] = "Private camera tag"
        img.save(src, format="JPEG", quality=92, exif=exif)
        original = src.read_bytes()

        wf = workflows.get_workflow("share-photos-safely")
        result = workflows.run_workflow(wf, [src], output_dir=out_dir)
        self.assertFalse(result.cancelled)
        self.assertEqual(len(result.failed), 0)
        self.assertEqual(len(result.outputs), 1)
        self.assertEqual(src.read_bytes(), original)
        with Image.open(result.outputs[0]) as cleaned:
            self.assertNotIn(0x010E, cleaned.getexif())

    @unittest.skipUnless(_have_sandboxed("pdfunite", "gs"), "poppler, gs, and usable bubblewrap required")
    def test_run_submit_schoolwork_pdf_merge_and_compress(self):
        one = _make_text_pdf(self.home / "part1.pdf", "Part one")
        two = _make_text_pdf(self.home / "part2.pdf", "Part two")
        orig1 = one.read_bytes()
        orig2 = two.read_bytes()
        out_dir = self.home / "submit"
        out_dir.mkdir()

        wf = workflows.get_workflow("submit-schoolwork")
        result = workflows.run_workflow(wf, [one, two], output_dir=out_dir)
        self.assertFalse(result.cancelled)
        self.assertEqual(len(result.failed), 0)
        self.assertEqual(len(result.outputs), 1)
        self.assertTrue(result.outputs[0].is_file())
        self.assertEqual(one.read_bytes(), orig1)
        self.assertEqual(two.read_bytes(), orig2)

    @unittest.skipUnless(_have_sandboxed("pdfunite", "gs") and Image is not None,
                         "poppler, ghostscript, and Pillow required")
    def test_run_submit_schoolwork_mixed_pdf_and_image_merges_to_one_pdf(self):
        pdf = _make_text_pdf(self.home / "essay.pdf", "Essay text")
        photo = self.home / "scan.jpg"
        Image.new("RGB", (300, 400), (210, 220, 230)).save(photo, format="JPEG", quality=90)
        orig_pdf = pdf.read_bytes()
        orig_photo = photo.read_bytes()
        out_dir = self.home / "mixed_submit"
        out_dir.mkdir()

        wf = workflows.get_workflow("submit-schoolwork")
        self.assertEqual([step.op for step in wf.steps], ["images_to_pdf", "merge_pdfs", "compress_pdf_target"])

        result = workflows.run_workflow(wf, [pdf, photo], output_dir=out_dir)
        self.assertFalse(result.cancelled)
        self.assertEqual(len(result.failed), 0)
        self.assertEqual(len(result.outputs), 1)
        self.assertEqual(result.outputs[0].suffix.lower(), ".pdf")
        self.assertTrue(result.outputs[0].is_file())
        self.assertEqual(pdf.read_bytes(), orig_pdf)
        self.assertEqual(photo.read_bytes(), orig_photo)

    def test_cli_workflow_list_preview_apply_and_cancel(self):
        buf = StringIO()
        with patch("sys.stdout", buf):
            code = cli.main(["workflow", "list"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("prepare-resume", out)
        self.assertIn("share-project", out)
        self.assertIn("compress_pdf_target", out)

        project = self.home / "proj"
        project.mkdir()
        (project / "README.md").write_text("hi\n", encoding="utf-8")
        out_dir = self.home / "dist"
        out_dir.mkdir()

        preview_buf = StringIO()
        with patch("sys.stdout", preview_buf):
            code = cli.main(["workflow", "run", "share-project", str(project), "--output", str(out_dir)])
        self.assertEqual(code, 0)
        self.assertIn("Preview only", preview_buf.getvalue())
        self.assertEqual(list(out_dir.iterdir()), [])

        apply_buf = StringIO()
        with patch("sys.stdout", apply_buf):
            code = cli.main(["workflow", "run", "share-project", str(project), "--output", str(out_dir), "--apply"])
        self.assertEqual(code, 0)
        self.assertEqual(len(list(out_dir.iterdir())), 1)

        with patch("ame_toolkit.core.workflows.run_workflow", side_effect=Cancelled("Cancelled.")):
            stderr_buf = StringIO()
            with patch("sys.stderr", stderr_buf):
                code = cli.main(["workflow", "run", "share-project", str(project), "--output", str(out_dir), "--apply"])
        self.assertEqual(code, 130)

        with patch("sys.stderr", StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["workflow", "run", "does-not-exist", str(project)])
        self.assertEqual(ctx.exception.code, 1)

    def test_atomic_publish_does_not_overwrite_existing(self):
        dest_dir = self.home / "dest"
        dest_dir.mkdir()
        existing = dest_dir / "report.pdf"
        existing.write_bytes(b"KEEP-ME")

        tmp_src = self.home / "report.pdf"
        tmp_src.write_bytes(b"NEW-DATA")

        published = workflows._publish_temp_to_dest(tmp_src, dest_dir, set())
        self.assertNotEqual(published, existing)
        self.assertEqual(existing.read_bytes(), b"KEEP-ME")
        self.assertEqual(published.read_bytes(), b"NEW-DATA")

    def test_run_workflow_cancellation_discards_intermediate_temps(self):
        src = self.home / "resume.docx"
        src.write_bytes(b"fake-docx")
        out_dir = self.home / "cancel_out"
        out_dir.mkdir()
        job = Job()

        def fake_office_to_pdf(input_path: Path, output_path: Path, job: Job | None = None) -> Path:
            output_path.write_bytes(b"%PDF-1.4 intermediate")
            job.cancelled.set()
            return output_path

        wf = workflows.get_workflow("prepare-resume")
        with patch.object(workflows, "office_to_pdf", side_effect=fake_office_to_pdf):
            result = workflows.run_workflow(wf, [src], output_dir=out_dir, job=job)

        self.assertTrue(result.cancelled)
        self.assertEqual(result.outputs, ())
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_step2_retry_lineage_maps_to_original_inputs(self):
        src = self.home / "cv.docx"
        src.write_bytes(b"fake-docx")
        out_dir = self.home / "lineage_out"
        out_dir.mkdir()

        def fake_office_to_pdf(input_path: Path, output_path: Path, job: Job | None = None) -> Path:
            output_path.write_bytes(b"%PDF-1.4 intermediate")
            return output_path

        wf = workflows.get_workflow("prepare-resume")
        with patch.object(workflows, "office_to_pdf", side_effect=fake_office_to_pdf), \
                patch.object(workflows, "compress_pdf_to_target", side_effect=ValueError("gs boom")):
            result = workflows.run_workflow(wf, [src], output_dir=out_dir)

        self.assertEqual(len(result.failed), 1)
        self.assertEqual(result.failed[0].source, src)
        self.assertIn("gs boom", result.failed[0].error)

        # Multi-input failure records all matched original sources
        p1 = self.home / "a.pdf"
        p2 = self.home / "b.pdf"
        p1.write_bytes(b"%PDF-1")
        p2.write_bytes(b"%PDF-2")
        merge_wf = workflows.Workflow(
            id="merge-only",
            name="Merge Only",
            description="Merge PDFs",
            steps=(workflows.WorkflowStep(op="merge_pdfs"),),
        )
        with patch.object(workflows, "merge_pdfs", side_effect=ValueError("merge failed")):
            merge_result = workflows.run_workflow(merge_wf, [p1, p2], output_dir=out_dir)
        self.assertEqual([f.source for f in merge_result.failed], [p1, p2])

    def test_validation_rejects_nonfinite_unknown_and_bad_quality(self):
        from ame_toolkit.core.pdftools import parse_target_bytes

        for bad_val in (float("nan"), float("inf"), float("-inf")):
            wf = workflows.Workflow(
                id="bad-num",
                name="Bad Num",
                description="Invalid target",
                steps=(workflows.WorkflowStep(op="compress_pdf_target", params={"target_bytes": bad_val}),),
            )
            with self.assertRaises(ValueError):
                workflows.validate_workflow(wf)

        with self.assertRaises(ValueError):
            parse_target_bytes("nan", "MB")
        with self.assertRaises(ValueError):
            parse_target_bytes("inf", "KB")

        unknown = workflows.Workflow(
            id="bad-key",
            name="Bad Key",
            description="Unknown param",
            steps=(workflows.WorkflowStep(op="strip_exif", params={"shell": True}),),
        )
        with self.assertRaisesRegex(ValueError, "Unknown parameter"):
            workflows.validate_workflow(unknown)

        for bad_q in (0, 101, True):
            q_wf = workflows.Workflow(
                id="bad-q",
                name="Bad Quality",
                description="Invalid quality",
                steps=(workflows.WorkflowStep(op="convert_images", params={"fmt": "JPEG", "quality": bad_q}),),
            )
            with self.assertRaises(ValueError):
                workflows.validate_workflow(q_wf)

    def test_plan_workflow_marks_intermediate_steps(self):
        src = self.home / "resume.docx"
        src.write_bytes(b"docx")
        out_dir = self.home / "plan_out"
        out_dir.mkdir()
        wf = workflows.get_workflow("prepare-resume")
        plan = workflows.plan_workflow(wf, [src], output_dir=out_dir)
        self.assertEqual(len(plan), 2)
        self.assertTrue(plan[0].intermediate)
        self.assertNotEqual(plan[0].outputs[0].parent, out_dir)
        self.assertFalse(plan[1].intermediate)
        self.assertEqual(plan[1].outputs[0].parent, out_dir)

    def test_cli_workflow_returns_nonzero_on_partial_failure(self):
        from ame_toolkit.core.jobs import BatchFailure

        src = self.home / "a.txt"
        src.write_bytes(b"x" * 1000)
        out = self.home / "a.zip"
        out.write_bytes(b"y" * 250)
        fake_result = workflows.WorkflowResult(
            outputs=(out,),
            failed=(BatchFailure(source=self.home / "missing.txt", error="Not found"),),
            notes=(),
            before_bytes={out: 1000},
        )
        stdout_buf = StringIO()
        stderr_buf = StringIO()
        with patch("ame_toolkit.core.workflows.run_workflow", return_value=fake_result), \
                patch("sys.stdout", stdout_buf), \
                patch("sys.stderr", stderr_buf):
            code = cli.main(["workflow", "run", "share-project", str(src), "--apply"])
        self.assertEqual(code, 1)
        self.assertIn("75% saved", stdout_buf.getvalue())
        self.assertIn("missing.txt", stderr_buf.getvalue())

    def test_prepare_resume_and_gaming_clip_with_mocked_tools(self):
        out_dir = self.home / "mock_out"
        out_dir.mkdir()
        resume = self.home / "resume.docx"
        resume.write_bytes(b"r" * 4000)
        clip = self.home / "clip.mp4"
        clip.write_bytes(b"v" * 8000)

        def fake_office(src, dst, job=None):
            dst.write_bytes(b"%PDF" + b"p" * 2000)
            return dst

        def fake_compress_pdf(src, dst, target_bytes, job=None):
            dst.write_bytes(b"%PDF" + b"c" * 500)
            return dst, src.stat().st_size, dst.stat().st_size, True

        def fake_compress_video(src, dst, crf=28, max_height=None, job=None):
            dst.write_bytes(b"m" * 2000)
            return dst, src.stat().st_size, dst.stat().st_size

        with patch.object(workflows, "office_to_pdf", side_effect=fake_office), \
                patch.object(workflows, "compress_pdf_to_target", side_effect=fake_compress_pdf):
            res = workflows.run_workflow(workflows.get_workflow("prepare-resume"), [resume], output_dir=out_dir)
        self.assertEqual(len(res.outputs), 1)
        self.assertEqual(res.before_bytes[res.outputs[0]], 4000)

        with patch.object(workflows, "trim_or_compress_video", side_effect=fake_compress_video):
            res_clip = workflows.run_workflow(workflows.get_workflow("prepare-gaming-clip"), [clip], output_dir=out_dir)
        self.assertEqual(len(res_clip.outputs), 1)
        self.assertEqual(res_clip.before_bytes[res_clip.outputs[0]], 8000)

    def test_plan_workflow_collision_order_gaps_stems_symlinks_and_linear_probes(self):
        dest = self.home / "out_collisions"
        dest.mkdir()
        sources = []
        for i in range(300):
            d = self.home / "src_col" / f"d{i:03d}"
            d.mkdir(parents=True)
            p = d / "resume.docx"
            p.write_bytes(b"orig")
            sources.append(p)
        wf = workflows.Workflow(
            id="one-office",
            name="One Office",
            description="Single office_to_pdf step",
            steps=(workflows.WorkflowStep(op="office_to_pdf", params={}),),
        )

        probes = 0
        orig_exists = Path.exists
        orig_is_symlink = Path.is_symlink

        def count_exists(self_path):
            nonlocal probes
            probes += 1
            return orig_exists(self_path)

        def count_is_symlink(self_path):
            nonlocal probes
            probes += 1
            return orig_is_symlink(self_path)

        with patch.object(Path, "exists", count_exists), patch.object(Path, "is_symlink", count_is_symlink):
            plan = workflows.plan_workflow(wf, sources, output_dir=dest)
        expected = [dest / "resume.pdf", *(dest / f"resume-{i}.pdf" for i in range(1, 300))]
        self.assertEqual(list(plan[0].outputs), expected)
        self.assertLessEqual(probes, 600)

        # Pre-existing gap, dangling symlink, and literal stem collision
        gap_dest = self.home / "out_gap"
        gap_dest.mkdir()
        (gap_dest / "resume.pdf").write_bytes(b"existing")
        (gap_dest / "resume-2.pdf").symlink_to(gap_dest / "missing-target")
        lit_dir = self.home / "lit"
        lit_dir.mkdir()
        lit_1 = lit_dir / "resume-1.docx"
        lit_1.write_bytes(b"lit1")
        mixed = [lit_1, sources[0], sources[1], sources[2]]
        plan2 = workflows.plan_workflow(wf, mixed, output_dir=gap_dest)
        self.assertEqual(
            [p.name for p in plan2[0].outputs],
            ["resume-1.pdf", "resume-3.pdf", "resume-4.pdf", "resume-5.pdf"],
        )
        # Original files untouched
        for p in mixed:
            self.assertEqual(p.read_bytes(), b"lit1" if p == lit_1 else b"orig")

    def test_publish_temp_to_dest_handles_race_without_overwrite(self):
        dest = self.home / "race_out"
        dest.mkdir()
        src = self.home / "staged_src.pdf"
        src.write_bytes(b"new-content")
        reserver = workflows._NameReserver()

        orig_publish = workflows.publish_new
        calls = 0

        def racing_publish(staged, target):
            nonlocal calls
            calls += 1
            if calls == 1:
                # Simulate another process creating the file right before renameat2.
                target.write_bytes(b"winner")
                raise ValueError(f"Output already exists: {target}")
            return orig_publish(staged, target)

        with patch.object(workflows, "publish_new", side_effect=racing_publish):
            published = workflows._publish_temp_to_dest(src, dest, reserver)
        self.assertEqual((dest / "staged_src.pdf").read_bytes(), b"winner")
        self.assertEqual(published, dest / "staged_src-1.pdf")
        self.assertEqual(published.read_bytes(), b"new-content")
        self.assertEqual(calls, 2)


if __name__ == "__main__":
    unittest.main()
