#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scan blog post directory,
generate resources.html with the reading topics in _data/topics.json
and files as list items.

Usage:
    python gen_resources.py --input DIR --output FILE
    python gen_resources.py -i DIR -o FILE
    python gen_resources.py (uses defaults)
"""

import argparse
import json
import re
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_POSTS_DIR = ROOT / "_posts"
DEFAULT_OUTPUT_FILE = ROOT / "resources.html"

# Jekyll date prefix pattern: YYYY-MM-DD-title.md
DATE_PATTERN = re.compile(r'^(\d{4})-(\d{2})-(\d{2})-(.+)$')


def parse_post_file(filepath: Path, root: Path):
    """Keep titles and source identity. Jekyll resolves the published URL."""
    content = filepath.read_text(encoding="utf-8-sig")
    match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", content, re.DOTALL)
    front_matter = match.group(1) if match else ""

    def field(name):
        value = re.search(rf"^{name}:[ \t]*(.+?)[ \t]*$", front_matter, re.MULTILINE)
        return value.group(1).strip().strip("\"'") if value else ""

    slug = DATE_PATTERN.sub(r"\4", filepath.stem)
    title = field("title") or slug.replace("-", " ")
    source = filepath.relative_to(root).as_posix()
    url = "{% link _posts/" + source + " %}"
    return title, url, field("date"), field("subtitle")


def grouped_posts(root: Path, topics: list):
    """An explicit post overrides its folder. The most specific folder wins."""
    if not root.is_dir():
        raise SystemExit(f"Post directory not found: {root}")
    default, = [topic["id"] for topic in topics if topic.get("default")]
    groups = {topic["id"]: [] for topic in topics}
    overrides = {post: topic["id"] for topic in topics for post in topic.get("posts", [])}
    folders = sorted(
        ((folder, topic["id"]) for topic in topics for folder in topic.get("paths", [])),
        key=lambda rule: len(rule[0]), reverse=True,
    )

    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".md", ".markdown", ".html"):
            continue
        rel = path.relative_to(root).as_posix()
        topic_id = overrides.get(rel)
        if topic_id is None:
            topic_id = next((key for prefix, key in folders if rel.startswith(prefix)), default)
        title, url, date, subtitle = parse_post_file(path, root)
        date_match = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", date or path.name)
        order = tuple(map(int, date_match.groups())) if date_match else (0, 0, 0)
        groups[topic_id].append((order, rel, title, url, subtitle))
    for posts in groups.values():
        posts.sort(key=lambda entry: entry[0], reverse=True)
    return groups


def generate_html(groups: dict, topics: list) -> str:
    lines = [
        "---", "layout: notebook", "section: resources", "title: 文章分类",
        "description: 按技术问题选文章。每篇笔记归入一个主分类，也可以通过标签跨方向查找。",
        "---", "", '<div class="index-layout">',
        '<nav class="topic-menu" aria-label="文章主分类"><h2>浏览方向</h2><ul>',
    ]
    active = [topic for topic in topics if groups[topic["id"]]]
    for topic in active:
        key = escape(topic["id"], quote=True)
        count = len(groups[topic["id"]])
        lines.append(f'<li><a href="#{key}">{escape(topic["title"])} <span class="index-count">{count} 篇</span></a></li>')
    lines += ['</ul></nav>', '<div class="topic-groups">']
    for topic in active:
        key = escape(topic["id"], quote=True)
        title = escape(topic["title"])
        posts = groups[topic["id"]]
        lines += [
            f'<section id="{key}" class="topic-section" aria-labelledby="{key}-heading">',
            f'<h2 id="{key}-heading">{title} <span class="index-count">{len(posts)} 篇</span></h2>',
            f'<p>{escape(topic["summary"])}</p>', '<ul class="index-list">',
        ]
        # Put the same introductory article first on the home page and in its topic.
        lead = topic.get("lead")
        for _, rel, name, url, subtitle in sorted(posts, key=lambda entry: "_posts/" + entry[1] != lead):
            first_read = lead == "_posts/" + rel
            if first_read:
                name = topic["lead_title"]
            badge = '<span class="read-first">推荐先读</span>' if first_read else ""
            detail = f'<small>{escape(subtitle)}</small>' if subtitle and subtitle.casefold() != name.casefold() else ""
            lines.append(f'<li>{badge}<a href="{url}">{escape(name)}</a>{detail}</li>')
        lines += ['</ul>', '</section>']
    lines += ['</div>', '</div>']
    return '\n'.join(lines) + '\n'


def main():
    """Main function with command-line argument support."""
    parser = argparse.ArgumentParser(
        description='Generate resources.html from blog posts directory.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s -i ./_posts -o ./resources.html
  %(prog)s (uses default paths)
        """
    )
    
    parser.add_argument('-i', '--input',
                        help='Input directory containing blog posts',
                        type=Path)
    parser.add_argument('-o', '--output',
                        help='Output HTML file path',
                        type=Path)
    parser.add_argument('--no-defaults', action='store_true',
                        help='Require explicit input/output arguments (disable defaults)')
    
    args = parser.parse_args()
    
    if args.no_defaults and (args.input is None or args.output is None):
        parser.error("--no-defaults requires both --input and --output")
    posts_dir = args.input or DEFAULT_POSTS_DIR
    output_file = args.output or DEFAULT_OUTPUT_FILE

    print(f"Input directory: {posts_dir}")
    print(f"Output file: {output_file}")
    print(f"Scanning: {posts_dir}")
    
    topics = json.loads((ROOT / "_data" / "topics.json").read_text(encoding="utf-8"))
    groups = grouped_posts(posts_dir, topics)
    if not any(groups.values()):
        raise SystemExit("No posts found. Keeping existing index.")
    print(", ".join(f"{topic['title']} {len(groups[topic['id']])}" for topic in topics))
    html_content = generate_html(groups, topics)

    html_bytes = html_content.replace("\n", "\r\n").encode("utf-8")
    if output_file.is_file() and output_file.read_bytes() == html_bytes:
        print(f"[OK] Up to date: {output_file}")
        return
    output_file.write_bytes(html_bytes)

    print(f"\n[OK] Generated: {output_file}")


if __name__ == '__main__':
    main()
