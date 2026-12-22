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
