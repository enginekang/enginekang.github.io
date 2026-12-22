"""Local preview and opt-in publication controls for luancher.bat."""

import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
import webbrowser

from blog_analytics_ui import AnalyticsTab
from blog_games_ui import DemoTab
from blog_preview import Preview
from blog_publish import Publisher
from blog_watch import Monitor, generate
from gen_resources import DEFAULT_SOURCE, ROOT


SETTINGS = ROOT / ".blog-launcher.json"
BLOG_URL = "https://enginekang.github.io/"
REPO_URL = "https://github.com/enginekang/enginekang.github.io"
FONT = "Microsoft YaHei UI"


def delay_setting():
    try:
        seconds = int(json.loads(SETTINGS.read_text(encoding="utf-8"))["delay"])
        if 5 <= seconds <= 3600:
            return seconds
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return 30


class Launcher:
    def __init__(self, window, preview):
        self.window, self.preview = window, preview
        self.events = queue.SimpleQueue()
        self.monitor = Monitor(self.emit, build=lambda: generate(lambda line: self.emit("生成", line)))
        self.worker = threading.Thread(target=self.monitor.run, name="blog-watch")
        window.title("引擎笔记 · 博客助手")
        self.site_icon = None
        try:
            # The site's favicon.ico contains a 32px PNG. Tk detects it by content.
            icon = tk.PhotoImage(master=window, file=str(ROOT / "img" / "favicon.ico"))
            self.site_icon = icon.subsample(2, 2)
            window.iconphoto(False, self.site_icon, icon)
        except tk.TclError:
            pass  # The launcher still works in a checkout without the site images.
        window.option_add("*Font", (FONT, 10))
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)

        top = tk.Frame(window, bg="#17364c", padx=22, pady=15)
        top.grid(sticky="ew")
        tk.Label(top, text="引擎笔记", bg="#17364c", fg="white",
                 font=(FONT, 16, "bold")).pack(side="left")
        self.service = tk.StringVar(value="正在启动预览")
        tk.Label(top, textvariable=self.service, fg="#bbede3", bg="#17364c").pack(side="right")

        self.tabs = ttk.Notebook(window)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        panel = ttk.Frame(self.tabs, padding=(22, 16))
        self.tabs.add(panel, text="  博客管理  ")
        self.demos = DemoTab(self.tabs, ROOT, preview, self.emit, self.lock_demo_publish)
        self.tabs.add(self.demos, text=f"  {self.demos.label}  ")
        self.analytics = AnalyticsTab(self.tabs, self.emit)
        self.tabs.add(self.analytics, text="  访问统计  ")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(7, weight=1)
        self.state = tk.StringVar(value="正在扫描 Markdown…")
        ttk.Label(panel, textvariable=self.state, font=(FONT, 12, "bold")).grid(sticky="w")
        ttk.Label(panel, text=str(DEFAULT_SOURCE), foreground="#536779").grid(sticky="w", pady=(3, 12))
        actions = ttk.Frame(panel)
        actions.grid(sticky="ew")
        ttk.Button(actions, text="打开预览", command=lambda: webbrowser.open(preview.url)).pack(side="left")
        ttk.Button(actions, text="打开 GitHub.io", image=self.site_icon, compound="left",
                   command=lambda: webbrowser.open(BLOG_URL)).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="打开 GitHub 仓库",
                   command=lambda: webbrowser.open(REPO_URL)).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="打开原稿目录", command=self.open_source).pack(side="left", padx=(8, 0))
        self.rebuild = ttk.Button(actions, text="重新生成 HTML", command=self.monitor.request.set)
        self.rebuild.pack(side="left", padx=8)
        ttk.Label(actions, text=preview.url, foreground="#536779").pack(side="right")
        ttk.Separator(panel).grid(sticky="ew", pady=15)

        row = ttk.Frame(panel)
        row.grid(sticky="ew")
        self.publishing_once = False
        self.publish_button = ttk.Button(row, text="立即发布…", command=self.publish_now)
        self.publish_button.pack(side="left", padx=(0, 16))
        self.enabled = tk.BooleanVar(value=False)
        self.toggle = ttk.Checkbutton(row, text="自动提交并推送到 origin/main",
                                      variable=self.enabled, command=self.toggle_publish)
        self.toggle.pack(side="left")
        ttk.Label(row, text="秒后发布").pack(side="right")
        self.delay = ttk.Spinbox(row, from_=5, to=3600, increment=5, width=5)
        self.delay.set(delay_setting())
        self.delay.pack(side="right", padx=6)
        ttk.Label(row, text="生成后").pack(side="right")
        ttk.Label(panel, text="立即发布只执行一次。自动发布仅本次开启，保存后重新计时，取消勾选可停止倒计时。",
                  foreground="#536779").grid(sticky="w", pady=(6, 14))
        toolbar = ttk.Frame(panel)
        toolbar.grid(sticky="ew")
        ttk.Label(toolbar, text="运行日志", font=(FONT, 10, "bold")).pack(side="left")
        ttk.Button(toolbar, text="清空", width=6, command=self.clear_log).pack(side="right")
        ttk.Button(toolbar, text="复制日志", width=9, command=self.copy_log).pack(side="right", padx=6)
        self.log = ScrolledText(panel, width=82, height=15, bg="#ffffff", fg="#17364c",
                                relief="flat", wrap="word", padx=10, pady=8, state="disabled")
        self.log.grid(sticky="nsew", pady=(6, 0))
        self.log.tag_configure("time", foreground="#657689")
        self.log.tag_configure("Jekyll", foreground="#175cab")
        self.log.tag_configure("生成", foreground="#0c7165")
        self.log.tag_configure("错误", foreground="#b12e2c")
        window.report_callback_exception = lambda _, error, tb: self.record(str(error), "错误")
        window.update_idletasks()
        window.minsize(window.winfo_reqwidth(), window.winfo_reqheight())

    def emit(self, kind, text):
        self.events.put((kind, text))

    def open_source(self):
        if not DEFAULT_SOURCE.is_dir():
            self.record(f"找不到原稿目录 {DEFAULT_SOURCE}", "错误")
        elif os.name == "nt":
            os.startfile(DEFAULT_SOURCE)
        else:
            webbrowser.open(DEFAULT_SOURCE.as_uri())

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def copy_log(self):
        self.window.clipboard_clear()
        self.window.clipboard_append(self.log.get("1.0", "end-1c"))

    def record(self, text, source="助手"):
        text = re.sub(r"\x1b\[[0-9;]*m", "", text)
        follow = self.log.yview()[1] >= 0.999
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S  "), "time")
        self.log.insert("end", f"[{source}]  ", source)
        self.log.insert("end", f"{text}\n")
        if int(self.log.index("end-1c").split(".")[0]) > 2000:
            self.log.delete("1.0", "201.0")
        if follow:
            self.log.see("end")
        self.log.configure(state="disabled")

    def lock_publish_controls(self, busy):
        state = "disabled" if busy else "normal"
        self.toggle.configure(state=state)
        self.publish_button.configure(state=state)

    def lock_demo_publish(self, acquire):
        if acquire and (self.enabled.get() or self.toggle.instate(["disabled"])):
            return False
        self.lock_publish_controls(acquire)
        return True

    def publish_now(self):
        self.publishing_once = True
        self.lock_publish_controls(True)
        self.publish_button.configure(text="发布中…")
        self.rebuild.configure(state="disabled")
        self.record("正在生成文章并检查本次发布范围…")
        self.monitor.publish_now.set()

    def confirm_once(self, summary, reply):
        note = ("\n本次操作已替代倒计时，后续保存仍会自动发布。" if self.enabled.get() else "")
        prompt = (f"{summary}\n\n仅提交生成的文章 HTML、首页和旧原稿删除记录。{note}"
                  "\n确认后立即推送到 origin/main，是否继续？")
        confirmed = False
        try:
            confirmed = messagebox.askyesno("确认立即发布", prompt, default="no", parent=self.window)
        finally:
            reply.put(confirmed)

    def toggle_publish(self):
        if not self.enabled.get():
            self.monitor.session = None
            self.delay.configure(state="normal")
            self.record("自动发布已关闭，继续监听并生成 HTML。")
            return
        self.enabled.set(False)
        try:
            seconds = int(self.delay.get())
            if not 5 <= seconds <= 3600:
                raise ValueError
        except ValueError:
            messagebox.showwarning("发布延迟", "请输入 5 到 3600 之间的整数秒数。", parent=self.window)
            return
        self.lock_publish_controls(True)
        self.delay.configure(state="disabled")
        self.record("正在检查待发布文件和本地提交…")
        threading.Thread(target=self.preview_publish, args=(seconds,), daemon=True).start()

    def preview_publish(self, seconds):
        publisher = Publisher(ROOT)
        try:
            summary = publisher.preview()
            self.events.put(("preview", (publisher, seconds, summary)))
        except Exception as error:
            self.events.put(("preview_error", str(error)))

    def confirm_publish(self, publisher, seconds, summary):
        prompt = (f"{summary}\n\n开启后立即生成网页，等待 {seconds} 秒后自动发布本次和后续更新。"
                  "\n仅提交文章 HTML、首页和已删除的旧文章原稿。不会提交 Docs 目录。"
                  "\n未标记 published: false 的文章将公开全文。\n\n本次启动期间允许自动发布吗？")
        if not messagebox.askyesno("确认自动发布范围", prompt, default="no", parent=self.window):
            return
        try:
            SETTINGS.write_text(json.dumps({"delay": seconds}) + "\n", encoding="utf-8")
        except OSError as error:
            self.record(f"未能保存延迟设置 · {error}")
        self.enabled.set(True)
        self.delay.configure(state="disabled")
        self.monitor.session = (publisher, seconds)
        self.monitor.request.set()
        self.record(f"本次已开启自动发布 · 等待 {seconds} 秒后检查变更。")

    def refresh(self):
        # Leave time for input and repainting during a burst of Jekyll output.
        for _ in range(100):
            try:
                kind, text = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self.state.set(text)
            elif kind == "analytics":
                self.analytics.receive(*text)
            elif kind == "demo":
                self.demos.receive(*text)
            elif kind in ("Jekyll", "生成"):
                self.record(text, kind)
            elif kind == "confirm_once":
                self.confirm_once(*text)
            elif kind in ("once_done", "once_error"):
                self.publishing_once = False
                self.lock_publish_controls(False)
                self.publish_button.configure(text="立即发布…")
                self.rebuild.configure(state="normal")
                if kind == "once_error":
                    self.record(f"立即发布失败 · {text}", "错误")
                    messagebox.showerror("立即发布失败", text, parent=self.window)
                else:
                    self.record(text)
            elif kind in ("preview", "preview_error"):
                self.lock_publish_controls(False)
                self.delay.configure(state="normal")
                if kind == "preview":
                    self.confirm_publish(*text)
                else:
                    messagebox.showerror("无法开启自动发布", text, parent=self.window)
            elif kind == "paused":
                self.enabled.set(False)
                self.delay.configure(state="normal")
                self.record(f"已关闭自动发布 · {text}", "错误")
            else:
                self.record(text)
        self.window.after(100, self.refresh)

    def check_preview(self):
        self.service.set("Jekyll  ·  " + self.preview.status())
        self.window.after(2000, self.check_preview)

    def start(self):
        try:
            self.record(self.preview.start(lambda line: self.emit("Jekyll", line)))
        except (RuntimeError, OSError) as error:
            self.record(f"预览启动失败 · {error}", "错误")
        self.record("监听已启动，保存 Markdown 后会自动生成 HTML。自动发布默认关闭。")
        self.worker.start()
        if self.analytics.site:
            self.analytics.request()
        self.check_preview()
        self.refresh()

    def close(self):
        if self.publishing_once:
            messagebox.showinfo("立即发布", "正在处理本次发布，请稍后关闭。", parent=self.window)
            return
        if self.demos.busy or self.demos.publishing:
            messagebox.showinfo(self.demos.label, "正在处理演示，请稍后关闭。", parent=self.window)
            return
        self.monitor.session = None
        self.monitor.stop.set()
        self.window.destroy()


def main():
    os.chdir(ROOT)
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EngineKang.BlogLauncher")
    window = tk.Tk()
    window.withdraw()
    with (ROOT / ".blog-launcher.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                messagebox.showinfo("博客助手", "已有博客助手在运行，请使用已打开的窗口。", parent=window)
                return
        preview = Preview(ROOT, sys.argv[1:])
        app = Launcher(window, preview)
        try:
            app.start()
            window.deiconify()
            window.mainloop()
        finally:
            app.monitor.stop.set()
            preview.close()
            if app.worker.is_alive():
                app.worker.join()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        messagebox.showerror("博客助手", str(error))
