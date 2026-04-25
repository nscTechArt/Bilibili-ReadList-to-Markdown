#!/usr/bin/env python3
"""
Export Bilibili readlist articles to Markdown.

Primary data source:
  - https://api.bilibili.com/x/article/list/web/articles?id=<rlid>
  - https://api.bilibili.com/x/article/view?id=<cvid>

The script keeps a conservative fallback path that parses article/readlist pages
with BeautifulSoup, and can optionally use Playwright-rendered HTML.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import mimetypes
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag


READLIST_API = "https://api.bilibili.com/x/article/list/web/articles"
ARTICLE_API = "https://api.bilibili.com/x/article/view"
OPUS_DETAIL_API = "https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/detail"
READLIST_URL = "https://www.bilibili.com/read/readlist/rl{rlid}"
ARTICLE_URL = "https://www.bilibili.com/read/cv{cvid}"
RETRYABLE_API_CODES = {-509}
PLACEHOLDER_ARTICLE_BODIES = {
    "请将App客户端升级至最新版本后观看",
}
LOCAL_CV_RE = re.compile(r"^- CV: cv(\d+)\s*$")
LOCAL_SOURCE_RE = re.compile(r"^- 来源: https://www\.bilibili\.com/read/cv(\d+)\s*$")


class ExportError(Exception):
    pass


@dataclass
class ArticleItem:
    cvid: int
    title: str
    publish_time: int | None = None
    summary: str = ""


@dataclass
class ReadlistInfo:
    rlid: int
    title: str
    author: str = ""
    summary: str = ""
    articles_count: int | None = None


@dataclass
class ArticleData:
    cvid: int
    title: str
    author: str
    publish_time: int | None
    markdown: str
    source_url: str


def normalize_url(url: str, base: str = "https://www.bilibili.com") -> str:
    url = html.unescape((url or "").strip())
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return urljoin(base, url)
    return url


def extract_rlid(value: str) -> int:
    value = value.strip()
    match = re.search(r"(?:readlist/rl|rl)(\d+)", value)
    if match:
        return int(match.group(1))
    if value.isdigit():
        return int(value)
    raise ExportError(f"无法从输入中解析 rl ID: {value}")


def safe_filename(name: str, fallback: str = "untitled", max_len: int = 90) -> str:
    name = html.unescape(name or "").strip()
    name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" ._")
    if not name:
        name = fallback
    if len(name) > max_len:
        name = name[:max_len].rstrip(" ._")
    return name


def timestamp_to_text(ts: int | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def markdown_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def collapse_blank_lines(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def is_placeholder_article_body(text: str) -> bool:
    return html.unescape(text or "").strip() in PLACEHOLDER_ARTICLE_BODIES


class BilibiliSession:
    def __init__(
        self,
        cookie: str = "",
        retries: int = 2,
        timeout: int = 20,
        delay: float = 1.0,
    ) -> None:
        self.session = requests.Session()
        self.retries = max(0, retries)
        self.timeout = timeout
        self.delay = max(0.0, delay)
        self.last_request_at = 0.0
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
            }
        )
        if cookie:
            self.session.headers["Cookie"] = cookie.strip()

    def _wait(self) -> None:
        elapsed = time.monotonic() - self.last_request_at
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)

    def request(self, url: str, **kwargs: Any) -> requests.Response:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            self._wait()
            try:
                response = self.session.get(url, timeout=self.timeout, **kwargs)
                self.last_request_at = time.monotonic()
                if response.status_code in {429, 500, 502, 503, 504}:
                    raise requests.HTTPError(
                        f"HTTP {response.status_code}: {url}", response=response
                    )
                response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_error = exc
                if attempt >= self.retries:
                    break
                time.sleep(min(2 ** attempt + self.delay, 8))
        raise ExportError(f"请求失败: {url}; {last_error}") from last_error

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        last_error = ""
        for attempt in range(self.retries + 1):
            response = self.request(url, params=params)
            try:
                payload = response.json()
            except ValueError as exc:
                raise ExportError(f"JSON 解析失败: {response.url}") from exc
            code = payload.get("code")
            if code == 0:
                data = payload.get("data")
                if not isinstance(data, dict):
                    raise ExportError(f"B站接口缺少 data 对象: {response.url}")
                return data

            message = payload.get("message") or payload.get("msg") or "unknown"
            last_error = f"B站接口异常 code={code}, message={message}, url={response.url}"
            if code not in RETRYABLE_API_CODES or attempt >= self.retries:
                break
            time.sleep(min(10.0 * (attempt + 1), 60.0))
        raise ExportError(last_error)


class ImageStore:
    def __init__(self, out_dir: Path, http: BilibiliSession, enabled: bool = True) -> None:
        self.out_dir = out_dir
        self.http = http
        self.enabled = enabled
        self.cache: dict[str, str] = {}
        (self.out_dir / "images").mkdir(parents=True, exist_ok=True)

    def download(self, url: str, cvid: int, alt: str = "") -> str:
        url = normalize_url(url)
        if not url:
            return ""
        if not self.enabled:
            return url
        if url in self.cache:
            return self.cache[url]

        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        parsed = urlparse(url)
        suffix = Path(parsed.path).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
            suffix = ""

        article_dir = self.out_dir / "images" / f"cv{cvid}"
        article_dir.mkdir(parents=True, exist_ok=True)
        target = article_dir / f"{digest}{suffix or '.img'}"

        if not target.exists():
            headers = {"Referer": ARTICLE_URL.format(cvid=cvid)}
            response = self.http.request(url, headers=headers)
            content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
            if target.suffix == ".img":
                guessed = mimetypes.guess_extension(content_type) or ".jpg"
                target = target.with_suffix(".jpg" if guessed == ".jpe" else guessed)
            target.write_bytes(response.content)

        relative = target.relative_to(self.out_dir).as_posix()
        self.cache[url] = relative
        return relative


class MarkdownConverter:
    def __init__(self, images: ImageStore) -> None:
        self.images = images

    def html_to_markdown(self, html_text: str, cvid: int) -> str:
        soup = BeautifulSoup(html_text or "", "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()

        root = (
            soup.select_one(".article-content")
            or soup.select_one("#read-article-holder")
            or soup.select_one(".read-article-holder")
            or soup.body
            or soup
        )
        return collapse_blank_lines(self._node_to_md(root, cvid, 0).strip())

    def opus_to_markdown(self, opus: dict[str, Any], cvid: int) -> str:
        parts: list[str] = []
        ordered_index = 1
        for op in opus.get("ops") or []:
            insert = op.get("insert")
            attr = op.get("attribute") or {}
            if isinstance(insert, str):
                text = self._format_text_insert(insert, attr, ordered_index)
                parts.append(text)
                if attr.get("list") == "ordered" and insert.endswith("\n"):
                    ordered_index += 1
                elif attr.get("list") != "ordered":
                    ordered_index = 1
            elif isinstance(insert, dict):
                parts.append(self._format_rich_insert(insert, cvid))
        return collapse_blank_lines("".join(parts))

    def opus_detail_to_markdown(self, item: dict[str, Any], cvid: int) -> str:
        parts: list[str] = []
        modules = item.get("modules") or []
        for module in modules:
            if not isinstance(module, dict):
                continue
            content = module.get("module_content")
            if not isinstance(content, dict):
                continue
            for paragraph in content.get("paragraphs") or []:
                if isinstance(paragraph, dict):
                    rendered = self._opus_paragraph_to_md(paragraph, cvid).strip()
                    if rendered:
                        parts.append(rendered)
        return collapse_blank_lines("\n\n".join(parts)) if parts else ""

    def json_content_to_markdown(self, value: Any, cvid: int) -> str:
        if isinstance(value, dict) and "ops" in value:
            return self.opus_to_markdown(value, cvid)
        if isinstance(value, dict) and "modules" in value:
            return self.opus_detail_to_markdown(value, cvid)
        if isinstance(value, dict) and isinstance(value.get("item"), dict):
            return self.opus_detail_to_markdown(value["item"], cvid)
        if isinstance(value, list):
            return self.opus_to_markdown({"ops": value}, cvid)
        if isinstance(value, dict):
            for key in ("content", "html", "text"):
                if key in value:
                    return self.content_to_markdown(str(value[key]), cvid)
        return self.content_to_markdown(str(value), cvid)

    def content_to_markdown(self, content: str, cvid: int) -> str:
        content = content or ""
        stripped = content.strip()
        if not stripped:
            return ""
        if is_placeholder_article_body(stripped):
            return ""
        if stripped[0] in "[{":
            try:
                return self.json_content_to_markdown(json.loads(stripped), cvid)
            except json.JSONDecodeError:
                pass
        return self.html_to_markdown(content, cvid)

    def _opus_paragraph_to_md(self, paragraph: dict[str, Any], cvid: int) -> str:
        text = paragraph.get("text")
        if isinstance(text, dict):
            nodes = text.get("nodes") or []
            return "".join(self._opus_node_to_md(node, cvid) for node in nodes if isinstance(node, dict))

        for key in ("image", "pic", "pictures"):
            value = paragraph.get(key)
            if isinstance(value, dict):
                return self._opus_image_to_md(value, cvid)
            if isinstance(value, list):
                return "\n\n".join(
                    self._opus_image_to_md(image, cvid) for image in value if isinstance(image, dict)
                )
        return ""

    def _opus_node_to_md(self, node: dict[str, Any], cvid: int) -> str:
        node_type = str(node.get("type") or "")
        if node_type == "TEXT_NODE_TYPE_WORD":
            word = node.get("word") or {}
            if not isinstance(word, dict):
                return ""
            text = str(word.get("words") or word.get("text") or "")
            return self._apply_opus_word_style(text, word)

        for key in ("emoji", "at", "topic"):
            value = node.get(key)
            if isinstance(value, dict):
                return str(value.get("text") or value.get("orig_text") or "")

        for key in ("image", "pic", "native_image"):
            value = node.get(key)
            if isinstance(value, dict):
                return self._opus_image_to_md(value, cvid)

        text = node.get("text") or node.get("orig_text")
        return str(text) if text else ""

    def _apply_opus_word_style(self, text: str, word: dict[str, Any]) -> str:
        if not text:
            return ""
        style = word.get("style") or {}
        if isinstance(style, dict):
            if style.get("bold"):
                text = f"**{text}**"
            if style.get("italic"):
                text = f"*{text}*"
            if style.get("strike") or style.get("delete"):
                text = f"~~{text}~~"
        link = word.get("jump_url") or word.get("url")
        if link:
            text = f"[{markdown_escape(text)}]({normalize_url(str(link))})"
        return text

    def _opus_image_to_md(self, image: dict[str, Any], cvid: int) -> str:
        url = image.get("url") or image.get("src") or image.get("img_src")
        alt = str(image.get("alt") or image.get("text") or "")
        local = self.images.download(str(url or ""), cvid, alt)
        return f"![{markdown_escape(alt)}]({local})" if local else ""

    def _format_text_insert(self, text: str, attr: dict[str, Any], ordered_index: int) -> str:
        if not text:
            return ""
        lines = text.splitlines(keepends=True)
        out: list[str] = []
        for line in lines:
            newline = "\n" if line.endswith("\n") else ""
            raw = line.rstrip("\n")
            formatted = self._apply_inline(raw, attr)
            if raw:
                if attr.get("header"):
                    level = max(1, min(int(attr.get("header") or 1), 6))
                    formatted = f"{'#' * level} {formatted}"
                elif attr.get("blockquote"):
                    formatted = f"> {formatted}"
                elif attr.get("list") == "bullet":
                    formatted = f"- {formatted}"
                elif attr.get("list") == "ordered":
                    formatted = f"{ordered_index}. {formatted}"
            out.append(formatted + newline)
        return "".join(out)

    def _format_rich_insert(self, insert: dict[str, Any], cvid: int) -> str:
        image = insert.get("native_image")
        if isinstance(image, dict):
            url = image.get("url") or image.get("src")
            alt = image.get("alt") or ""
            local = self.images.download(str(url), cvid, str(alt))
            return f"\n\n![{markdown_escape(str(alt))}]({local})\n\n"

        cut_off = insert.get("cut_off")
        if isinstance(cut_off, dict) and cut_off.get("url"):
            local = self.images.download(str(cut_off.get("url")), cvid, "cut off")
            return f"\n\n![]({local})\n\n"
        if cut_off:
            return "\n\n---\n\n"

        for key, prefix in (
            ("video_card", "https://www.bilibili.com/video/"),
            ("article_card", "https://www.bilibili.com/read/cv"),
            ("live_card", "https://live.bilibili.com/"),
        ):
            card = insert.get(key)
            if isinstance(card, dict):
                text = str(card.get("alt") or card.get("id") or key)
                card_id = str(card.get("id") or "")
                return f"\n\n[{markdown_escape(text)}]({prefix}{card_id})\n\n"

        vote = insert.get("vote_card")
        if isinstance(vote, dict):
            text = str(vote.get("alt") or vote.get("id") or "投票")
            return f"\n\n> {markdown_escape(text)}\n\n"
        return ""

    def _apply_inline(self, text: str, attr: dict[str, Any]) -> str:
        if not text:
            return ""
        result = text
        if attr.get("bold"):
            result = f"**{result}**"
        if attr.get("italic"):
            result = f"*{result}*"
        if attr.get("strike"):
            result = f"~~{result}~~"
        if attr.get("link"):
            result = f"[{markdown_escape(result)}]({normalize_url(str(attr['link']))})"
        return result

    def _node_to_md(self, node: Any, cvid: int, indent: int) -> str:
        if isinstance(node, NavigableString):
            return str(node)
        if not isinstance(node, Tag):
            return ""

        name = node.name.lower()
        if name == "br":
            return "\n"
        if name == "img":
            src = (
                node.get("data-src")
                or node.get("data-origin")
                or node.get("data-original")
                or node.get("src")
            )
            alt = str(node.get("alt") or "")
            local = self.images.download(str(src or ""), cvid, alt)
            return f"\n\n![{markdown_escape(alt)}]({local})\n\n" if local else ""
        if name == "a":
            text = self._children_to_md(node, cvid, indent).strip() or str(node.get("href") or "")
            href = normalize_url(str(node.get("href") or ""))
            return f"[{text}]({href})" if href else text
        if name in {"strong", "b"}:
            return f"**{self._children_to_md(node, cvid, indent).strip()}**"
        if name in {"em", "i"}:
            return f"*{self._children_to_md(node, cvid, indent).strip()}*"
        if name in {"del", "s"}:
            return f"~~{self._children_to_md(node, cvid, indent).strip()}~~"
        if name == "code":
            return f"`{node.get_text(strip=False)}`"
        if name == "pre":
            return f"\n\n```\n{node.get_text(strip=False).strip()}\n```\n\n"
        if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(name[1])
            text = self._children_to_md(node, cvid, indent).strip()
            return f"\n\n{'#' * level} {text}\n\n"
        if name == "blockquote":
            body = self._children_to_md(node, cvid, indent).strip()
            quoted = "\n".join(f"> {line}" if line else ">" for line in body.splitlines())
            return f"\n\n{quoted}\n\n"
        if name in {"ul", "ol"}:
            lines: list[str] = []
            for index, li in enumerate([x for x in node.children if isinstance(x, Tag) and x.name == "li"], 1):
                marker = "-" if name == "ul" else f"{index}."
                text = self._children_to_md(li, cvid, indent + 2).strip()
                text = re.sub(r"\n+", "\n  ", text)
                lines.append(f"{' ' * indent}{marker} {text}")
            return "\n\n" + "\n".join(lines) + "\n\n"
        if name == "table":
            return self._table_to_md(node)
        if name in {"p", "div", "section", "article"}:
            text = self._children_to_md(node, cvid, indent).strip()
            return f"\n\n{text}\n\n" if text else ""

        return self._children_to_md(node, cvid, indent)

    def _children_to_md(self, node: Tag, cvid: int, indent: int) -> str:
        return "".join(self._node_to_md(child, cvid, indent) for child in node.children)

    def _table_to_md(self, table: Tag) -> str:
        rows: list[list[str]] = []
        for tr in table.find_all("tr"):
            cells = [c.get_text(" ", strip=True).replace("|", "\\|") for c in tr.find_all(["th", "td"])]
            if cells:
                rows.append(cells)
        if not rows:
            return ""
        width = max(len(row) for row in rows)
        rows = [row + [""] * (width - len(row)) for row in rows]
        header = rows[0]
        sep = ["---"] * width
        body = rows[1:]
        lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
        lines.extend("| " + " | ".join(row) + " |" for row in body)
        return "\n\n" + "\n".join(lines) + "\n\n"


class ReadlistExporter:
    def __init__(
        self,
        out_dir: Path,
        cookie: str = "",
        delay: float = 1.0,
        retries: int = 2,
        timeout: int = 20,
        images: bool = True,
        page_size: int = 100,
        max_pages: int = 50,
        playwright_fallback: bool = False,
        refresh_existing: bool = False,
    ) -> None:
        self.out_dir = out_dir
        self.http = BilibiliSession(cookie=cookie, retries=retries, timeout=timeout, delay=delay)
        self.image_store = ImageStore(out_dir, self.http, enabled=images)
        self.converter = MarkdownConverter(self.image_store)
        self.page_size = page_size
        self.max_pages = max_pages
        self.playwright_fallback = playwright_fallback
        self.refresh_existing = refresh_existing

    def export(self, source: str) -> None:
        rlid = extract_rlid(source)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        info, articles = self.fetch_readlist(rlid)
        if not articles:
            raise ExportError("未获取到文章列表")

        merged_parts = [self._readlist_header(info)]
        local_articles = {} if self.refresh_existing else self._local_article_index()
        used_names = {path.name for path in local_articles.values()}
        for index, item in enumerate(articles, 1):
            local_path = local_articles.get(item.cvid)
            if local_path:
                print(
                    f"[{index}/{len(articles)}] cv{item.cvid} {item.title} - 跳过已存在: {local_path.name}",
                    file=sys.stderr,
                )
                merged_parts.append(f"\n\n---\n\n{local_path.read_text(encoding='utf-8')}")
                continue

            print(f"[{index}/{len(articles)}] cv{item.cvid} {item.title}", file=sys.stderr)
            article = self.fetch_article(item.cvid, item)
            body = self._article_document(article)
            filename = self._unique_article_name(index, article.title, used_names)
            (self.out_dir / filename).write_text(body, encoding="utf-8")
            merged_parts.append(f"\n\n---\n\n{body}")

        merged_name = f"{safe_filename(info.title, '合集')}.md" if info.title else "合集.md"
        if merged_name in used_names:
            merged_name = "合集.md"
        (self.out_dir / merged_name).write_text(collapse_blank_lines("\n".join(merged_parts)), encoding="utf-8")
        print(f"完成: {self.out_dir}", file=sys.stderr)

    def _local_article_index(self) -> dict[int, Path]:
        if not self.out_dir.exists():
            return {}
        result: dict[int, Path] = {}
        for path in sorted(self.out_dir.glob("*.md")):
            cvid = self._local_article_cvid(path)
            if cvid and cvid not in result:
                result[cvid] = path
        return result

    def _local_article_cvid(self, path: Path) -> int | None:
        cv_id: int | None = None
        source_id: int | None = None
        try:
            with path.open(encoding="utf-8") as file:
                for line_number, line in enumerate(file, 1):
                    if line_number > 12:
                        break
                    cv_match = LOCAL_CV_RE.match(line)
                    if cv_match:
                        cv_id = int(cv_match.group(1))
                        continue
                    source_match = LOCAL_SOURCE_RE.match(line)
                    if source_match:
                        source_id = int(source_match.group(1))
        except OSError:
            return None
        if cv_id and source_id and cv_id == source_id:
            return cv_id
        return None

    def fetch_readlist(self, rlid: int) -> tuple[ReadlistInfo, list[ArticleItem]]:
        collected: list[ArticleItem] = []
        seen: set[int] = set()
        info: ReadlistInfo | None = None
        last_page_ids: set[int] = set()

        try:
            for page in range(1, self.max_pages + 1):
                params = {"id": rlid, "pn": page, "ps": self.page_size, "jsonp": "jsonp"}
                data = self.http.get_json(READLIST_API, params=params)
                if info is None:
                    info = self._readlist_info_from_api(rlid, data)
                raw_articles = data.get("articles") or []
                if not isinstance(raw_articles, list) or not raw_articles:
                    break
                page_items = [self._article_item_from_api(x) for x in raw_articles if isinstance(x, dict)]
                page_ids = {x.cvid for x in page_items}
                if page > 1 and page_ids == last_page_ids:
                    break
                last_page_ids = page_ids
                added = 0
                for item in page_items:
                    if item.cvid not in seen:
                        seen.add(item.cvid)
                        collected.append(item)
                        added += 1
                total = info.articles_count if info else None
                if total and len(collected) >= total:
                    break
                if added == 0:
                    break
                if len(raw_articles) < self.page_size and not total:
                    break
        except ExportError as exc:
            print(f"API 获取文集失败，尝试页面解析: {exc}", file=sys.stderr)

        if not collected:
            fallback_info, fallback_items = self.fetch_readlist_from_page(rlid)
            info = info or fallback_info
            collected = fallback_items
        if info is None:
            info = ReadlistInfo(rlid=rlid, title=f"rl{rlid}")
        return info, collected

    def fetch_article(self, cvid: int, fallback_item: ArticleItem | None = None) -> ArticleData:
        try:
            data = self.http.get_json(ARTICLE_API, params={"id": cvid})
            title = str(data.get("title") or (fallback_item.title if fallback_item else f"cv{cvid}"))
            author = self._author_name(data.get("author"))
            publish_time = self._int_or_none(data.get("publish_time")) or (
                fallback_item.publish_time if fallback_item else None
            )
            markdown = ""
            opus = data.get("opus")
            if isinstance(opus, str) and opus.strip():
                try:
                    opus = json.loads(opus)
                except json.JSONDecodeError:
                    opus = None
            if isinstance(opus, dict) and opus.get("ops"):
                markdown = self.converter.opus_to_markdown(opus, cvid)
            if not markdown.strip():
                markdown = self.converter.content_to_markdown(str(data.get("content") or ""), cvid)
            if not markdown.strip():
                opus_id = self._opus_id_from_article_data(data, opus)
                if opus_id:
                    markdown = self.fetch_opus_detail_markdown(opus_id, cvid)
            if not markdown.strip():
                raise ExportError(f"cv{cvid} API 正文为空")
            return ArticleData(cvid, title, author, publish_time, markdown, ARTICLE_URL.format(cvid=cvid))
        except ExportError as exc:
            print(f"API 获取 cv{cvid} 失败，尝试页面解析: {exc}", file=sys.stderr)
            return self.fetch_article_from_page(cvid, fallback_item)

    def fetch_opus_detail_markdown(self, opus_id: int, cvid: int) -> str:
        data = self.http.get_json(OPUS_DETAIL_API, params={"id": opus_id})
        item = data.get("item")
        if not isinstance(item, dict):
            return ""
        return self.converter.opus_detail_to_markdown(item, cvid)

    def fetch_readlist_from_page(self, rlid: int) -> tuple[ReadlistInfo, list[ArticleItem]]:
        url = READLIST_URL.format(rlid=rlid)
        html_text = self.fetch_html(url)
        soup = BeautifulSoup(html_text, "html.parser")
        title = (soup.find("title").get_text(strip=True) if soup.find("title") else f"rl{rlid}")
        state = self._extract_initial_state(html_text)
        items = self._extract_articles_from_state(state)
        if not items:
            links = soup.find_all("a", href=re.compile(r"/read/cv\d+"))
            for link in links:
                href = str(link.get("href") or "")
                match = re.search(r"cv(\d+)", href)
                if match:
                    text = link.get_text(" ", strip=True) or f"cv{match.group(1)}"
                    items.append(ArticleItem(int(match.group(1)), text))
        items = self._dedupe_items(items)
        return ReadlistInfo(rlid=rlid, title=title), items

    def fetch_article_from_page(self, cvid: int, fallback_item: ArticleItem | None = None) -> ArticleData:
        url = ARTICLE_URL.format(cvid=cvid)
        html_text = self.fetch_html(url)
        soup = BeautifulSoup(html_text, "html.parser")
        state_data = self._extract_article_from_state(self._extract_initial_state(html_text), cvid)
        title_tag = soup.select_one("h1") or soup.find("title")
        if state_data.get("title"):
            title = str(state_data.get("title"))
        elif title_tag:
            title = title_tag.get_text(" ", strip=True)
        else:
            title = fallback_item.title if fallback_item else f"cv{cvid}"
        markdown = ""
        opus = state_data.get("opus")
        if isinstance(opus, str) and opus.strip():
            try:
                opus = json.loads(opus)
            except json.JSONDecodeError:
                opus = None
        if isinstance(opus, dict) and opus.get("ops"):
            markdown = self.converter.opus_to_markdown(opus, cvid)
        if not markdown.strip() and state_data.get("content"):
            markdown = self.converter.content_to_markdown(str(state_data.get("content")), cvid)
        if not markdown.strip():
            markdown = self.converter.html_to_markdown(html_text, cvid)
        if not markdown.strip():
            raise ExportError(f"cv{cvid} 页面正文解析失败")
        return ArticleData(
            cvid=cvid,
            title=title,
            author="",
            publish_time=fallback_item.publish_time if fallback_item else None,
            markdown=markdown,
            source_url=url,
        )

    def fetch_html(self, url: str) -> str:
        if self.playwright_fallback:
            try:
                rendered = self.fetch_html_with_playwright(url)
                if rendered:
                    return rendered
            except Exception as exc:  # noqa: BLE001
                print(f"Playwright 渲染失败，改用 requests: {exc}", file=sys.stderr)
        response = self.http.request(url, headers={"Referer": "https://www.bilibili.com/"})
        response.encoding = response.apparent_encoding or "utf-8"
        return response.text

    def fetch_html_with_playwright(self, url: str) -> str:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ExportError("未安装 Playwright；执行 pip install playwright && playwright install chromium") from exc

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=self.http.session.headers.get("User-Agent"),
                extra_http_headers={
                    "Cookie": self.http.session.headers.get("Cookie", ""),
                    "Referer": "https://www.bilibili.com/",
                },
            )
            page = context.new_page()
            page.goto(url, wait_until="networkidle", timeout=self.http.timeout * 1000)
            content = page.content()
            browser.close()
            return content

    def _readlist_info_from_api(self, rlid: int, data: dict[str, Any]) -> ReadlistInfo:
        raw = data.get("list") or {}
        author = self._author_name(data.get("author"))
        return ReadlistInfo(
            rlid=rlid,
            title=str(raw.get("name") or f"rl{rlid}"),
            author=author,
            summary=str(raw.get("summary") or ""),
            articles_count=self._int_or_none(raw.get("articles_count")),
        )

    def _article_item_from_api(self, raw: dict[str, Any]) -> ArticleItem:
        cvid = self._int_or_none(raw.get("id"))
        if not cvid:
            raise ExportError(f"文章缺少 id: {raw}")
        return ArticleItem(
            cvid=cvid,
            title=str(raw.get("title") or f"cv{cvid}"),
            publish_time=self._int_or_none(raw.get("publish_time")),
            summary=str(raw.get("summary") or ""),
        )

    def _opus_id_from_article_data(self, data: dict[str, Any], opus: Any) -> int | None:
        if isinstance(opus, dict):
            for key in ("opus_id", "id", "id_str"):
                opus_id = self._int_or_none(opus.get(key))
                if opus_id:
                    return opus_id
            version = opus.get("version")
            if isinstance(version, dict):
                opus_id = self._int_or_none(version.get("opus_id"))
                if opus_id:
                    return opus_id
        return self._int_or_none(data.get("opus_id"))

    def _extract_initial_state(self, html_text: str) -> dict[str, Any]:
        marker = "__INITIAL_STATE__"
        pos = html_text.find(marker)
        if pos < 0:
            return {}
        eq_pos = html_text.find("=", pos)
        if eq_pos < 0:
            return {}
        try:
            state, _ = json.JSONDecoder().raw_decode(html_text[eq_pos + 1 :].lstrip())
            return state if isinstance(state, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _extract_articles_from_state(self, state: dict[str, Any]) -> list[ArticleItem]:
        found: list[ArticleItem] = []

        def walk(value: Any) -> None:
            if isinstance(value, dict):
                if "id" in value and "title" in value:
                    cvid = self._int_or_none(value.get("id"))
                    title = str(value.get("title") or "")
                    if cvid and title:
                        found.append(
                            ArticleItem(
                                cvid=cvid,
                                title=title,
                                publish_time=self._int_or_none(value.get("publish_time")),
                                summary=str(value.get("summary") or ""),
                            )
                        )
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(state)
        return self._dedupe_items(found)

    def _extract_article_from_state(self, state: dict[str, Any], cvid: int) -> dict[str, Any]:
        matched: dict[str, Any] = {}

        def walk(value: Any) -> None:
            nonlocal matched
            if matched:
                return
            if isinstance(value, dict):
                raw_id = self._int_or_none(value.get("id"))
                has_body = "content" in value or "opus" in value
                if raw_id == cvid and has_body:
                    matched = value
                    return
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(state)
        return matched

    def _dedupe_items(self, items: Iterable[ArticleItem]) -> list[ArticleItem]:
        seen: set[int] = set()
        result: list[ArticleItem] = []
        for item in items:
            if item.cvid not in seen:
                seen.add(item.cvid)
                result.append(item)
        return result

    def _readlist_header(self, info: ReadlistInfo) -> str:
        lines = [f"# {info.title}", "", f"- 来源: {READLIST_URL.format(rlid=info.rlid)}"]
        if info.author:
            lines.append(f"- 作者: {info.author}")
        if info.articles_count is not None:
            lines.append(f"- 文章数: {info.articles_count}")
        if info.summary:
            lines.extend(["", info.summary])
        return "\n".join(lines)

    def _article_document(self, article: ArticleData) -> str:
        lines = [
            f"# {article.title}",
            "",
            f"- CV: cv{article.cvid}",
            f"- 来源: {article.source_url}",
        ]
        if article.author:
            lines.append(f"- 作者: {article.author}")
        published = timestamp_to_text(article.publish_time)
        if published:
            lines.append(f"- 发布时间: {published}")
        lines.extend(["", article.markdown.strip(), ""])
        return collapse_blank_lines("\n".join(lines))

    def _unique_article_name(self, index: int, title: str, used: set[str]) -> str:
        base = f"{index:03d}_{safe_filename(title, f'cv{index}')}"
        name = f"{base}.md"
        suffix = 2
        while name in used:
            name = f"{base}_{suffix}.md"
            suffix += 1
        used.add(name)
        return name

    def _author_name(self, value: Any) -> str:
        if isinstance(value, dict):
            return str(value.get("name") or "")
        return ""

    def _int_or_none(self, value: Any) -> int | None:
        try:
            if value is None or value == "":
                return None
            return int(value)
        except (TypeError, ValueError):
            return None


def read_cookie(args: argparse.Namespace) -> str:
    if args.cookie_file:
        return Path(args.cookie_file).read_text(encoding="utf-8").strip()
    return args.cookie or ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="批量导出 Bilibili 专栏合集(readlist)为 Markdown。"
    )
    parser.add_argument("readlist", help="readlist URL 或 rl ID，例如 https://www.bilibili.com/read/readlist/rl933813")
    parser.add_argument("-o", "--output", default="output", help="输出目录，默认 output")
    parser.add_argument("--cookie", default="", help="登录 Cookie 字符串，仅用于访问自己有权限查看的内容")
    parser.add_argument("--cookie-file", default="", help="从文件读取 Cookie")
    parser.add_argument("--delay", type=float, default=1.0, help="请求间隔秒数，默认 1.0")
    parser.add_argument("--retries", type=int, default=2, help="失败重试次数，默认 2")
    parser.add_argument("--timeout", type=int, default=20, help="单次请求超时秒数，默认 20")
    parser.add_argument("--page-size", type=int, default=100, help="文集分页大小，默认 100")
    parser.add_argument("--max-pages", type=int, default=50, help="最多尝试分页数，默认 50")
    parser.add_argument("--no-images", action="store_true", help="不下载图片，保留远程图片 URL")
    parser.add_argument("--refresh-existing", action="store_true", help="重新抓取已存在的文章，默认跳过")
    parser.add_argument(
        "--playwright-fallback",
        action="store_true",
        help="页面解析回退时使用 Playwright 渲染 HTML，需要额外安装 playwright",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        exporter = ReadlistExporter(
            out_dir=Path(args.output),
            cookie=read_cookie(args),
            delay=args.delay,
            retries=args.retries,
            timeout=args.timeout,
            images=not args.no_images,
            page_size=args.page_size,
            max_pages=args.max_pages,
            playwright_fallback=args.playwright_fallback,
            refresh_existing=args.refresh_existing,
        )
        exporter.export(args.readlist)
        return 0
    except ExportError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
