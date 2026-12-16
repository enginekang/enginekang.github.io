"""Manage the Jekyll preview without taking ownership of an existing server."""

import argparse
import http.client
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import threading


class Preview:
    def __init__(self, root: Path, args: list[str]):
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
        parser.add_argument("-P", "--port", type=int, default=4000)
        parser.add_argument("-H", "--host", default="127.0.0.1")
        parser.add_argument("-B", "--detach", action="store_true")
        try:
            options, _ = parser.parse_known_args(args)
        except argparse.ArgumentError as error:
            raise RuntimeError(f"预览参数有误，{error}") from error
        if not 1 <= options.port <= 65535:
            raise RuntimeError("预览端口必须在 1 到 65535 之间")
        if options.detach:
            raise RuntimeError("请移除 --detach，让启动器管理预览进程")
        self.root, self.args = root, args
        self.host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(options.host, options.host)
        self.port = options.port
        host = f"[{self.host}]" if ":" in self.host else self.host
        self.url = f"http://{host}:{self.port}/"
        self.process = None
        self.reader = None
        self.external = False

    def _listening(self):
        try:
            with socket.create_connection((self.host, self.port), timeout=0.1):
                return True
        except OSError:
            return False

    def _same_blog(self):
        config = (self.root / "_config.yml").read_text(encoding="utf-8-sig")
        title = next((line[6:].strip().strip("'\"") for line in config.splitlines()
                      if line.startswith("title:")), "")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=0.6)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            return bool(title) and response.status == 200 and title.encode() in response.read(8192)
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    @staticmethod
    def _read_logs(process, log):
        # Drain both output streams off Tk's main thread, even during a full rebuild.
        with process.stdout as stream:
            for line in stream:
                if line.strip():
                    log(line.rstrip())
        log(f"预览服务已退出，退出码 {process.wait()}。")

    def start(self, log=None) -> str:
        if self.process is not None and self.process.poll() is None:
            return f"Jekyll 预览{self.status()} {self.url}"
        self.external = False
        if self._listening():
            if not self._same_blog():
                raise RuntimeError(f"端口 {self.port} 已被占用，请用 --port 指定其他端口")
            self.external = True
            return f"沿用已运行的博客预览 {self.url}，该服务的日志仍在原启动窗口。"
        bundle = shutil.which("bundle")
        if not bundle:
            raise RuntimeError("找不到 bundle，请检查 Ruby 和 Bundler 的 PATH 设置")
        self.process = subprocess.Popen(
            [bundle, "exec", "jekyll", "serve", *self.args], cwd=self.root,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        self.reader = threading.Thread(target=self._read_logs, args=(self.process, log or print),
                                       name="jekyll-logs", daemon=True)
        self.reader.start()
        return f"正在启动 Jekyll 预览 {self.url}"

    def status(self) -> str:
        if self.external:
            return "已连接已有预览" if self._listening() else "已有预览已停止"
        if self.process is None:
            return "未启动"
        code = self.process.poll()
        if code is not None:
            return f"已退出（{code}），请查看运行日志"
        return "运行中" if self._listening() else "启动中"

    def close(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            if os.name == "nt":
                # bundle.bat may own a cmd.exe -> ruby.exe process tree.
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
            else:
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("等待本次 Jekyll 预览退出超时") from error
        finally:
            if self.reader:
                self.reader.join(timeout=1)
