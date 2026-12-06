#!/usr/bin/env python3
"""GitHub 触达/使用信号 —— 不用自建服务器。

本地 CLI 没有天生的「使用量」计数器。离它最近、又无需自建服务器的信号就是
GitHub 自己的分析：stars/forks/releases（公开）与 14 天 clone/view 流量
（需要 repo scope 的 token）。本脚本把两者都取来，并把「触达」和「日活」分清楚。

用法：
    python scripts/usage_stats.py                  # 只取公开信号
    python scripts/usage_stats.py --token ghp_...  # 加上 14 天克隆/访问流量
    GITHUB_TOKEN=... python scripts/usage_stats.py

流量端点需要一个带 ``repo`` scope 的 token（``gh`` 用的那个就行）：
    python scripts/usage_stats.py --token "$(gh auth token)"

诚实边界（脚本末尾也会打印）：
    stars/forks = 兴趣/触达，不是使用；克隆/访问 = 下载/浏览，最接近「访问量」，
    但仍不是「谁在天天用」。本地 CLI 无法在无服务器的情况下统计日活；要 DAU 必须
    在工具内埋点并上报到一个端点（即服务器或第三方服务）。GitHub 流量是唯一
    无服务器的近似。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request

API = "https://api.github.com"
DEFAULT_REPO = "xianyu-sheng/Xenon"


def _get(path: str, token: str | None) -> dict | list:
    req = urllib.request.Request(API + path)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "xenon-usage-stats")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _gh_token() -> str | None:
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=10
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return None


def _resolve_token(args) -> str | None:
    if args.token:
        return args.token
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or _gh_token()


def main() -> int:
    ap = argparse.ArgumentParser(description="GitHub 触达/使用信号（无需自建服务器）")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="owner/name（默认 Xenon 自己）")
    ap.add_argument("--token", help="repo scope token；流量端点需要")
    args = ap.parse_args()
    token = _resolve_token(args)

    print("GitHub 触达/使用信号（数据源：GitHub REST API，无需自建服务器）")
    print(f"  repo: {args.repo}")
    print()

    try:
        meta = _get(f"/repos/{args.repo}", token)
    except Exception as exc:
        print(f"  [错误] 取仓库元数据失败：{exc}")
        return 1

    print("  触达 reach（兴趣信号，不等于使用）")
    print(f"    stars           {meta.get('stargazers_count')}")
    print(f"    forks           {meta.get('forks_count')}")
    print(f"    watchers        {meta.get('subscribers_count')}")
    print(f"    open issues+PR  {meta.get('open_issues_count')}")
    print()

    try:
        releases = _get(f"/repos/{args.repo}/releases?per_page=100", token)
    except Exception:
        releases = []
    if releases:
        total_dl = 0
        for rel in releases:
            for asset in rel.get("assets") or []:
                total_dl += asset.get("download_count", 0)
        print("  分发 distribution（真有人拿到的份数）")
        print(f"    release 下载合计  {total_dl}  （{len(releases)} 个 release）")
        print()

    if token:
        print("  使用 usage（最近 14 天，最接近「访问量」，但不是日活）")
        for name, label in (("clones", "克隆 clone"), ("views", "访问 view")):
            try:
                data = _get(f"/repos/{args.repo}/traffic/{name}", token)
                print(f"    {label:<12} 唯一 {data.get('uniques')} · 总计 {data.get('count')}")
            except Exception as exc:
                print(f"    {label:<12} 取不到：{exc}")
        print()
    else:
        print("  使用 usage（14 天克隆/访问）：未提供 token，跳过。")
        print('    想看「访问量」：python scripts/usage_stats.py --token "$(gh auth token)"')
        print()

    print("  ── 诚实说明 ──")
    print("    · stars/forks/watchers 是兴趣/触达信号，不是使用。")
    print("    · 克隆/访问 是下载/浏览，最接近「访问量」，但仍不是「谁在天天用」。")
    print("    · 本地 CLI 无法在无服务器的情况下统计日活；要 DAU 必须在工具内埋点")
    print("      并上报到一个端点（服务器或第三方服务）。GitHub 流量是唯一无服务器的近似。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
