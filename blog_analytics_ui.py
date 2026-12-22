"""Tk controls for the blog's Cloudflare report."""

import os
import threading
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

import blog_analytics as stats


INK = "#17364c"
MUTED = "#526b7b"
TEAL = "#08766c"
FONT = "Microsoft YaHei UI"
TOKEN_URL = (stats.DASHBOARD + "/?to=/:account/api-tokens&permissionGroupKeys="
             "%5B%7B%22key%22%3A%22account_analytics%22%2C%22type%22%3A%22read%22%7D%5D"
             "&name=EngineKang%20Blog%20Analytics")
INTERVAL_MS = 5 * 60 * 1000


def fetch(emit, site, period, bots, token):
    # Only the main thread touches Tk. Credentials never enter the event queue.
    try:
        report = stats.refresh(site, period, bots, token)
    except stats.AnalyticsError as error:
        emit("analytics", (None, None, {}, str(error)))
        return
    except OSError:
        emit("analytics", (None, None, {}, "请检查本机凭据管理器和应用数据目录权限。"))
        return
    try:
        catalog = stats.articles()
        warning = ""
    except (OSError, ValueError, KeyError, TypeError, SystemExit):
        catalog, warning = {}, "本地索引不可用，仅显示网址。"
    emit("analytics", (site, report, catalog, warning))


