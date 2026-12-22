"""Single-file demo editing and local preview, without a live site or Git remote."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import blog_games
from blog_games import Demo, metadata


class DemoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.demo = Demo("my-test", "山谷", "介绍\n<&>", b"html\r\n", b"image")

    def test_preserves_source_and_legacy_metadata(self):
        data = self.root / "_data"
        data.mkdir()
        legacy = data / "games.yml"
        original = "my-test.html:\n  title: 初版\n  controls: WASD\n"
        legacy.write_text(original, encoding="utf-8")
        self.assertEqual(metadata(self.root, "my-test")["title"], "初版")
        self.demo.save(self.root, self.demo.changes(self.root))
        info = metadata(self.root, "my-test")
        self.assertEqual(info["title"], "山谷")
        self.assertEqual(info["description"], "介绍\n<&>")
        self.assertEqual(info["cover"], "/games/my-test.png")
        self.assertEqual(legacy.read_text(encoding="utf-8"), original)
        self.assertEqual((self.root / "games/my-test.html").read_bytes(), self.demo.html)
        self.assertFalse(self.demo.changes(self.root))

    def test_invalid_file_names_and_blank_input(self):
        for slug in ("", "index", "Index", "com1", ".git", "../a", "a/b", r"a\b", "foo.html"):
            with self.subTest(slug=slug), self.assertRaises(ValueError):
                Demo(slug, "title", "intro", b"", b"")
        with self.assertRaises(ValueError):
            Demo("game", "  ", "intro", b"", b"")

    def test_changed_file_requires_new_confirmation_and_failed_save_rolls_back(self):
        changes = self.demo.changes(self.root)
        path = self.root / "games/my-test.html"
        path.parent.mkdir()
        path.write_bytes(b"existing")
        with self.assertRaises(RuntimeError):
            self.demo.save(self.root, changes)
        replace = blog_games._replace

        def fail_metadata(target, data):
            if target.suffix == ".json":
                raise OSError("write failed")
            replace(target, data)

        with patch.object(blog_games, "_replace", fail_metadata), self.assertRaises(OSError):
            self.demo.save(self.root, self.demo.changes(self.root))
        self.assertEqual(path.read_bytes(), b"existing")
        self.assertFalse(path.with_suffix(".png").exists())

    def test_editor_cancel_and_publish_lock(self):
        import tkinter as tk
        from blog_launcher import Launcher, Preview

        try:
            window = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        window.withdraw()
        self.addCleanup(window.destroy)
        app = Launcher(window, Preview(self.root, ["--port", "4555"]))
        tab = app.demos
        tab.root = self.root
        app.tabs.select(tab)
        self.assertTrue(tab.publish.instate(["disabled"]))
        tab.shot = (self.demo.html, self.demo.cover)
        tab.slug.set(self.demo.slug)
        tab.title.set(self.demo.title)
        tab.description.insert("1.0", self.demo.description)
        tab.controls()
        app.enabled.set(True)
        tab.publish.invoke()
        self.assertFalse(tab.publishing)
        self.assertFalse((self.root / "games").exists())
        app.enabled.set(False)
        self.demo.save(self.root, self.demo.changes(self.root))
        tab.title.set("新版")
        with patch("blog_games_ui.messagebox.askyesno", return_value=False) as confirm:
            tab.local.invoke()
            confirm.assert_called_once()
        self.assertFalse(self.demo.changes(self.root))
        with patch("blog_games_ui.messagebox.askyesno", return_value=False), patch("blog_games_ui.DemoPublisher") as cls:
            publisher = cls.return_value
            publisher.demo = self.demo
            tab.title.set(self.demo.title)
            # Run the queued job on this thread. This test owns no Tk mainloop.
            with patch("blog_games_ui.threading.Thread") as worker:
                tab.publish.invoke()
                self.assertTrue(app.toggle.instate(["disabled"]))
                worker.call_args.kwargs["target"]()
            kind, event = app.events.get_nowait()
            while kind != "demo":
                kind, event = app.events.get_nowait()
            tab.receive(*event)
            publisher.preview.assert_called_once()
            publisher.publish.assert_not_called()
        self.assertFalse(app.toggle.instate(["disabled"]))
        self.assertFalse(tab.publishing)
