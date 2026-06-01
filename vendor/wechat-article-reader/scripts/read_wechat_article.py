from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable


class WechatArticleError(RuntimeError):
    pass


@dataclass(frozen=True)
class WechatArticle:
    url: str
    title: str
    account: str
    digest: str
    cover_url: str
    published_at: str
    markdown: str
    links: list[str]
    images: list[str]


_VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

_BLOCK_TAGS = {
    "article",
    "blockquote",
    "div",
    "figcaption",
    "figure",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "li",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}

_WECHAT_DISPLAY_TIMEZONE = timezone(timedelta(hours=8))


def validate_wechat_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise WechatArticleError("URL must use http or https.")

    host = (parsed.hostname or "").lower()
    if host != "mp.weixin.qq.com":
        raise WechatArticleError("Only mp.weixin.qq.com article URLs are supported.")

    if parsed.path != "/s" and not parsed.path.startswith("/s/"):
        raise WechatArticleError("Only /s WeChat article URLs are supported.")

    return url


def fetch_wechat_article_html(url: str, timeout: int = 25) -> str:
    validate_wechat_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                "Mobile/15E148 Safari/604.1"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            "Referer": "https://mp.weixin.qq.com/",
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            charset = response.headers.get_content_charset() or "utf-8"
    except urllib.error.URLError as exc:
        raise WechatArticleError(f"Failed to fetch WeChat article: {exc}") from exc

    return raw.decode(charset, errors="replace")


def read_wechat_article(url: str, timeout: int = 25) -> WechatArticle:
    article_html = fetch_wechat_article_html(url, timeout=timeout)
    return parse_wechat_article(article_html, url)


def parse_wechat_article(article_html: str, url: str) -> WechatArticle:
    validate_wechat_url(url)
    meta = _MetaParser.extract(article_html)
    markdown_parser = _WechatMarkdownParser()
    markdown_parser.feed(article_html)
    markdown = _normalize_markdown(markdown_parser.markdown)

    if not markdown:
        raise WechatArticleError("Could not find article body div#js_content.")

    title = _first_non_empty(
        _extract_js_string(article_html, "msg_title"),
        meta.get("og:title"),
        meta.get("twitter:title"),
    )
    account = _first_non_empty(
        _extract_js_string(article_html, "nickname"),
        _extract_js_string(article_html, "profile_nickname"),
        meta.get("author"),
    )
    digest = _first_non_empty(
        _extract_js_string(article_html, "msg_desc"),
        meta.get("og:description"),
        meta.get("description"),
    )
    cover_url = _normalize_url(
        _first_non_empty(
            _extract_js_string(article_html, "msg_cdn_url"),
            meta.get("og:image"),
            meta.get("twitter:image"),
        )
    )
    published_at = _published_at(article_html)

    return WechatArticle(
        url=url,
        title=title or "Untitled WeChat Article",
        account=account,
        digest=digest,
        cover_url=cover_url,
        published_at=published_at,
        markdown=markdown,
        links=_dedupe(markdown_parser.links),
        images=_dedupe(markdown_parser.images),
    )


def format_markdown(article: WechatArticle) -> str:
    lines = [f"# {article.title}", ""]
    metadata = [
        ("公众号", article.account),
        ("发布时间", article.published_at),
        ("摘要", article.digest),
        ("封面", article.cover_url),
        ("原文", article.url),
    ]
    for label, value in metadata:
        if value:
            lines.append(f"- {label}: {value}")

    lines.extend(["", "## 正文", "", article.markdown.strip(), ""])
    return "\n".join(lines)


class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}

    @classmethod
    def extract(cls, article_html: str) -> dict[str, str]:
        parser = cls()
        parser.feed(article_html)
        return parser.meta

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return

        attr = {name.lower(): value or "" for name, value in attrs}
        key = attr.get("property") or attr.get("name")
        content = attr.get("content")
        if key and content:
            self.meta[key.lower()] = html.unescape(content).strip()


