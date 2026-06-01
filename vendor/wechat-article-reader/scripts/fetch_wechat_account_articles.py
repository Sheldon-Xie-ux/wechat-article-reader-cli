from __future__ import annotations

import argparse
import http.cookiejar
import html
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

try:
    from wechat_article_reader import WechatArticleError, format_markdown, read_wechat_article
except ModuleNotFoundError:
    from read_wechat_article import WechatArticleError, format_markdown, read_wechat_article


class WechatAccountFetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class AccountArticle:
    title: str
    account: str
    summary: str
    published_at: str
    sogou_url: str
    url: str = ""
    status: str = "discovered"
    error: str = ""
    markdown_path: str = ""
    json_path: str = ""


_WECHAT_DISPLAY_TIMEZONE = timezone(timedelta(hours=8))
_SOGOU_SEARCH_URL = "https://weixin.sogou.com/weixin"


def fetch_account_articles(
    account_name: str,
    limit: int = 10,
    max_pages: int | None = None,
    delay_seconds: float = 0.5,
) -> list[AccountArticle]:
    if limit < 1:
        raise WechatAccountFetchError("limit must be greater than 0.")

    max_pages = max_pages or max(1, min(20, (limit + 9) // 10 + 2))
    session = _SogouSession()
    discovered: list[AccountArticle] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for page in range(1, max_pages + 1):
        search_url = _build_search_url(account_name, page)
        search_html = session.fetch_text(search_url, referer="https://weixin.sogou.com/")
        page_articles = parse_sogou_article_results(search_html, account_name, search_url)
        if not page_articles:
            break
        for article in page_articles:
            key = (article.title, article.account, article.published_at)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            discovered.append(article)
        if page < max_pages:
            time.sleep(delay_seconds)

    if not discovered:
        raise WechatAccountFetchError(
            f"No public Sogou WeChat results found for account: {account_name}"
        )

    resolved: list[AccountArticle] = []
    for article in sort_articles_newest_first(discovered)[:limit]:
        try:
            url = resolve_sogou_article_url(
                article,
                account_name,
                session,
                retry_delay_seconds=max(delay_seconds, 0.5),
            )
            resolved.append(replace(article, url=url, status="resolved"))
        except WechatAccountFetchError as exc:
            resolved.append(replace(article, status="resolve_failed", error=str(exc)))
        time.sleep(delay_seconds)

    return resolved


def archive_account_articles(
    articles: list[AccountArticle],
    output_dir: Path,
    timeout: int = 25,
    delay_seconds: float = 0.8,
) -> list[AccountArticle]:
    output_dir.mkdir(parents=True, exist_ok=True)
    archived: list[AccountArticle] = []

    for index, article in enumerate(articles, start=1):
        if not article.url:
            archived.append(article)
            continue

        prefix = _article_file_prefix(index, article)
        markdown_path = output_dir / f"{prefix}.md"
        json_path = output_dir / f"{prefix}.json"
        try:
            full_article = read_wechat_article(article.url, timeout=timeout)
            markdown_path.write_text(format_markdown(full_article), encoding="utf-8")
            json_path.write_text(
                json.dumps(asdict(full_article), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            archived.append(
                replace(
                    article,
                    status="archived",
                    markdown_path=str(markdown_path),
                    json_path=str(json_path),
                )
            )
        except WechatArticleError as exc:
            archived.append(replace(article, status="archive_failed", error=str(exc)))
        time.sleep(delay_seconds)

    index_path = output_dir / "index.json"
    index_path.write_text(
        json.dumps([asdict(article) for article in archived], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return archived


def load_articles_from_json(path: Path) -> list[AccountArticle]:
    raw_items = json.loads(path.read_text(encoding="utf-8"))
    articles: list[AccountArticle] = []
    for item in raw_items:
        allowed = {field.name for field in AccountArticle.__dataclass_fields__.values()}
        articles.append(AccountArticle(**{key: value for key, value in item.items() if key in allowed}))
    return articles


def parse_sogou_article_results(
    search_html: str,
    account_name: str,
    base_url: str,
) -> list[AccountArticle]:
    parser = _SogouArticleParser(base_url)
    parser.feed(search_html)
    return [
        article
        for article in parser.articles
        if _normalize_text(article.account) == _normalize_text(account_name)
    ]


def sort_articles_newest_first(articles: list[AccountArticle]) -> list[AccountArticle]:
    return sorted(
        articles,
        key=lambda article: article.published_at or "0000-00-00T00:00:00+08:00",
        reverse=True,
    )


def resolve_sogou_article_url(
    article: AccountArticle,
    account_name: str,
    session: "_SogouSession",
    retry_count: int = 2,
    retry_delay_seconds: float = 2.0,
    session_factory: callable | None = None,
) -> str:
    session_factory = session_factory or _SogouSession
    current_session = session
    last_error: WechatAccountFetchError | None = None

    for attempt in range(retry_count + 1):
        try:
            if attempt > 0:
                current_session.fetch_text(
                    _build_search_url(account_name, 1),
                    referer="https://weixin.sogou.com/",
                )
            return current_session.resolve_sogou_url(article.sogou_url)
        except WechatAccountFetchError as exc:
            last_error = exc
            if "anti-spider" not in str(exc) or attempt >= retry_count:
                break
            time.sleep(retry_delay_seconds)
            current_session = session_factory()

    assert last_error is not None
    raise last_error


def extract_wechat_url_from_sogou_redirect(redirect_html: str) -> str:
    parts = re.findall(r"url\s*\+=\s*'([^']*)'", redirect_html)
    if parts:
        url = "".join(parts).replace("@", "")
        if _is_wechat_article_url(url):
            return url

    match = re.search(r"https?://mp\.weixin\.qq\.com/s\?[^\"'<>\\\s]+", redirect_html)
    if match:
        return html.unescape(match.group(0)).replace("@", "")

    if "antispider" in redirect_html or "请输入验证码" in redirect_html:
        raise WechatAccountFetchError("Sogou returned an anti-spider challenge.")

    raise WechatAccountFetchError("Could not extract WeChat article URL from Sogou redirect.")


def safe_filename(value: str, max_length: int = 90) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-")
    return (cleaned or "untitled")[:max_length].rstrip(" .-")


class _SogouSession:
    def __init__(self) -> None:
        self._cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookies))
        self._headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
        }

    def fetch_text(self, url: str, referer: str, timeout: int = 20) -> str:
        headers = dict(self._headers)
        headers["Referer"] = referer
        request = urllib.request.Request(url, headers=headers)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read()
                charset = response.headers.get_content_charset() or "utf-8"
        except Exception as exc:
            raise WechatAccountFetchError(f"Failed to fetch {url}: {exc}") from exc
        return raw.decode(charset, errors="replace")

    def resolve_sogou_url(self, sogou_url: str) -> str:
        body = self.fetch_text(sogou_url, referer=_SOGOU_SEARCH_URL)
        return extract_wechat_url_from_sogou_redirect(body)


class _SogouArticleParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._current: dict[str, str | list[str]] | None = None
        self._capture_title = False
        self._capture_summary = False
        self._capture_account = False
        self._in_h3 = False
        self.articles: list[AccountArticle] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {name.lower(): value or "" for name, value in attrs}
        if tag == "li" and attr.get("id", "").startswith("sogou_vr_11002601_box_"):
            self._current = {
                "href": "",
                "title": [],
                "summary": [],
                "account": [],
                "timestamp": "",
            }
            return

        if self._current is None:
            return

        if tag == "h3":
            self._in_h3 = True
        elif tag == "a" and self._in_h3 and attr.get("href"):
            self._current["href"] = urllib.parse.urljoin(self._base_url, html.unescape(attr["href"]))
            self._capture_title = True
        elif tag == "p" and "txt-info" in attr.get("class", ""):
            self._capture_summary = True
        elif tag == "span" and "all-time-y2" in attr.get("class", ""):
            self._capture_account = True

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return

        if tag == "a":
            self._capture_title = False
        elif tag == "h3":
            self._in_h3 = False
            self._capture_title = False
        elif tag == "p":
            self._capture_summary = False
        elif tag == "span":
            self._capture_account = False
        elif tag == "li":
            article = self._build_article()
            if article:
                self.articles.append(article)
            self._current = None
            self._capture_title = False
            self._capture_summary = False
            self._capture_account = False
            self._in_h3 = False

    def handle_data(self, data: str) -> None:
        if self._current is None:
            return

        timestamp_match = re.search(r"timeConvert\('(\d+)'\)", data)
        if timestamp_match:
            self._current["timestamp"] = timestamp_match.group(1)

        if self._capture_title:
            self._append("title", data)
        elif self._capture_summary:
            self._append("summary", data)
        elif self._capture_account:
            self._append("account", data)

    def _append(self, key: str, value: str) -> None:
        assert self._current is not None
        parts = self._current[key]
        assert isinstance(parts, list)
        parts.append(value)

    def _build_article(self) -> AccountArticle | None:
        assert self._current is not None
        href = str(self._current["href"])
        title = _normalize_text("".join(self._current["title"]))
        account = _normalize_text("".join(self._current["account"]))
        if not href or not title or not account:
            return None

        return AccountArticle(
            title=title,
            account=account,
            summary=_normalize_text("".join(self._current["summary"])),
            published_at=_format_timestamp(str(self._current["timestamp"])),
            sogou_url=href,
        )


def _build_search_url(query: str, page: int) -> str:
    params = {"type": "2", "query": query, "ie": "utf8"}
    if page > 1:
        params["page"] = str(page)
    return f"{_SOGOU_SEARCH_URL}?{urllib.parse.urlencode(params)}"


def _format_timestamp(value: str) -> str:
    if not value.isdigit():
        return ""
    return datetime.fromtimestamp(int(value), tz=_WECHAT_DISPLAY_TIMEZONE).isoformat()


def _normalize_text(value: str) -> str:
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _is_wechat_article_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.hostname == "mp.weixin.qq.com" and (
        parsed.path == "/s" or parsed.path.startswith("/s/")
    )


def _article_file_prefix(index: int, article: AccountArticle) -> str:
    date = article.published_at[:10] if article.published_at else "unknown-date"
    return f"{index:03d}-{date}-{safe_filename(article.title)}"


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch recent public articles for a WeChat Official Account via Sogou WeChat search."
    )
    parser.add_argument("--account", required=True, help="Exact public account name, e.g. 锡跃SPACE.")
    parser.add_argument("--limit", type=int, default=10, help="Number of articles to discover. Default: 10.")
    parser.add_argument("--max-pages", type=int, help="Maximum Sogou result pages to scan.")
    parser.add_argument("--delay", type=float, default=0.8, help="Delay between network requests. Default: 0.8.")
    parser.add_argument("--download", action="store_true", help="Download full article Markdown and JSON.")
    parser.add_argument(
        "--input-json",
        type=Path,
        help="Use a previously saved discovery JSON instead of querying Sogou again.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("archives"),
        help="Archive output directory. Default: archives.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        if args.input_json:
            articles = sort_articles_newest_first(load_articles_from_json(args.input_json))[: args.limit]
        else:
            articles = fetch_account_articles(
                args.account,
                limit=args.limit,
                max_pages=args.max_pages,
                delay_seconds=args.delay,
            )
        if args.download:
            articles = archive_account_articles(
                articles,
                args.output_dir / safe_filename(args.account),
                delay_seconds=args.delay,
            )
        print(json.dumps([asdict(article) for article in articles], ensure_ascii=False, indent=2))
    except WechatAccountFetchError as exc:
        print(f"wechat-account-fetcher: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
