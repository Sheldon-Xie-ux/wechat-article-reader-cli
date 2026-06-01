#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const root = join(__dirname, "..");
const scriptsDir = join(root, "vendor", "wechat-article-reader", "scripts");

function usage() {
  console.log(`Usage:
  wechat-article-reader article <mp.weixin.qq.com URL> [options]
  wechat-article-reader account --account <公众号名> [options]

Aliases:
  wechat-reader

Article examples:
  wechat-article-reader article "https://mp.weixin.qq.com/s/..."
  wechat-article-reader article "https://mp.weixin.qq.com/s/..." --json
  wechat-article-reader article "https://mp.weixin.qq.com/s/..." -o article.md

Account examples:
  wechat-article-reader account --account "锡跃SPACE" --limit 10
  wechat-article-reader account --account "锡跃SPACE" --limit 10 --download --output-dir archives

Notes:
  Requires python3 on PATH.
  Only public and currently reachable WeChat/Sogou pages can be fetched.`);
}

function runPython(script, args) {
  const candidates = [process.env.PYTHON, "python3", "python"].filter(Boolean);
  let lastError = null;

  for (const python of candidates) {
    const result = spawnSync(python, [script, ...args], {
      stdio: "inherit",
      env: process.env,
    });

    if (!result.error) {
      process.exit(result.status ?? 0);
    }
    lastError = result.error;
    if (result.error.code !== "ENOENT") {
      console.error(result.error.message);
      process.exit(1);
    }
  }

  console.error(`Could not find python3. ${lastError?.message ?? ""}`.trim());
  process.exit(1);
}

const args = process.argv.slice(2);
const command = args.shift();

if (!command || command === "-h" || command === "--help") {
  usage();
  process.exit(0);
}

if (command === "article" || command === "read") {
  runPython(join(scriptsDir, "read_wechat_article.py"), args);
}

if (command === "account" || command === "fetch") {
  runPython(join(scriptsDir, "fetch_wechat_account_articles.py"), args);
}

console.error(`Unknown command: ${command}`);
usage();
process.exit(2);