class _WechatMarkdownParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_content = False
        self._depth = 0
        self._parts: list[str] = []
        self._anchor_stack: list[str] = []
        self.links: list[str] = []
        self.images: list[str] = []

    @property
    def markdown(self) -> str:
        return "".join(self._parts)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr = {name.lower(): value or "" for name, value in attrs}

        if not self._in_content:
            if tag == "div" and attr.get("id") == "js_content":
                self._in_content = True
                self._depth = 1
            return

        if tag not in _VOID_TAGS:
            self._depth += 1

        self._handle_open_tag(tag, attr)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr = {name.lower(): value or "" for name, value in attrs}
        if self._in_content:
            self._handle_open_tag(tag, attr)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self._in_content:
            return

        if self._depth == 1 and tag == "div":
            self._in_content = False
            self._depth = 0
            return

        if tag in {"strong", "b"}:
            self._parts.append("**")
        elif tag in {"em", "i"}:
            self._parts.append("*")
        elif tag == "a":
            href = self._anchor_stack.pop() if self._anchor_stack else ""
            self._parts.append(f"]({href})" if href else "]")
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n\n")

        if tag not in _VOID_TAGS and self._depth > 0:
            self._depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._in_content:
            return

        text = re.sub(r"\s+", " ", html.unescape(data))
        if not text.strip():
            return

        self._parts.append(text.strip())

    def _handle_open_tag(self, tag: str, attr: dict[str, str]) -> None:
        if tag in _BLOCK_TAGS:
            self._parts.append("\n\n")
        elif tag == "br":
            self._parts.append("\n")

        if tag in {"strong", "b"}:
            self._parts.append("**")
        elif tag in {"em", "i"}:
            self._parts.append("*")
        elif tag == "a":
            href = _normalize_url(attr.get("href", ""))
            self._anchor_stack.append(href)
            if href:
                self.links.append(href)
            self._parts.append("[")
        elif tag == "img":
            src = _normalize_url(
                attr.get("data-src")
                or attr.get("data-original")
                or attr.get("src")
                or ""
            )
            if src:
                alt = _escape_markdown_link_text(attr.get("alt") or "image")
                self.images.append(src)
                self._parts.append(f"\n\n![{alt}]({src})\n\n")


def _extract_js_string(article_html: str, name: str) -> str:
    for quote in ("'", '"'):
        pattern = re.compile(
            rf"var\s+{re.escape(name)}\s*=\s*{re.escape(quote)}"
            rf"((?:\\.|[^{re.escape(quote)}\\])*){re.escape(quote)}",
            re.DOTALL,
        )
        match = pattern.search(article_html)
        if match:
            return html.unescape(_decode_js_string(match.group(1))).strip()
    return ""


def _decode_js_string(raw: str) -> str:
    def replace_escape(match: re.Match[str]) -> str:
        escape = match.group(1)
        if escape.startswith("u") and len(escape) == 5:
            return chr(int(escape[1:], 16))
        if escape.startswith("x") and len(escape) == 3:
            return chr(int(escape[1:], 16))
        return {
            "n": "\n",
            "r": "\r",
            "t": "\t",
            "b": "\b",
            "f": "\f",
            "\\": "\\",
            "/": "/",
            "'": "'",
            '"': '"',
        }.get(escape, escape)

    return re.sub(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", replace_escape, raw)


def _published_at(article_html: str) -> str:
    raw_ct = _first_non_empty(
        _extract_js_string(article_html, "ct"),
        _extract_js_string(article_html, "ori_create_time"),
    )
    if not raw_ct or not raw_ct.isdigit():
        return ""

    return datetime.fromtimestamp(int(raw_ct), tz=_WECHAT_DISPLAY_TIMEZONE).isoformat()


def _first_non_empty(*values: str | None) -> str:
    for value in values:
        if value:
            stripped = value.strip()
            if stripped:
                return stripped
    return ""


def _normalize_url(value: str) -> str:
    value = html.unescape(value or "").strip()
    if value.startswith("//"):
        return f"https:{value}"
    return value


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _normalize_markdown(markdown: str) -> str:
    markdown = markdown.replace("\xa0", " ")
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    lines = [line.strip() for line in markdown.splitlines()]
    return "\n".join(line for line in lines).strip()


def _escape_markdown_link_text(value: str) -> str:
    return value.replace("[", "\\[").replace("]", "\\]").strip() or "image"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch and convert a WeChat public-account article to Markdown."
    )
    parser.add_argument("url", help="WeChat article URL, for example https://mp.weixin.qq.com/s/...")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Optional Markdown output path. Prints to stdout when omitted.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON instead of Markdown.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=25,
        help="Network timeout in seconds. Default: 25.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        article = read_wechat_article(args.url, timeout=args.timeout)
        output = (
            json.dumps(asdict(article), ensure_ascii=False, indent=2)
            if args.json
            else format_markdown(article)
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output, encoding="utf-8")
        else:
            print(output)
    except WechatArticleError as exc:
        print(f"wechat-article-reader: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
