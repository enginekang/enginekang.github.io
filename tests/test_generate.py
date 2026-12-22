"""End-to-end checks using only synthetic posts in two temporary sibling folders."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GenerateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.blog = Path(temp.name) / "blog"
        self.source = Path(temp.name) / "Docs" / "github.io"
        self.posts = self.blog / "_posts"
        self.index = self.blog / "resources.html"
        self.posts.mkdir(parents=True)
        for script in ("gen_resources.py", "convert_posts.rb"):
            shutil.copy2(ROOT / script, self.blog)
        self.write(self.blog / "_config.yml", "permalink: pretty\nmarkdown: kramdown\n")
        self.write(self.blog / "_layouts/post.html", "<article>{{ content }}</article>")
        self.write(self.blog / "_layouts/notebook.html", "{{ content }}")
        topics = [{"id": "main", "title": "专题", "summary": "介绍", "default": True,
                   "lead": "_posts/渲染/2022-01-01-first.html", "lead_title": "入门"}]
        self.write(self.blog / "_data/topics.json", json.dumps(topics, ensure_ascii=False))
        self.first = self.source / "渲染/2022-01-01-first.md"
        self.write(self.first, "---\nlayout: post\ntitle: 第一篇\npermalink: /start/\n---\n**内容**")

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    def generate(self, success=True):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "gen_resources.py"], cwd=self.blog,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        )
        self.assertEqual(result.returncode == 0, success, result.stdout)

    def snapshot(self):
        files = [self.index, *self.posts.rglob("*")]
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in files if p.is_file()}

    def test_render_links_skip_unpublished_and_skip_unchanged_writes(self):
        self.write(self.source / "2022-01-02-second.md",
                   "---\nlayout: post\ntitle: 第二篇\n---\n[参考]({% link _posts/渲染/2022-01-01-first.md %})")
        self.write(self.source / "2022-01-03-secret.md",
                   "---\nlayout: post\ntitle: 草稿\npublished: false\n---\n私密内容")
        self.generate()
        first = (self.posts / "渲染/2022-01-01-first.html").read_text(encoding="utf-8")
        self.assertTrue(first.startswith("---\n"))
        self.assertIn("layout: post", first)
        self.assertIn("/start/", first)
        self.assertIn("<strong>内容</strong>", first)
        self.assertNotIn("<article>", first)
        second = (self.posts / "2022-01-02-second.html").read_text(encoding="utf-8")
        self.assertIn('href="/start/"', second)
        self.assertNotIn("{% link", second)
        index = self.index.read_text(encoding="utf-8")
        self.assertIn("入门", index)
        self.assertIn("2022-01-02-second.html", index)
        self.assertNotIn("草稿", index)
        self.assertFalse((self.posts / "2022-01-03-secret.html").exists())
        self.assertFalse(list(self.posts.rglob("*.md")))
        before = self.snapshot()
        self.generate()
        self.assertEqual(self.snapshot(), before)

    def test_ignore_agent_instructions_but_reject_misnamed_posts(self):
        self.write(self.source / "AGENTS.md", "仓库说明")
        self.write(self.first.parent / "agents.MD", "目录说明")
        self.generate()
        self.assertEqual(list(self.posts.rglob("*.html")), [self.posts / "渲染/2022-01-01-first.html"])
        before = self.snapshot()
        self.write(self.source / "missing-date.md", self.first.read_text(encoding="utf-8"))
        self.generate(success=False)
        self.assertEqual(self.snapshot(), before)

    def test_renamed_deleted_and_unpublished_posts_are_retired(self):
        old = self.source / "2022-01-02-old.md"
        hidden = self.source / "2022-01-03-hide.md"
        self.write(old, "---\nlayout: post\ntitle: 删除\n---\n正文")
        self.write(hidden, "---\nlayout: post\ntitle: 隐藏\n---\n正文")
        self.generate()
        self.assertEqual(len(list(self.posts.rglob("*.html"))), 3)
        old.unlink()
        self.write(hidden, "---\nlayout: post\ntitle: 隐藏\npublished: false\n---\n正文")
        self.first.rename(self.source / "2022-01-01-new.md")
        self.generate()
        self.assertEqual(list(self.posts.rglob("*.html")), [self.posts / "2022-01-01-new.html"])
        self.assertNotRegex(self.index.read_text(encoding="utf-8"), r"-(first|old|hide)\.html")

    def test_failed_generation_preserves_last_good_output(self):
        self.generate()
        before = self.snapshot()
        self.write(self.first, "---\nlayout: post\ntitle: 错误\n---\n{% link _posts/missing.md %}")
        self.generate(success=False)
        self.assertEqual(self.snapshot(), before)
        self.write(self.first, "没有 YAML 头的原稿，不能直接发布")
        self.generate(success=False)
        self.assertEqual(self.snapshot(), before)
        self.first.unlink()
        self.generate(success=False)
        self.assertEqual(self.snapshot(), before)
        self.source.rename(self.source.with_name("offline"))
        self.generate(success=False)
        self.assertEqual(self.snapshot(), before)
