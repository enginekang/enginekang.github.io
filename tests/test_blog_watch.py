import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from blog_watch import Monitor, NoSources


class WatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "_posts").mkdir()
        (root / "resources.html").write_text("index")
        source = root / "Docs"
        source.mkdir()
        self.post = source / "2026-01-01-first.md"
        self.post.write_text("first")
        self.build = Mock(return_value="OK")
        self.job = Monitor(Mock(), source, root, self.build)
        self.publisher = Mock()
        self.publisher.publish.side_effect = lambda allowed: self.assertTrue(allowed())

    def poll(self, now):
        with patch("blog_watch.time.monotonic", return_value=now):
            self.job.poll()

    def test_startup_and_burst_of_saves_rename_and_delete(self):
        self.poll(0)
        self.assertIsNone(self.job.session)
        second = self.post.with_name("2026-01-02-second.md")
        second.write_text("test")
        self.poll(1)
        second.write_text("test 2")
        self.poll(2)
        second = second.rename(second.with_suffix(".markdown"))
        self.poll(3)
        self.poll(5)
        self.assertEqual(self.build.call_count, 2)
        second.unlink()
        self.poll(6)
        self.poll(8)
        self.assertEqual(self.build.call_count, 3)
        self.assertIsNone(self.job.pending)

    def test_agent_instructions_do_not_trigger_build_or_publish(self):
        self.poll(0)
        self.job.session = (self.publisher, 5)
        (self.job.source / "AGENTS.md").write_text("local instructions")
        section = self.job.source / "section"
        section.mkdir()
        (section / "agents.MD").write_text("section instructions")
        self.poll(1)
        self.poll(3)
        self.poll(10)
        self.build.assert_called_once()
        self.publisher.publish.assert_not_called()
        self.post.unlink()
        with self.assertRaises(NoSources):
            self.job.inputs()

    def test_new_save_restarts_publish_timer_and_unchecking_cancels(self):
        self.job.session = (self.publisher, 10)
        self.poll(0)
        self.post.write_text("edited again")
        self.poll(9)
        self.poll(11)
        self.poll(20)
        self.publisher.publish.assert_not_called()
        self.poll(22)
        self.publisher.publish.assert_called_once()
        self.job.request.set()
        self.poll(23)
        self.job.session = None
        self.poll(35)
        self.publisher.publish.assert_called_once()

    def test_change_during_conversion_and_build_failure_never_publish_stale_output(self):
        self.job.session = (self.publisher, 5)
        self.build.side_effect = lambda: self.post.write_text("changed during build")
        self.poll(0)
        self.assertIsNone(self.job.pending)
        self.build.side_effect = RuntimeError("invalid input")
        with self.assertRaises(RuntimeError):
            self.poll(1)
        self.poll(20)
        self.publisher.publish.assert_not_called()

    def test_publish_now_confirms_after_build_and_does_not_enable_auto(self):
        def answer(kind, payload):
            if kind == "confirm_once":
                self.build.assert_called_once()
                payload[1].put(True)

        self.job.emit.side_effect = answer
        self.publisher.publish.side_effect = None
        with patch("blog_watch.Publisher", return_value=self.publisher):
            self.job.publish_now.set()
            self.poll(0)
        self.publisher.preview.assert_called_once_with(manual=True)
        self.publisher.publish.assert_called_once()
        self.assertTrue(self.publisher.publish.call_args.kwargs["manual"])
        self.assertIsNone(self.job.session)
        self.post.write_text("new content")
        self.poll(1)
        self.poll(3)
        self.poll(40)
        self.publisher.publish.assert_called_once()

    def test_publish_now_replaces_countdown_and_rechecks_files(self):
        self.job.session = (self.publisher, 30)
        self.poll(0)
        self.assertIsNotNone(self.job.pending)

        def answer(kind, payload):
            if kind == "confirm_once":
                self.post.write_text("changed during confirmation")
                payload[1].put(True)

        self.job.emit.side_effect = answer
        with patch("blog_watch.Publisher", return_value=self.publisher):
            self.job.publish_now.set()
            self.poll(1)
        self.assertIsNone(self.job.pending)
        self.publisher.publish.assert_not_called()
        self.assertIn("once_error", [call.args[0] for call in self.job.emit.call_args_list])

    def test_publish_now_cancels_and_build_failure_does_not_publish(self):
        def decline(kind, payload):
            if kind == "confirm_once":
                payload[1].put(False)

        self.job.emit.side_effect = decline
        with patch("blog_watch.Publisher", return_value=self.publisher):
            self.job.publish_now.set()
            self.poll(0)
            self.build.side_effect = RuntimeError("failed")
            self.job.publish_now.set()
            self.poll(1)
        self.publisher.preview.assert_called_once()
        self.publisher.publish.assert_not_called()
        self.assertFalse(self.job.publish_now.is_set())
        self.assertIsNone(self.job.pending)

    def test_publish_now_preserves_auto_mode_and_replaces_pending_job(self):
        self.job.session = (self.publisher, 15)
        self.poll(0)
        self.job.emit.side_effect = lambda kind, data: data[1].put(True) if kind == "confirm_once" else None
        with patch("blog_watch.Publisher") as cls:
            self.job.publish_now.set()
            self.poll(1)
            self.poll(20)
            cls.return_value.publish.assert_called_once()
            self.publisher.publish.assert_not_called()
            self.assertEqual(self.job.session, (cls.return_value, 15))
            self.post.write_text("another update")
            self.poll(21)
            self.poll(23)
            self.poll(39)
            self.assertEqual(cls.return_value.publish.call_count, 2)
