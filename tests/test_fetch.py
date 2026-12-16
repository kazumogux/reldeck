#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""取得ロジックの単体テスト（実APIにはアクセスせず、偽Sessionを使う）。

実行: python -m unittest discover -s tests -v
"""
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

from main import (  # noqa: E402
    API_TIMEOUT,
    APP_VERSION,
    RELEASES_PER_PAGE,
    DEFAULT_REPOSITORIES,
    GitHubClient,
    fetch_readme_text,
    fetch_repositories_parallel,
    readme_candidates,
    looks_non_japanese,
    split_translation_chunks,
    translate_text_to_japanese,
)

PROXY = "https://proxy.example/api/github"
DIRECT = "https://api.example"


def make_config(use_proxy=True, token="test-token"):
    return {
        "api_endpoint": PROXY,
        "fallback_endpoint": DIRECT,
        "personal_token": token,
        "use_proxy": use_proxy,
        "repositories": [],
        "language": "ja",
    }


def release_payload(tag="v1.2.3"):
    return [{
        "tag_name": tag,
        "published_at": "2026-01-02T03:04:05Z",
        "body": "notes",
        "prerelease": False,
        "draft": False,
        "html_url": "https://example.invalid/extra-field",
        "author": {"login": "someone"},
        "assets": [{
            "name": "app.zip",
            "size": 12345,
            "download_count": 67,
            "updated_at": "2026-01-02T03:04:05Z",
            "browser_download_url": "https://example.invalid/app.zip",
            "uploader": {"login": "someone"},
            "node_id": "extra",
        }],
    }]


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.content = payload if isinstance(payload, bytes) else b''

    def json(self):
        return self._payload


class FakeSession:
    """handler(url, headers) -> FakeResponse（例外を投げてもよい）"""

    def __init__(self, handler, delay=0.0):
        self.handler = handler
        self.delay = delay
        self.calls = []
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0

    def get(self, url, headers=None, timeout=None, stream=False, params=None):
        with self._lock:
            self.calls.append({"url": url, "headers": dict(headers or {}),
                               "timeout": timeout})
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            if self.delay:
                time.sleep(self.delay)
            return self.handler(url, headers or {})
        finally:
            with self._lock:
                self._active -= 1


class FetchTest(unittest.TestCase):
    def test_version_bumped(self):
        self.assertEqual(APP_VERSION, "2.0.0")

    def test_one_request_when_releases_exist(self):
        session = FakeSession(lambda url, h: FakeResponse(200, release_payload()))
        client = GitHubClient(session=session)
        data = client.fetch_repository_data("owner/repo", make_config())

        self.assertEqual(data["status"], "success")
        self.assertEqual(data["tag_name"], "v1.2.3")
        self.assertEqual(data["name"], "repo")
        # releases の1リクエストだけ（repo情報は取得しない）
        self.assertEqual(len(session.calls), 1)
        self.assertIn("/repos/owner/repo/releases", session.calls[0]["url"])
        self.assertIn(f"per_page={RELEASES_PER_PAGE}", session.calls[0]["url"])
        self.assertEqual(session.calls[0]["timeout"], API_TIMEOUT)
        self.assertEqual(session.calls[0]["headers"].get("X-GitHub-Token"),
                         "test-token")
        # UIで使わないフィールドは保持しない
        self.assertNotIn("description", data)
        self.assertNotIn("html_url", data["releases"][0])
        self.assertNotIn("author", data["releases"][0])
        self.assertNotIn("uploader", data["assets"][0])
        self.assertEqual(
            set(data["assets"][0]),
            {"name", "size", "download_count", "updated_at",
             "browser_download_url"})

    def test_empty_releases_fetches_repo_info(self):
        def handler(url, headers):
            if url.endswith("/releases?per_page=%d" % RELEASES_PER_PAGE):
                return FakeResponse(200, [])
            return FakeResponse(200, {"name": "repo",
                                      "updated_at": "2026-02-03T04:05:06Z",
                                      "description": "unused"})

        session = FakeSession(handler)
        client = GitHubClient(session=session)
        data = client.fetch_repository_data("owner/repo", make_config())

        self.assertEqual(data["status"], "success")
        self.assertEqual(data["tag_name"], "No releases")
        self.assertEqual(data["published_at"], "2026-02-03T04:05:06Z")
        self.assertEqual(data["releases"], [])
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(session.calls[1]["url"].endswith("/repos/owner/repo"))

    def test_proxy_403_falls_back_to_direct(self):
        def handler(url, headers):
            if url.startswith(PROXY):
                return FakeResponse(403, {"message": "rate limited"})
            return FakeResponse(200, release_payload())

        session = FakeSession(handler)
        client = GitHubClient(session=session)
        data = client.fetch_repository_data("owner/repo", make_config())

        self.assertEqual(data["status"], "success")
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(session.calls[1]["url"].startswith(DIRECT))
        self.assertEqual(session.calls[1]["headers"].get("Authorization"),
                         "Bearer test-token")

    def test_proxy_429_falls_back_to_direct(self):
        def handler(url, headers):
            if url.startswith(PROXY):
                return FakeResponse(429, {})
            return FakeResponse(200, release_payload())

        session = FakeSession(handler)
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/repo", make_config())
        self.assertEqual(data["status"], "success")
        self.assertEqual(len(session.calls), 2)

    def test_proxy_connection_error_falls_back_to_direct(self):
        def handler(url, headers):
            if url.startswith(PROXY):
                raise requests.ConnectionError("boom")
            return FakeResponse(200, release_payload())

        session = FakeSession(handler)
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/repo", make_config())
        self.assertEqual(data["status"], "success")
        self.assertEqual(len(session.calls), 2)

    def test_proxy_404_does_not_fall_back(self):
        session = FakeSession(lambda url, h: FakeResponse(404, {}))
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/missing", make_config())
        self.assertEqual(data["status"], "not_found")
        self.assertEqual(len(session.calls), 1)

    def test_proxy_500_does_not_fall_back(self):
        session = FakeSession(lambda url, h: FakeResponse(500, {}))
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/repo", make_config())
        self.assertEqual(data["status"], "error")
        self.assertEqual(len(session.calls), 1)

    def test_401_retries_without_token(self):
        def handler(url, headers):
            if headers.get("X-GitHub-Token") or headers.get("Authorization"):
                return FakeResponse(401, {"message": "Bad credentials"})
            return FakeResponse(200, release_payload())

        session = FakeSession(handler)
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/repo", make_config())
        self.assertEqual(data["status"], "success")
        self.assertEqual(data.get("warning"), "token_invalid")
        self.assertNotIn("Authorization", session.calls[-1]["headers"])

    def test_direct_mode_single_request(self):
        session = FakeSession(lambda url, h: FakeResponse(200, release_payload()))
        data = GitHubClient(session=session).fetch_repository_data(
            "owner/repo", make_config(use_proxy=False))
        self.assertEqual(data["status"], "success")
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0]["url"].startswith(DIRECT))


class ParallelTest(unittest.TestCase):
    def test_parallel_fetch_keeps_config_order(self):
        repos = [f"owner/repo{i}" for i in range(16)]
        session = FakeSession(
            lambda url, h: FakeResponse(200, release_payload()), delay=0.05)
        client = GitHubClient(session=session)
        config = make_config()
        completed = []

        start = time.perf_counter()
        results = fetch_repositories_parallel(
            repos,
            lambda repo: client.fetch_repository_data(repo, config),
            on_result=lambda repo, data: completed.append(repo),
        )
        elapsed = time.perf_counter() - start

        # 表示順（戻り値）は設定順を維持
        self.assertEqual(list(results.keys()), repos)
        self.assertTrue(all(d["status"] == "success" for d in results.values()))
        # 完了したものから順に通知される（全件そろっている）
        self.assertEqual(sorted(completed), sorted(repos))
        # 並列に走り、上限8を超えない
        self.assertGreaterEqual(session.max_active, 4)
        self.assertLessEqual(session.max_active, 8)
        # 直列なら 16*0.05=0.8秒。並列なので大幅に短い
        self.assertLess(elapsed, 0.5)
        # 1リクエスト/件
        self.assertEqual(len(session.calls), 16)

    def test_slow_repo_does_not_block_others(self):
        repos = ["owner/slow", "owner/fast1", "owner/fast2"]
        delays = {"owner/slow": 0.3, "owner/fast1": 0.01, "owner/fast2": 0.01}
        completed = []

        def fetch_one(repo):
            time.sleep(delays[repo])
            return {"status": "success", "tag_name": repo}

        results = fetch_repositories_parallel(
            repos, fetch_one,
            on_result=lambda repo, data: completed.append(repo))

        # 遅いリポジトリより先に、速いものが完了通知される（逐次表示できる）
        self.assertEqual(completed[-1], "owner/slow")
        # それでも最終的な順序は設定順
        self.assertEqual(list(results.keys()), repos)


if __name__ == "__main__":
    unittest.main()


class TranslateTest(unittest.TestCase):
    def test_looks_non_japanese(self):
        self.assertTrue(looks_non_japanese(
            "This release fixes several bugs and improves performance."))
        self.assertFalse(looks_non_japanese(
            "このリリースではいくつかの不具合を修正し、性能を改善しました。"))
        self.assertFalse(looks_non_japanese(""))
        self.assertFalse(looks_non_japanese("v1.2.3"))

    def test_split_chunks_keeps_text(self):
        text = ("line of release notes\n" * 200)
        chunks = split_translation_chunks(text, limit=500)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(c) <= 500 for c in chunks))

    def test_translate_joins_segments_and_chunks_in_order(self):
        def handler(url, headers):
            return FakeResponse(200, [[["訳文", "original", None, None, 1]],
                                       None, "en"])

        # FakeSessionのhandlerは(url, headers)形式。paramsは記録側で無視される
        session = FakeSession(handler)
        result = translate_text_to_japanese(session, "Hello world, this is a test.")
        self.assertEqual(result, "訳文")


class CacheAndDefaultsTest(unittest.TestCase):
    def test_default_repositories(self):
        self.assertIn("impeeza/sys-patch", DEFAULT_REPOSITORIES)
        self.assertIn("kazumogux/nx2-windows-esp32", DEFAULT_REPOSITORIES)
        self.assertIn("kazumogux/civsetupwizard-esp32", DEFAULT_REPOSITORIES)

    def test_etag_304_uses_cache_and_tracks_rate(self):
        def handler(url, headers):
            if headers.get("If-None-Match") == '"abc"':
                return FakeResponse(304, None, headers={
                    "X-RateLimit-Remaining": "4999",
                    "X-RateLimit-Limit": "5000"})
            return FakeResponse(200, release_payload(), headers={
                "ETag": '"abc"',
                "X-RateLimit-Remaining": "4999",
                "X-RateLimit-Limit": "5000"})

        session = FakeSession(handler)
        client = GitHubClient(session=session)
        first = client.fetch_repository_data("owner/repo", make_config(use_proxy=False))
        second = client.fetch_repository_data("owner/repo", make_config(use_proxy=False))
        self.assertEqual(first["status"], "success")
        self.assertEqual(second["status"], "success")
        self.assertEqual(second["tag_name"], "v1.2.3")
        self.assertEqual(session.calls[1]["headers"].get("If-None-Match"), '"abc"')
        self.assertEqual(client.rate_remaining, 4999)
        self.assertEqual(client.rate_limit, 5000)


class DistributionCacheTest(unittest.TestCase):
    def test_fresh_cache_skips_network(self):
        def handler(url, headers):
            return FakeResponse(200, release_payload(), headers={"ETag": '"abc"'})

        session = FakeSession(handler)
        client = GitHubClient(session=session)
        config = make_config(use_proxy=False)
        first = client.fetch_repository_data("owner/repo", config)
        calls_after_first = len(session.calls)
        second = client.fetch_repository_data(
            "owner/repo", config, cache_max_age=900)
        self.assertEqual(first["status"], "success")
        self.assertEqual(second["status"], "success")
        self.assertTrue(second.get("from_cache"))
        self.assertEqual(len(session.calls), calls_after_first)


class ReadmeTest(unittest.TestCase):
    def test_candidates_prefer_japanese(self):
        self.assertEqual(readme_candidates("ja")[0], "README.ja.md")
        self.assertEqual(readme_candidates("en")[0], "README.md")

    def test_fetch_readme_falls_back_to_readme_md(self):
        def handler(url, headers):
            if url.endswith("README.md"):
                return FakeResponse(200, "# Hello".encode())
            return FakeResponse(404, {})

        session = FakeSession(handler)
        text = fetch_readme_text(session, "owner/repo", "ja")
        self.assertEqual(text, "# Hello")
