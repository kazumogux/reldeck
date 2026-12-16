#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""旧方式と新方式の所要時間比較（モック。実APIにはアクセスしない）。

条件: 1リクエストあたり 100ms の遅延を入れた偽Session。
- 旧方式: リポジトリを1件ずつ直列処理し、1件あたり2リクエスト
  （repo情報 + releases）を直列実行、全件完了まで表示なし。
- 新方式: 最大8並列、1件あたり1リクエスト（releasesのみ）。

実行: python tests/benchmark_mock.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from main import GitHubClient, fetch_repositories_parallel  # noqa: E402
from test_fetch import FakeResponse, FakeSession, make_config, release_payload  # noqa: E402

DELAY = 0.1  # 1リクエストあたりの遅延（秒）


def old_style(repos):
    """旧方式の再現: 直列・2リクエスト/件。"""
    session = FakeSession(lambda url, h: FakeResponse(200, release_payload()),
                          delay=DELAY)
    for repo in repos:
        owner, name = repo.split("/")
        session.get(f"https://proxy.example/api/github/repos/{owner}/{name}",
                    headers={}, timeout=30)
        session.get(
            f"https://proxy.example/api/github/repos/{owner}/{name}"
            "/releases?per_page=50", headers={}, timeout=30)
    return len(session.calls)


def new_style(repos):
    """新方式: 並列（最大8）・1リクエスト/件。"""
    session = FakeSession(lambda url, h: FakeResponse(200, release_payload()),
                          delay=DELAY)
    client = GitHubClient(session=session)
    config = make_config()
    first_result_at = []
    start = time.perf_counter()

    def on_result(repo, data):
        if not first_result_at:
            first_result_at.append(time.perf_counter() - start)

    fetch_repositories_parallel(
        repos, lambda repo: client.fetch_repository_data(repo, config),
        on_result=on_result)
    return len(session.calls), first_result_at[0]


def main():
    print(f"モック条件: 1リクエスト = {DELAY * 1000:.0f}ms 遅延、実API不使用")
    for count in (2, 10, 20):
        repos = [f"owner/repo{i}" for i in range(count)]

        start = time.perf_counter()
        old_calls = old_style(repos)
        old_elapsed = time.perf_counter() - start

        start = time.perf_counter()
        new_calls, first_at = new_style(repos)
        new_elapsed = time.perf_counter() - start

        print(
            f"リポジトリ{count:2d}件: "
            f"旧 {old_elapsed:5.2f}秒 ({old_calls}リクエスト, 最初の表示まで全件完了待ち) / "
            f"新 {new_elapsed:5.2f}秒 ({new_calls}リクエスト, "
            f"最初の表示まで{first_at:.2f}秒) / "
            f"約{old_elapsed / new_elapsed:.1f}倍速い"
        )


if __name__ == "__main__":
    main()
