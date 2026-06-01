import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { join } from "node:path";

const cli = join(process.cwd(), "bin", "wechat-article-reader.js");

test("prints help", () => {
  const result = spawnSync("node", [cli, "--help"], { encoding: "utf8" });

  assert.equal(result.status, 0);
  assert.match(result.stdout, /wechat-article-reader article/);
  assert.match(result.stdout, /wechat-article-reader account/);
});

test("passes article command through to bundled parser", () => {
  const result = spawnSync("node", [cli, "article", "https://example.com/nope"], {
    encoding: "utf8",
  });

  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Only mp\.weixin\.qq\.com article URLs are supported/);
});