class AnalyticsTab(ttk.Frame):
    def __init__(self, parent, emit):
        super().__init__(parent, padding=(18, 14))
        self.emit = emit
        self.busy = False
        self.timer = self.dialog = None
        self.rows, self.trend = [], []
        self.last_filter = None
        self.sort_by, self.reverse = "views", True
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        toolbar = ttk.Frame(self)
        toolbar.grid(sticky="ew")
        self.period = ttk.Combobox(toolbar, values=stats.PERIODS, width=12, state="readonly")
        self.period.current(0)
        self.period.pack(side="left")
        self.period.bind("<<ComboboxSelected>>", lambda _: self.request())
        self.exclude = tk.BooleanVar(value=True)
        self.bots = ttk.Checkbutton(toolbar, text="排除机器人", variable=self.exclude, command=self.request)
        self.bots.pack(side="left", padx=12)
        self.automatic = tk.BooleanVar(value=True)
        ttk.Checkbutton(toolbar, text="每 5 分钟刷新", variable=self.automatic,
                        command=self.schedule).pack(side="left")
        self.setup = ttk.Button(toolbar, text="设置", width=7, command=self.configure_site)
        self.setup.pack(side="right")
        ttk.Button(toolbar, text="Cloudflare 报表", command=self.open_dashboard).pack(side="right", padx=7)
        self.reload = ttk.Button(toolbar, text="刷新", width=7, command=self.request)
        self.reload.pack(side="right")

        strip = tk.Frame(self, bg="white", padx=14, pady=9)
        strip.grid(sticky="ew", pady=(12, 10))
        self.metrics = []
        for name in ("访问次数", "浏览量 PV", "被访文章"):
            block = tk.Frame(strip, bg="white")
            block.pack(side="left", padx=(0, 22))
            tk.Label(block, text=name, bg="white", fg=MUTED, anchor="w").pack(fill="x")
            value = tk.Label(block, text="—", anchor="w", bg="white", fg=INK, font=(FONT, 17, "bold"))
            value.pack(fill="x")
            self.metrics.append(value)
        chart = tk.Frame(strip, bg="white")
        chart.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.legend = tk.Label(chart, text="浏览量趋势", font=(FONT, 9), fg=MUTED, bg="white", anchor="w")
        self.legend.pack(fill="x")
        self.canvas = tk.Canvas(chart, height=62, width=220, highlightthickness=0, bg="white")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", lambda _: self.legend.configure(text="浏览量趋势"))

        actions = ttk.Frame(self)
        actions.grid(sticky="ew", pady=(0, 6))
        ttk.Label(actions, text="页面排行", font=(FONT, 11, "bold"), foreground=INK).pack(side="left")
        ttk.Label(actions, text="点击列名排序，双击打开网页", foreground=MUTED).pack(side="left", padx=12)
        self.buttons = []
        for text, action in [("打开原稿", self.open_source), ("打开网页", self.open_page), ("复制网址", self.copy_url)]:
            button = ttk.Button(actions, text=text, width=9, command=action, state="disabled")
            button.pack(side="right", padx=(7, 0))
            self.buttons.append(button)

        table = ttk.Frame(self)
        table.grid(sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.headings = {"title": "页面", "topic": "分类", "path": "访问路径", "views": "浏览量", "visits": "入口访问"}
        ttk.Style(self).configure("Stats.Treeview", rowheight=29, font=(FONT, 9), foreground=INK)
        self.tree = ttk.Treeview(table, columns=list(self.headings), show="headings",
                                 height=7, selectmode="browse", style="Stats.Treeview")
        self.tree.grid(row=0, column=0, sticky="nsew")
        for key, width in zip(self.headings, (194, 150, 240, 80, 85)):
            numeric = key in ("views", "visits")
            self.tree.column(key, width=width, minwidth=58, stretch=not numeric, anchor="e" if numeric else "w")
            self.tree.heading(key, text=self.headings[key], anchor="e" if numeric else "w",
                              command=lambda name=key: self.sort(name))
        self.tree.tag_configure("stripe", background="#f2f7f9")
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.config(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.selection())
        self.tree.bind("<Double-1>", self.double_click)
        self.tree.bind("<Return>", lambda _: self.open_page())
        self.tree.bind("<Control-c>", lambda _: self.copy_url())
        self.empty = tk.Label(table, text="正在准备报表…", bg="white", fg=MUTED, font=(FONT, 11))
        self.empty.place(relx=0.5, rely=0.55, anchor="center")
        self.sources = ttk.Label(self, foreground=INK, width=1)
        self.sources.grid(sticky="ew", pady=(10, 3))
        self.regions = ttk.Label(self, foreground=INK, width=1)
        self.regions.grid(sticky="ew")
        ttk.Separator(self).grid(sticky="ew", pady=(10, 7))
        self.status = ttk.Label(self, text=stats.HOST, foreground=MUTED, width=1)
        self.status.grid(sticky="ew")

        try:
            self.site = stats.Site.load()
        except (OSError, ValueError):
            self.site = None
            self.status.configure(text="本地站点配置损坏，请重新设置。")
        self.clear("请点击右上角「设置」，连接 Cloudflare 只读报表。")

    def open_dashboard(self):
        url = self.site.dashboard(self.exclude.get()) if self.site else stats.DASHBOARD + "/?to=/:account/web-analytics"
        webbrowser.open(url)

    def configure_site(self):
        dlg = self.dialog = tk.Toplevel(self)
        dlg.title("访问统计设置")
        dlg.transient(self.winfo_toplevel())
        dlg.resizable(False, False)
        box = ttk.Frame(dlg, padding=20)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=stats.HOST, font=(FONT, 12, "bold"), foreground=INK).pack(anchor="w")
        ttk.Label(box, text="Cloudflare 报表网址或账户 ID").pack(anchor="w", pady=(14, 4))
        url = ttk.Entry(box, width=61)
        url.pack(fill="x")
        if self.site:
            url.insert(0, self.site.dashboard())
        ttk.Label(box, text="只读 API 令牌").pack(anchor="w", pady=(14, 4))
        secret = ttk.Entry(box, show="●", exportselection=False)
        secret.pack(fill="x")
        self.hint = ttk.Label(box, foreground=MUTED, wraplength=480, justify="left",
                              text="只需 Account Analytics → Read 权限。验证通过后保存在本机 Windows 凭据管理器中。")
        self.hint.pack(anchor="w", pady=(8, 18))
        row = ttk.Frame(box)
        row.pack(fill="x")

        def cancel():
            if not self.busy:
                self.dialog = None
                dlg.destroy()
                self.schedule()

        def connect():
            if self.busy:
                return
            try:
                site = stats.Site.parse(url.get())
            except ValueError:
                self.hint.configure(text="请填写有效的 Web Analytics 报表网址或账户 ID。", foreground="#aa372b")
                return
            token = secret.get().strip()
            if not token:
                self.hint.configure(text="请填写新的 API 令牌。", foreground="#aa372b")
                return
            self.hint.configure(text="正在验证读取权限…", foreground=TEAL)
            self.apply.state(["disabled"])
            secret.delete(0, "end")
            self.request(site, token)

        ttk.Button(row, text="创建只读令牌", command=lambda: webbrowser.open(TOKEN_URL)).pack(side="left")
        self.apply = ttk.Button(row, text="验证并保存", command=connect)
        self.apply.pack(side="right")
        ttk.Button(row, text="取消", command=cancel).pack(side="right", padx=8)
        dlg.protocol("WM_DELETE_WINDOW", cancel)
        dlg.bind("<Escape>", lambda _: cancel())
        dlg.bind("<Return>", lambda _: connect())
        dlg.grab_set()
        (secret if self.site else url).focus_set()

    def schedule(self):
        if self.timer:
            self.after_cancel(self.timer)
            self.timer = None
        if self.automatic.get() and self.site:
            self.timer = self.after(INTERVAL_MS, self.request)

    def request(self, site=None, token=""):
        if self.busy or (self.dialog and not token):
            return
        site = site or self.site
        if not site:
            self.configure_site()
            return
        self.busy = True
        for control in (self.period, self.bots, self.setup, self.reload):
            control.state(["disabled"])
        if not token and self.last_filter != (self.period.get(), self.exclude.get()):
            self.clear("正在读取 Cloudflare 数据…")
        self.status.configure(text="正在连接 Cloudflare…", foreground=MUTED)
        threading.Thread(target=fetch, args=(self.emit, site, self.period.get(), self.exclude.get(), token),
                         daemon=True, name="blog-analytics").start()

    def receive(self, site, report, catalog, warning):
        self.busy = False
        for control in (self.period, self.bots, self.setup, self.reload):
            control.state(["!disabled"])
        if self.dialog:
            if report is None:
                self.hint.configure(text=warning, foreground="#aa372b")
                self.apply.state(["!disabled"])
                self.status.configure(text="未修改统计设置。", foreground=MUTED)
                return
            self.dialog.destroy()
            self.dialog = None
        if report is None:
            self.clear(warning)
            self.status.configure(text=f"{stats.HOST}    ·    可在「设置」中连接或更换令牌。", foreground=MUTED)
        else:
            self.site = site
            self.last_filter = self.period.get(), self.exclude.get()
            data, stamp, notice = report
            self.display(data, catalog)
            info = f"{stats.HOST}    ·    北京时间 {stamp} 更新    ·    直接打开或从站外进入计为一次访问"
            if notice:
                info = f"{notice}    ·    {stamp} 的数据"
            self.status.configure(text=info + ("    ·    " + warning if warning else ""),
                                  foreground="#a04a10" if notice or warning else MUTED)
        self.schedule()

    def clear(self, message):
        self.rows = []
        self.trend = []
        self.draw()
        for value in self.metrics:
            value.config(text="—")
        self.tree.delete(*self.tree.get_children())
        self.selection()
        self.sources.configure(text="访问来源    —")
        self.regions.configure(text="访客地区    —")
        self.empty.configure(text=message)
        self.empty.place(relx=0.5, rely=0.55, anchor="center")

    def display(self, data, catalog):
        self.rows = []
        titles = set()
        for path, views, visits in data["pages"]:
            key = path.removesuffix("index.html") if path.endswith("/index.html") else path
            if key not in catalog and key + "/" in catalog:
                key += "/"
            article = catalog.get(key)
            if article and key != "/":
                titles.add(key)
            if not article:
                article = stats.Article("其他页面", "—")
            self.rows.append((article.title, article.topic, path, views, visits, article.source))
        values = (data["visits"], data["views"], len(titles) if catalog else None)
        for item, count in zip(self.metrics, values):
            item.configure(text=f"{count:,}" if count is not None else "—")
        self.trend = data["trend"]
        self.draw()
        self.sort()
        if self.rows:
            self.empty.place_forget()
        else:
            self.empty.configure(text="这段时间内没有符合条件的浏览记录。")
            self.empty.place(relx=0.5, rely=0.55, anchor="center")
        for field, name, key in [(self.sources, "访问来源", "sources"), (self.regions, "访客地区", "regions")]:
            names = {stats.HOST: "站内跳转"} if key == "sources" else {"CN": "中国"}
            items = [f"{names.get(label, label[:30])}  {value:,}" for label, value in data[key]]
            field.configure(text=f"{name}（PV）   " + ("      ·      ".join(items) or "—"))

    def draw(self):
        canvas = self.canvas
        canvas.delete("all")
        self.legend.configure(text="浏览量趋势")
        if not self.trend:
            return
        w, h = canvas.winfo_width(), canvas.winfo_height()
        if w < 20 or h < 20:
            return
        gap = w / len(self.trend)
        peak = max(count for _, count in self.trend)
        base = h - 19
        for i, (_, count) in enumerate(self.trend):
            x = (i + 0.5) * gap
            half = min(16, 0.34 * gap)
            height = max(2, (base - 3) * count / max(1, peak))
            canvas.create_rectangle(x - half, base - height, x + half, base,
                                    fill=TEAL if count else "#d8e5eb", outline="")
        dated = " " in self.trend[0][0]
        ticks = min(len(self.trend), max(2, w // (90 if dated else 78)))
        for t in range(ticks):
            i = round(t * (len(self.trend) - 1) / max(1, ticks - 1))
            label = self.trend[i][0]
            if 0 < t < ticks - 1:
                label = label.split()[-1]
            margin = 38 if dated else 21
            x = min(w - margin, max(margin, (i + 0.5) * gap))
            canvas.create_text(x, h - 9, text=label, font=(FONT, 8), fill=MUTED)

    def hover(self, event):
        if self.trend:
            i = int(event.x * len(self.trend) / self.canvas.winfo_width())
            label, views = self.trend[max(0, min(i, len(self.trend) - 1))]
            self.legend.configure(text=f"{label}    ·    {views:,} 次浏览")

    def sort(self, key=None):
        selected = self.tree.selection()
        previous = self.tree.set(selected[0], "path") if selected else None
        if key:
            self.reverse = not self.reverse if self.sort_by == key else key in ("views", "visits")
            self.sort_by = key
        col = list(self.headings).index(self.sort_by)
        self.tree.delete(*self.tree.get_children())
        self.rows.sort(key=lambda row: row[col], reverse=self.reverse)
        for key, name in self.headings.items():
            suffix = (" ↓" if self.reverse else " ↑") if self.sort_by == key else ""
            self.tree.heading(key, text=name + suffix)
        for i, row in enumerate(self.rows):
            self.tree.insert("", "end", iid=str(i), values=(*row[:3], f"{row[3]:,}", f"{row[4]:,}"),
                             tags=("stripe",) if i % 2 else ())
        if self.rows:
            item = next((str(i) for i, row in enumerate(self.rows) if row[2] == previous), "0")
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.tree.see(item)
        self.selection()

    def selection(self):
        selected = self.tree.selection()
        row = self.rows[int(selected[0])] if selected else None
        for i, button in enumerate(self.buttons):
            enabled = row and (i != 0 or row[-1])
            button.state(["!disabled" if enabled else "disabled"])
        return row

    def double_click(self, event):
        if self.tree.identify_region(event.x, event.y) == "cell" and self.tree.identify_row(event.y):
            self.open_page()

    def open_page(self):
        row = self.selection()
        if row:
            webbrowser.open(stats.page_url(row[2]))

    def copy_url(self):
        row = self.selection()
        if row:
            self.clipboard_clear()
            self.clipboard_append(stats.page_url(row[2]))
            self.status.configure(text="已复制    " + stats.page_url(row[2]), foreground=TEAL)

    def open_source(self):
        row = self.selection()
        if row and row[-1]:
            try:
                if os.name == "nt":
                    os.startfile(row[-1])
                else:
                    webbrowser.open(row[-1].as_uri())
            except OSError:
                messagebox.showerror("打开原稿", "无法打开 Markdown 原稿，请检查文件及其默认应用。", parent=self)
