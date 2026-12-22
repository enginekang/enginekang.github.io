"""Prepare one self-contained browser demo, independent of the article monitor."""

from dataclasses import dataclass
from html import unescape
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

from blog_publish import Publisher


def capture(source: Path, delay: float):
    """Run only the selected HTML in a fresh browser context, without a file server."""
    try:
        from playwright.sync_api import sync_playwright, Error, TimeoutError
    except ImportError as error:
        raise RuntimeError("请执行 python -m pip install playwright 后重试。") from error

    if source.suffix.lower() not in {".html", ".htm"}:
        raise ValueError("请选择单文件 HTML。")
    content = source.read_bytes()
    if not content.strip() or content.removeprefix(b"\xef\xbb\xbf").startswith(b"---"):
        raise ValueError("请选择非空的独立网页，不能包含 Jekyll 文件头。")
    url = "https://preview.invalid/games/demo.html"
    with sync_playwright() as api:
        for channel in ("chrome", "msedge"):
            try:
                browser = api.chromium.launch(channel=channel, chromium_sandbox=True)
                break
            except Error as error:
                if channel == "msedge":
                    raise RuntimeError("无法启动浏览器，请检查本机 Chrome 或 Edge。") from error
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 675},
                                    accept_downloads=False, service_workers="block")
            page.set_default_timeout(20000)
            page.route("**/*", lambda route: route.fulfill(body=content, content_type="text/html")
                       if route.request.url == url else route.abort())
            page.goto(url)
            engine = page.locator("#engine-config").count() > 0
            if engine:
                page.locator("#notice").wait_for(state="hidden")
            page.wait_for_timeout(delay * 1000)
            style = "#controls, #tips { visibility: hidden !important }" if engine else None
            return content, page.title().strip(), page.screenshot(type="png", style=style)
        except TimeoutError as error:
            raise RuntimeError("等待演示画面超时，请检查 HTML 是否包含运行所需的资源。") from error
        finally:
            browser.close()


def check_slug(slug):
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", slug)
            or re.fullmatch(r"index|con|prn|aux|nul|com[1-9]|lpt[1-9]", slug, re.I)):
        raise ValueError("文件名请用英文字母或数字开头，可包含 - 和 _，不能使用 index 或系统保留名。")


def metadata(root, slug):
    check_slug(slug)
    data = root / "_data"
    current = data / "demos" / f"{slug}.json"
    if current.exists():
        return json.loads(current.read_text(encoding="utf-8"))
    legacy = data / "games.yml"
    if legacy.exists():
        try:
            import yaml
        except ImportError as error:
            raise RuntimeError("请执行 python -m pip install PyYAML 后重试。") from error
        return (yaml.safe_load(legacy.read_text(encoding="utf-8")) or {}).get(slug + ".html", {})
    return {}


def _replace(path, content):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".demo-", delete=False) as tmp:
        name = Path(tmp.name)
    try:
        name.write_bytes(content)
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


@dataclass(frozen=True)
class Demo:
    slug: str
    title: str
    description: str
    html: bytes
    cover: bytes

    def __post_init__(self):
        check_slug(self.slug)
        if not self.title.strip() or not self.description.strip():
            raise ValueError("请填写标题和介绍。")

    def files(self):
        image = f"games/{self.slug}.png"
        info = {"title": self.title, "description": self.description, "cover": "/" + image}
        return {
            f"games/{self.slug}.html": self.html,
            image: self.cover,
            f"_data/demos/{self.slug}.json": (json.dumps(info, ensure_ascii=False, indent=2) + "\n").encode(),
        }

    def changes(self, root):
        changes = {}
        for name, data in self.files().items():
            path = root / name
            if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
                raise ValueError(f"目标不是仓库内的普通文件：{name}")
            previous = path.read_bytes() if path.exists() else None
            if previous != data:
                changes[name] = previous
        return changes

    def save(self, root, changes):
        if self.changes(root) != changes:
            raise RuntimeError("目标文件已被修改，请重新检查。")
        files = self.files()
        written = []
        try:
            for name in changes:
                _replace(root / name, files[name])
                written.append(name)
        except OSError:
            for name in reversed(written):
                if changes[name] is None:
                    (root / name).unlink()
                else:
                    _replace(root / name, changes[name])
            raise

    def wait_for_preview(self, base):
        # Jekyll rebuilds asynchronously. Don't open the previous revision.
        url = base.rstrip("/") + "/games/"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urlopen(url, timeout=3) as response:
                    index = response.read().decode("utf-8")
                entry = unescape(index.partition(f'id="demo-{self.slug}"')[2].partition("</a>")[0])
                if (self.title in entry and self.description in entry and f"/games/{self.slug}.png" in entry):
                    with urlopen(url + self.slug + ".png", timeout=3) as response:
                        ready = response.read() == self.cover
                    if ready:
                        with urlopen(url + self.slug + ".html", timeout=3) as response:
                            if response.read() == self.html:
                                return url + "#demo-" + self.slug
            except (URLError, OSError):
                pass  # The server can still be starting.
            time.sleep(0.5)
        raise RuntimeError("已保存到本地，但预览尚未更新。请检查博客管理中的 Jekyll 日志。")


class DemoPublisher(Publisher):
    unchanged = "演示没有变化，跳过提交和推送。"

    def __init__(self, root, demo):
        super().__init__(root)
        self.demo = demo
        self.message = f"feat(games): 发布 EngineInfra 演示 {demo.slug}"

    def _changes(self):
        if self.demo.changes(self.root):
            raise RuntimeError("演示文件已变化，请重新保存并确认。")
        files = self.demo.files()
        return [name for _, name in self._status() if name in files], []

    def publish(self, allowed):
        return super().publish(lambda: allowed() and not self.demo.changes(self.root))
