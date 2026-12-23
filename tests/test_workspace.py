import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

from .support import Sandbox
from ame_toolkit.core.workspace import (
    add_project, delete_note, git_status, notes, projects, remove_project, save_note, workspace_path,
)


class WorkspaceTests(Sandbox):
    def test_workspace_rejects_linked_sqlite_sidecar(self):
        note = save_note("Keep this")
        path = workspace_path()
        target = self.downloads / "other-file"
        target.write_text("Keep this too")
        sidecar = path.with_name(path.name + "-journal")
        sidecar.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            notes()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            save_note("Do not save")
        self.assertTrue(sidecar.is_symlink())
        self.assertEqual(target.read_text(), "Keep this too")
        sidecar.rename(sidecar.with_name("unrelated-link"))
        self.assertEqual(notes(), (note,))

    def test_notes_and_projects_persist_across_cli_and_gui_without_preview_writes(self):
        self.assertIn("No matching", self.ame("notes"))
        self.assertIn("No saved", self.ame("projects"))
        self.assertFalse(workspace_path().exists())
        self.ame("notes", "--add", "-", answers="Review <release> & fix\nRead docs\n")
        note, = notes()
        self.assertEqual(note.title, "Review <release> & fix")
        self.assertIn(note.title, self.ame("notes", "DOCS"))
        self.assertEqual(self.ame("notes", "--show", str(note.id)).strip(), note.body.strip())
        self.ame("projects", "--add", self.downloads)
        self.assertEqual(projects(), (self.downloads,))
        self.assertEqual(workspace_path().stat().st_mode & 0o777, 0o600)
        edited = save_note("Updated", note)
        self.assertIn("Updated", self.ame("notes"))
        with self.assertRaises(ValueError):
            delete_note(note)
        with self.assertRaises(ValueError):
            save_note("stale", note)
        delete_note(edited)
        self.assertEqual(notes(), ())
        self.assertEqual(projects(), (self.downloads,))

    def test_invalid_notes_and_unsafe_workspace_are_rejected(self):
        with self.assertRaises(ValueError):
            save_note("   ")
        path = workspace_path()
        path.parent.mkdir(parents=True)
        target = self.downloads / "file"
        target.write_text("keep")
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            save_note("new")
        self.assertEqual(target.read_text(), "keep")

    def test_shortcut_removal_never_removes_data_and_accepts_missing_folders(self):
        file = self.downloads / "report.txt"
        file.write_text("important")
        shortcut = self.home / "alias"
        shortcut.symlink_to(self.downloads)
        add_project(shortcut)
        add_project(self.downloads)
        self.assertEqual(projects(), (self.downloads,))
        remove_project(self.downloads)
        self.assertEqual(file.read_text(), "important")
        add_project(self.downloads)
        self.downloads.rename(self.home / "renamed")
        remove_project(self.downloads)
        self.assertEqual(projects(), ())

    def test_xdg_fallback_and_missing_git(self):
        with patch.dict(os.environ, {"XDG_DATA_HOME": "relative", "PATH": str(self.home)}):
            self.assertEqual(workspace_path(), self.home / ".local/share/ame-toolkit/workspace.sqlite3")
            with self.assertRaisesRegex(ValueError, "Install Git"):
                git_status(self.downloads)


@unittest.skipUnless(shutil.which("git"), "Git is optional")
class GitTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1",
                                                 "GIT_CONFIG_GLOBAL": os.devnull}))
        self.git("init", "-b", "work")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.email=fixture@example.invalid", "-c", "user.name=Fixture",
                        *args], cwd=self.downloads, check=True, capture_output=True)

    def test_status_is_local_handles_renames_and_keeps_the_index(self):
        file = self.downloads / "x"
        self.assertIn("No commits", git_status(self.downloads).branch)
        file.write_text("original")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        self.assertIn("Clean", git_status(self.downloads).summary)
        self.git("mv", "x", "moved")
        (self.downloads / "moved").write_text("changed")
        (self.downloads / "another file").touch()
        index = self.downloads / ".git/index"
        before = index.read_bytes()
        status = git_status(self.downloads)
        self.assertEqual((status.branch, status.staged, status.unstaged, status.untracked),
                         ("work", 1, 1, 1))
        self.assertEqual(index.read_bytes(), before)
        self.assertIn("1 staged", self.ame("projects", "--status", self.downloads))
        self.assertIn("not a git repository", self.ame("projects", "--status", self.home, status=1))

    def test_modified_submodule_does_not_look_clean(self):
        child = self.home / "child"
        child.mkdir()
        self.git("init", str(child))
        (child / "a").write_text("original")
        self.git("-C", str(child), "add", "a")
        self.git("-C", str(child), "commit", "-m", "fixture")
        self.git("-c", "protocol.file.allow=always", "submodule", "add", str(child), "sub")
        self.git("commit", "-m", "add submodule")
        (self.downloads / "sub/a").write_text("changed")
        self.assertEqual(git_status(self.downloads).unstaged, 1)
