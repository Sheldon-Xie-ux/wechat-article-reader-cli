# wechat-article-reader-cli

Read public WeChat Official Account articles from `mp.weixin.qq.com` URLs, or discover recent public articles for a WeChat Official Account via Sogou WeChat search, then archive them as Markdown and JSON.

## Install

```bash
npm install -g wechat-article-reader-cli
```

Or run without installing:

```bash
npx wechat-article-reader-cli article "https://mp.weixin.qq.com/s/..."
```

## Requirements

- Node.js 18+
- Python 3 on `PATH`

## Usage

Read one article:

```bash
wechat-article-reader article "https://mp.weixin.qq.com/s/..."
```

Write Markdown to a file:

```bash
wechat-article-reader article "https://mp.weixin.qq.com/s/..." -o article.md
```

Return structured JSON:

```bash
wechat-article-reader article "https://mp.weixin.qq.com/s/..." --json
```

Discover recent public articles for an account:

```bash
wechat-article-reader account --account "锡跃SPACE" --limit 10
```

Download full Markdown and JSON archives:

```bash
wechat-article-reader account --account "锡跃SPACE" --limit 10 --download --output-dir archives
```

For larger runs, discover first and download second:

```bash
wechat-article-reader account --account "锡跃SPACE" --limit 100 > discovered.json
wechat-article-reader account --account "锡跃SPACE" --limit 100 --input-json discovered.json --download --output-dir archives
```

## Output

Single-article Markdown includes title, account name when available, publish timestamp when exposed in the page HTML, digest, cover URL, original URL, body text, links, and images.

Account archives include one `index.json` plus one Markdown and one JSON file per successfully downloaded article.

## Limits

WeChat and Sogou can remove articles, change page markup, throttle requests, or return anti-abuse pages. Public account discovery is limited to public search results and may return fewer than the requested number of articles. Treat missing body text, anti-spider pages, or network errors as retrieval failures.

## License

MIT
