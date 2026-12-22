"""Tk editor for a single demo. Browser capture and Git run off the UI thread."""

from pathlib import Path
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

from blog_games import Demo, DemoPublisher, capture, check_slug, metadata


INK = "#17364c"
MUTED = "#526b7b"
FONT = "Microsoft YaHei UI"


class DemoTab(ttk.Frame):
    label = "自研引擎实验室"

    def __init__(self, parent, root, preview, emit, lock_publish):
        super().__init__(parent, padding=(22, 16))
        self.root, self.preview = root, preview
        self.emit, self.lock_publish = emit, lock_publish
        self.source = self.shot = self.thumbnail = None
        self.busy = self.publishing = False
        self.slug = tk.StringVar()
        self.title = tk.StringVar()
        self.status = tk.StringVar(value="选择单文件 HTML 后，将在本机浏览器中自动截取封面。")
        self.columnconfigure(0, weight=1)

        bar = ttk.Frame(self)
        bar.grid(sticky="ew")
        self.choose = ttk.Button(bar, text="选择 HTML…", command=self.select)
        self.choose.pack(side="left")
        self.filename = ttk.Label(bar, text="尚未选择文件", foreground=MUTED, width=45)
        self.filename.pack(side="left", padx=12, fill="x", expand=True)
        ttk.Button(bar, text="打开本地实验室",
                   command=lambda: webbrowser.open(preview.url + "games/")).pack(side="right")
        ttk.Separator(self).grid(sticky="ew", pady=15)

        body = ttk.Frame(self)
        body.grid(sticky="new")
        body.columnconfigure(1, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nw", padx=(0, 24))
        ttk.Label(left, text="封面预览", font=(FONT, 11, "bold")).pack(anchor="w", pady=(0, 8))
        box = tk.Frame(left, width=400, height=225, bg=INK)
        box.pack()
        box.pack_propagate(False)
        self.image = tk.Label(box, text="等待选择 HTML", fg="white", bg=INK, borderwidth=0)
        self.image.pack(fill="both", expand=True)
        tools = ttk.Frame(left)
        tools.pack(fill="x", pady=10)
        ttk.Label(tools, text="加载后等待").pack(side="left")
        self.delay = ttk.Spinbox(tools, from_=0, to=30, width=4)
        self.delay.set(2)
        self.delay.pack(side="left", padx=6)
        ttk.Label(tools, text="秒截图").pack(side="left")
        self.retry = ttk.Button(tools, text="重新截图", command=self.capture)
        self.retry.pack(side="right")

        form = ttk.Frame(body)
        form.grid(row=0, column=1, sticky="nsew")
        form.columnconfigure(0, weight=1)
        form.rowconfigure(5, weight=1)
        ttk.Label(form, text="发布文件名", font=(FONT, 11, "bold")).grid(sticky="w")
        row = ttk.Frame(form)
        row.grid(sticky="ew", pady=(8, 4))
        ttk.Label(row, text="/games/", foreground=MUTED).pack(side="left")
        self.name = ttk.Entry(row, textvariable=self.slug, width=22)
        self.name.pack(side="left", expand=True, fill="x")
        ttk.Label(row, text=".html", foreground=MUTED).pack(side="left")
        ttk.Label(form, text="标题").grid(sticky="w", pady=(12, 5))
        self.heading = ttk.Entry(form, textvariable=self.title)
        self.heading.grid(sticky="ew")
        ttk.Label(form, text="介绍").grid(sticky="w", pady=(14, 5))
        self.description = tk.Text(form, height=5, width=28, wrap="word", undo=True,
                                   padx=7, pady=6, relief="solid", borderwidth=1)
        self.description.grid(sticky="nsew", pady=(0, 10))

        ttk.Separator(self).grid(sticky="ew", pady=(10, 14))
        self.note = ttk.Label(self, textvariable=self.status, wraplength=740, foreground=INK)
        self.note.grid(sticky="w")
        self.rowconfigure(5, weight=1)
        actions = ttk.Frame(self)
        actions.grid(row=6, sticky="sew", pady=(15, 0))
        ttk.Label(actions, text="预览仅保存到本地。发布前会核对提交和推送范围。", foreground=MUTED).pack(side="left")
        self.publish = ttk.Button(actions, text="发布演示…", command=lambda: self.save(True))
        self.publish.pack(side="right")
        self.local = ttk.Button(actions, text="保存并预览", command=lambda: self.save(False))
        self.local.pack(side="right", padx=8)
        self.controls()

    def controls(self):
        for widget in (self.choose, self.name, self.heading, self.description, self.delay):
            widget.configure(state="disabled" if self.busy else "normal")
        self.retry.configure(state="normal" if self.source and not self.busy else "disabled")
        for widget in (self.local, self.publish):
            widget.configure(state="normal" if self.shot and not self.busy else "disabled")

    def show(self, text, error=False):
        self.status.set(text)
        self.note.configure(foreground="#b12e2c" if error else "#08766c")
        self.emit("log", f"{self.label} · {text}")

    def run(self, text, work, done):
        def task():
            try:
                result = work()
            except Exception as error:
                self.emit("demo", (None, None, str(error)))
            else:
                self.emit("demo", (done, result, None))

        self.busy = True
        self.controls()
        self.show(text)
        threading.Thread(target=task, name="blog-demo", daemon=True).start()

    def receive(self, done, result, error):
        self.busy = False
        try:
            if error is not None:
                if not self.shot:
                    self.image.configure(text="截图失败，请重试")
                self.show(error, True)
            else:
                done(result)
        except Exception as exc:
            self.show(str(exc), True)
        finally:
            if self.publishing and not self.busy:
                self.lock_publish(False)
                self.publishing = False
            self.controls()

    def select(self):
        selected = filedialog.askopenfilename(parent=self, title="选择独立 HTML 演示",
                                             filetypes=[("网页", "*.html *.htm")])
        if not selected:
            return
        self.source = Path(selected)
        self.filename.configure(text=self.source.name)
        slug = re.sub(r"[^a-zA-Z0-9_-]", "-", self.source.stem).strip("-_")
        try:
            check_slug(slug)
        except ValueError:
            slug = ""
        self.slug.set(slug)
        self.title.set("")
        self.description.delete("1.0", "end")
        self.image.configure(image="", text="等待生成封面")
        self.shot = self.thumbnail = None
        self.capture()

    def capture(self):
        try:
            delay = float(self.delay.get())
            if not 0 <= delay <= 30:
                raise ValueError
        except ValueError:
            self.show("请输入 0 到 30 秒的截图等待时间。", True)
            self.controls()
            return
        source = self.source
        self.shot = self.thumbnail = None
        self.image.configure(image="", text="封面生成中…")
        self.run("正在加载演示并生成封面…", lambda: capture(source, delay), self.captured)

    def captured(self, result):
        content, title, image = result
        self.thumbnail = tk.PhotoImage(master=self, data=image).subsample(3)
        self.image.configure(image=self.thumbnail, text="")
        if not self.title.get() and not self.description.get("1.0", "end-1c"):
            current = metadata(self.root, self.slug.get()) if self.slug.get() else {}
            self.title.set(current.get("title") or title or self.source.stem)
            self.description.insert("1.0", current.get("description", ""))
        self.shot = (content, image)
        self.show("封面已生成。填写标题和介绍后即可预览，画面未就绪时可延长等待时间再截图。")

    def save(self, publish):
        try:
            demo = Demo(self.slug.get().strip(), self.title.get().strip(),
                        self.description.get("1.0", "end-1c").strip(), *self.shot)
            changes = demo.changes(self.root)
        except (OSError, ValueError) as error:
            self.show(str(error), True)
            return
        replaced = [path for path, old in changes.items() if old is not None]
        if replaced and not messagebox.askyesno(
                "确认更新本地演示", "以下本地文件将被覆盖，保留旧作品请改用其他文件名。\n\n"
                + "\n".join(replaced) + "\n\n继续保存吗？", parent=self, default="no"):
            return
        if publish:
            if not self.lock_publish(True):
                self.show("请先关闭博客管理中的文章自动发布，等待当前操作结束。", True)
                return
            self.publishing = True

        def prepare():
            demo.save(self.root, changes)
            if not publish:
                return demo.wait_for_preview(self.preview.url)
            publisher = DemoPublisher(self.root, demo)
            return publisher, publisher.preview()

        self.run("正在保存并检查发布范围…" if publish else "正在保存到本地，等待 Jekyll 更新…",
                 prepare, self.confirm if publish else self.open_preview)

    def open_preview(self, url):
        webbrowser.open(url)
        self.show("演示已保存到本地。在 EngineInfra 页面点击「运行演示」即可查看。")

    def confirm(self, result):
        publisher, summary = result
        prompt = (f"《{publisher.demo.title}》已保存到本地。\n\n{summary}\n\n"
                  "本次仅提交选中演示的 HTML、封面和介绍。确认推送到 origin/main 吗？")
        if messagebox.askyesno("确认发布演示", prompt, parent=self, default="no"):
            self.run("正在提交并推送演示…", lambda: publisher.publish(lambda: True), self.show)
        else:
            self.show("已取消发布，本地演示已保留。")
