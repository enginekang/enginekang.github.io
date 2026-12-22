"""Poll the external Markdown directory and serialize builds and publication."""

import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from blog_publish import Publisher
from gen_resources import ROOT, DEFAULT_SOURCE


class NoSources(RuntimeError):
    pass


def snapshot(root: Path, extensions: tuple[str, ...]):
    def on_error(error):
        raise error  # An inaccessible subtree must not look like a deletion.

    files = {}
    for folder, dirs, names in os.walk(root, onerror=on_error):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            if name.startswith(".") or name.lower() == "agents.md" or not name.lower().endswith(extensions):
                continue
            path = Path(folder) / name
            stat = path.stat()
            files[str(path)] = (stat.st_mtime_ns, stat.st_size)
    return files


def generate(log=None):
    # pythonw has no console streams. Hide the CLI interpreter and capture its output.
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    result = subprocess.run(
        [str(python), "-X", "utf8", "-B", "gen_resources.py"], cwd=ROOT,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace", timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines = result.stdout.strip().splitlines()
    if log:
        for line in lines:
            if line.strip() and not line.startswith("[OK] "):
                log(line)
    if result.returncode:
        if log:
            raise RuntimeError(f"生成失败，退出码 {result.returncode}。请查看上面的生成日志。")
        raise RuntimeError(result.stdout.strip() or "生成失败")
    summary = lines[-1] if lines else "生成完成"
    counts = re.fullmatch(r"\[OK\] (\d+) posts, (\d+) updated files, (\d+) retired posts", summary)
    if counts:
        total, changed, retired = counts.groups()
        return f"共 {total} 篇，更新 {changed} 个文件，移除 {retired} 篇"
    return summary


class Monitor:
    """A single worker owns the timers. The UI can revoke publishing immediately."""

    def __init__(self, emit, source=DEFAULT_SOURCE, root=ROOT, build=generate):
        self.emit, self.source, self.root, self.build = emit, source, root, build
        self.stop = threading.Event()
        self.request = threading.Event()
        self.publish_now = threading.Event()
        self.session = None
        self.previous = self.due = self.pending = self.problem = None

    def inputs(self):
        files = snapshot(self.source, (".md", ".markdown"))
        if not files:
            raise NoSources("未找到 Markdown 原稿，保留现有网页并暂停发布。")
        return files

    def outputs(self):
        files = snapshot(self.root / "_posts", (".html",))
        index = self.root / "resources.html"
        stat = index.stat()
        files[str(index)] = (stat.st_mtime_ns, stat.st_size)
        return files

    def _current(self, files, outputs):
        try:
            return (not self.stop.is_set() and not self.request.is_set()
                    and self.inputs() == files and self.outputs() == outputs)
        except (OSError, RuntimeError):
            # A missing file during Git staging must revoke approval and trigger rollback.
            return False

    def _publish_once(self):
        # The same worker owns generation and Git, including any pending countdown.
        self.pending = self.due = None
        self.request.clear()
        self.previous = files = self.inputs()
        self.emit("status", "正在生成最新文章并检查发布范围…")
        self.emit("log", f"HTML 生成完成 · {self.build()}")
        outputs = self.outputs()
        publisher = Publisher(self.root)
        summary = publisher.preview(manual=True)
        if not self._current(files, outputs):
            raise RuntimeError("原稿或生成文件已变化，请重新点击立即发布。")
        if not summary:
            return "没有待发布的文章或本地提交。"

        reply = queue.SimpleQueue()
        self.emit("confirm_once", (summary, reply))
        while not self.stop.is_set():
            try:
                confirmed = reply.get(timeout=0.25)
                break
            except queue.Empty:
                continue
        else:
            return "已停止发布。"
        if not confirmed:
            return "已取消本次发布。"
        if not self._current(files, outputs):
            raise RuntimeError("确认期间文件已变化，请重新点击立即发布。")
        self.emit("status", "正在发布到 origin/main…")
        result = publisher.publish(lambda: self._current(files, outputs), manual=True)
        # Keep an existing automatic session on the newly published HEAD.
        if self.session is not None:
            self.session = (publisher, self.session[1])
        return result

    def poll(self):
        if self.publish_now.is_set():
            self.publish_now.clear()
            try:
                result = self._publish_once()
            except Exception as error:
                self.emit("once_error", str(error))
            else:
                self.emit("once_done", result)
            self.emit("status", "正在监听 Markdown…")
            return
        now = time.monotonic()
        files = self.inputs()
        if files != self.previous:
            initial = self.previous is None
            self.previous, self.pending = files, None
            self.due = now if initial else now + 1.1
            if not initial:
                self.emit("status", "检测到原稿变化，等待保存完成…")
        if self.request.is_set():
            self.request.clear()
            self.due, self.pending = now, None
        if self.due is not None and now >= self.due:
            self.due = None
            session = self.session
            self.emit("status", f"正在生成 HTML · {len(files)} 份原稿")
            summary = self.build()
            if files != self.inputs():
                self.previous = None  # Saved during the build. Discard this publish attempt.
                return
            self.emit("log", f"HTML 生成完成 · {summary}")
            if session and self.session is session:
                self.pending = (session, time.monotonic() + session[1], self.outputs())
            else:
                self.emit("status", f"正在监听 · {len(files)} 份原稿")
            return

        if self.pending is None:
            return
        session, deadline, outputs = self.pending
        if self.session is not session:
            self.pending = None
            self.emit("status", f"正在监听 · {len(files)} 份原稿")
            return
        if now < deadline:
            self.emit("status", f"待发布 · {int(deadline - now) + 1} 秒后检查并推送")
            return

        self.pending = None

        def allowed():
            return self.session is session and not self.publish_now.is_set() and self._current(files, outputs)

        if not allowed():
            self.request.set()
            return
        self.emit("status", "正在检查并发布到 GitHub…")
        try:
            self.emit("log", session[0].publish(allowed))
        except Exception as error:
            if self.session is session:
                self.session = None
                self.emit("paused", str(error))
        self.emit("status", f"正在监听 · {len(files)} 份原稿")

    def run(self):
        while not self.stop.is_set():
            try:
                self.poll()
                self.problem = None
            except Exception as error:
                self.pending = self.due = None
                # Keep a failed conversion idle until a new save or a manual retry.
                if isinstance(error, (OSError, NoSources)):
                    self.previous = None
                if self.problem != str(error):
                    self.problem = str(error)
                    self.emit("log", f"未发布 · {error}")
                    self.emit("status", "生成暂停 · 请检查日志或重新生成")
            self.stop.wait(0.55)
