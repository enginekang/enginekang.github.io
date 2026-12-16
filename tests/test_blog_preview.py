"""Check console-free preview and generation without opening a window or port."""
import io
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from blog_preview import Preview
from blog_watch import generate


class PreviewLogsTest(unittest.TestCase):
    def test_streams_merged_output_and_exit_to_log(self):
        preview = Preview(Path.cwd(), ["--port", "4321"])
        process = Mock(stdout=io.StringIO("正在构建\n\n启动出错\n"))
        process.wait.return_value = process.poll.return_value = 2
        lines = []
        with patch.object(preview, "_listening", return_value=False), \
                patch("blog_preview.shutil.which", return_value="bundle.bat"), \
                patch("blog_preview.subprocess.Popen", return_value=process) as launch:
            preview.start(lines.append)
            preview.reader.join(2)
        self.assertEqual(launch.call_args.args[0], ["bundle.bat", "exec", "jekyll", "serve", "--port", "4321"])
        options = launch.call_args.kwargs
        self.assertEqual(options["stdout"], subprocess.PIPE)
        self.assertEqual(options["stderr"], subprocess.STDOUT)
        self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(lines[:2], ["正在构建", "启动出错"])
        self.assertIn("退出码 2", lines[-1])
        self.assertIn("运行日志", preview.status())

    def test_existing_preview_is_left_alone(self):
        preview = Preview(Path.cwd(), [])
        with patch.object(preview, "_listening", return_value=True), \
                patch.object(preview, "_same_blog", return_value=True), \
                patch("blog_preview.subprocess.Popen") as launch:
            self.assertIn("原启动窗口", preview.start())
            preview.close()
            launch.assert_not_called()

    def test_generation_logs_reach_the_window_on_success_and_failure(self):
        lines = []
        with patch("blog_watch.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "生成测试\n[OK] 1 posts, 1 updated files, 0 retired posts\n")
            self.assertIn("共 1 篇", generate(lines.append))
            run.return_value = subprocess.CompletedProcess([], 1, "原稿错误\n无法解析\n")
            with self.assertRaisesRegex(RuntimeError, "退出码 1"):
                generate(lines.append)
        self.assertEqual(lines, ["生成测试", "原稿错误", "无法解析"])
