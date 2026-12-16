#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RelDeck - GitHub Release Manager (Python + tkinter)
Electronアプリと同等の機能をPython + tkinterで実装
"""

import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext
import requests
from requests.adapters import HTTPAdapter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import sys
import subprocess
import threading
import webbrowser
from datetime import datetime
import configparser
import time
from pathlib import Path

APP_VERSION = "2.0.0"
# バージョン選択ポップアップは最新10件までしか表示しないため、
# それ以上取得しても表示に使われない。転送量とJSON解析を減らすため10件にする。
RELEASES_PER_PAGE = 10
MAX_PARALLEL_FETCHES = 8
API_TIMEOUT = (5, 15)        # (接続, 読み取り) 秒
DOWNLOAD_TIMEOUT = (5, 30)   # (接続, 読み取り) 秒。読み取りはチャンク間の上限
DOWNLOAD_CHUNK_SIZE = 256 * 1024
# 初回起動時のデフォルトリポジトリ
DEFAULT_REPOSITORIES = [
    'Atmosphere-NX/Atmosphere',
    'CTCaer/hekate',
    'impeeza/sys-patch',
    'kazumogux/nx2-windows-esp32',
    'kazumogux/civsetupwizard-esp32',
]

# UTF-8エンコーディング設定（Unicodeエラー回避）
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

def create_session():
    """接続プール付きSessionを作成する（アプリ全体で使い回す）。"""
    session = requests.Session()
    # 並列取得（最大8）＋ダウンロードが同時に走っても詰まらないプールサイズ。
    # リトライはしない（403/429や接続失敗時は直接アクセスへフォールバックする）。
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=16, max_retries=0)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session.headers.update({
        'User-Agent': f'RelDeck/{APP_VERSION}'
    })
    return session


class _FallbackNeeded(Exception):
    """プロキシ経由が使えないため直接アクセスへ切り替える合図。"""


class _FetchError(Exception):
    """そのままエラー表示にする取得失敗。"""


def _slim_asset(asset):
    """UIとダウンロードで使うフィールドだけを保持する。"""
    return {
        'name': asset.get('name', ''),
        'size': asset.get('size', 0),
        'download_count': asset.get('download_count', 0),
        'updated_at': asset.get('updated_at', ''),
        'browser_download_url': asset.get('browser_download_url', ''),
    }


def _slim_release(release):
    """UIで使うフィールドだけを保持する。"""
    return {
        'tag_name': release.get('tag_name', ''),
        'published_at': release.get('published_at', ''),
        'body': release.get('body') or '',
        'prerelease': bool(release.get('prerelease')),
        'draft': bool(release.get('draft')),
        'assets': [_slim_asset(a) for a in release.get('assets') or []],
    }


TRANSLATE_ENDPOINT = 'https://translate.googleapis.com/translate_a/single'
TRANSLATE_CHUNK_SIZE = 1200


def looks_non_japanese(text):
    """リリースノートが日本語以外らしく見えるか判定する。

    かな（ひらがな・カタカナ）が一定割合あれば日本語とみなす。
    かな無しで英字や漢字だけの長文は翻訳対象にする（中国語等も拾う）。
    """
    if not text:
        return False
    kana = sum(1 for c in text if '\u3040' <= c <= '\u30ff')
    latin = sum(1 for c in text if c.isascii() and c.isalpha())
    cjk = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
    if kana >= 10 and kana / max(1, kana + latin) > 0.05:
        return False
    return latin >= 20 or (kana == 0 and cjk >= 20)


def split_translation_chunks(text, limit=TRANSLATE_CHUNK_SIZE):
    """行単位で、limit文字以下の塊に分ける（改行は保持する）。"""
    chunks = []
    current = ''
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ''
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit and current:
            chunks.append(current)
            current = ''
        current += line
    if current:
        chunks.append(current)
    return chunks


def _translate_chunk(session, chunk):
    if not chunk.strip():
        return chunk
    response = session.get(
        TRANSLATE_ENDPOINT,
        params={'client': 'gtx', 'sl': 'auto', 'tl': 'ja', 'dt': 't', 'q': chunk},
        timeout=(5, 20),
    )
    if response.status_code != 200:
        raise RuntimeError(f'HTTP {response.status_code}')
    payload = response.json()
    segments = payload[0] if payload else []
    return ''.join(seg[0] for seg in segments if seg and seg[0])


def translate_text_to_japanese(session, text):
    """本文を日本語へ翻訳する。塊ごとに並列実行し、順序は維持する。"""
    chunks = split_translation_chunks(text)
    if not chunks:
        return text
    if len(chunks) == 1:
        return _translate_chunk(session, chunks[0])
    with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as executor:
        return ''.join(executor.map(lambda c: _translate_chunk(session, c), chunks))


def readme_candidates(language):
    """表示言語に合うREADMEファイル名の候補（優先順）。"""
    if language == 'ja':
        return ['README.ja.md', 'README_ja.md', 'README-ja.md',
                'docs/README.ja.md', 'README.md']
    return ['README.md', 'README.en.md', 'README_en.md']


def fetch_readme_text(session, repo, language, token=''):
    """README本文を取得する。言語別ファイルがあればそちらを優先する。

    選択したリポジトリ分だけ遅延取得するので、API消費は最小限。
    見つからなければ None。
    """
    headers = {'Accept': 'application/vnd.github.raw+json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    for path in readme_candidates(language):
        url = f'https://api.github.com/repos/{repo}/contents/{path}'
        response = session.get(url, headers=headers, timeout=API_TIMEOUT)
        if response.status_code == 401 and token:
            # 無効トークンならトークン無しで再試行
            response = session.get(
                url, headers={'Accept': 'application/vnd.github.raw+json'},
                timeout=API_TIMEOUT)
        if response.status_code == 200:
            content = getattr(response, 'content', b'') or b''
            if isinstance(content, bytes):
                return content.decode('utf-8', errors='replace')
            return str(content)
        if response.status_code not in (404,):
            continue
    return None


class GitHubClient:
    """GitHub API取得ロジック（GUIから分離し、モックでテスト可能にする）。

    通常は releases の1リクエストだけで完結させる。リポジトリ基本情報は
    releases が空のとき（更新日時の表示に必要）だけ取得する。
    """

    def __init__(self, session=None, cache_path=None):
        self.session = session if session is not None else create_session()
        # ETagキャッシュ: 変更が無ければ304で済み、トークン有りの場合は
        # レート制限を消費しない。ディスクにも保存して再起動後も効かせる。
        self.cache_path = Path(cache_path) if cache_path else None
        self._cache = {}
        self._cache_lock = threading.Lock()
        self.rate_remaining = None
        self.rate_limit = None
        self._load_cache()

    def _load_cache(self):
        if not self.cache_path:
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                self._cache = {k: v for k, v in data.items()
                               if isinstance(v, dict) and 'etag' in v and 'payload' in v}
        except Exception:
            self._cache = {}

    def _save_cache(self):
        if not self.cache_path:
            return
        try:
            tmp = self.cache_path.with_suffix('.tmp')
            tmp.write_text(json.dumps(self._cache), encoding='utf-8')
            tmp.replace(self.cache_path)
        except Exception:
            pass

    def _fresh_cached_result(self, owner, name, config, max_age_seconds):
        """TTL内のキャッシュがあれば、APIを叩かずに結果を組み立てる。"""
        if not max_age_seconds:
            return None
        base = config['api_endpoint'] if config.get('use_proxy', False) \
            else config['fallback_endpoint']
        url = f"{base}/repos/{owner}/{name}/releases?per_page={RELEASES_PER_PAGE}"
        with self._cache_lock:
            cached = self._cache.get(url)
        if not cached or time.time() - cached.get('saved_at', 0) > max_age_seconds:
            return None
        payload = cached.get('payload')
        if not isinstance(payload, list) or not payload:
            return None
        releases = [_slim_release(r) for r in payload]
        latest = releases[0]
        return {
            'status': 'success',
            'name': name,
            'tag_name': latest['tag_name'],
            'published_at': latest['published_at'],
            'body': latest['body'],
            'prerelease': latest['prerelease'],
            'draft': latest['draft'],
            'assets': latest['assets'],
            'releases': releases,
            'from_cache': True,
        }

    def fetch_repository_data(self, repo, config, cache_max_age=0):
        """1リポジトリ分を取得する。プロキシ→直接のフォールバック付き。"""
        parts = repo.split('/')
        if len(parts) != 2 or not all(parts):
            return {'status': 'error', 'error': f'Invalid repository: {repo}'}
        owner, name = parts

        cached_result = self._fresh_cached_result(owner, name, config, cache_max_age)
        if cached_result is not None:
            return cached_result

        if config.get('use_proxy', False):
            try:
                return self._fetch_from(
                    config['api_endpoint'], owner, name,
                    self._headers(config, via_proxy=True),
                    allow_fallback=True,
                )
            except _FallbackNeeded:
                print(f"プロキシ経由に失敗、直接アクセスへフォールバック: {repo}")

        result = self._fetch_from(
            config['fallback_endpoint'], owner, name,
            self._headers(config, via_proxy=False),
            allow_fallback=False,
        )
        # 401 = トークンが無効・期限切れの可能性が高い。公開リポジトリは
        # トークン無しでも取得できるので、最後にトークン無しで再試行する。
        if (result.get('status') == 'error'
                and 'HTTP 401' in result.get('error', '')
                and self._token(config)):
            print(f"トークンが無効な可能性（401）。トークン無しで再試行: {repo}")
            no_token_config = dict(config, personal_token='')
            retry = self._fetch_from(
                config['fallback_endpoint'], owner, name,
                self._headers(no_token_config, via_proxy=False),
                allow_fallback=False,
            )
            if retry.get('status') == 'success':
                retry['warning'] = 'token_invalid'
                return retry
        return result

    @staticmethod
    def _token(config):
        # iniや設定画面からの引用符・空白混入で401にならないよう整える
        return (config.get('personal_token') or '').strip().strip('"').strip("'").strip()

    @classmethod
    def _headers(cls, config, via_proxy):
        token = cls._token(config)
        if via_proxy:
            headers = {'Accept': 'application/json'}
            if token:
                headers['X-GitHub-Token'] = token
        else:
            headers = {'Accept': 'application/vnd.github.v3+json'}
            if token:
                headers['Authorization'] = f"Bearer {token}"
        return headers

    def _get_json(self, url, headers, allow_fallback):
        """(status_code, json) を返す。

        403/429 と接続失敗（接続エラー・タイムアウト）のときだけ
        _FallbackNeeded を送出し、それ以外はフォールバックしない。
        """
        request_headers = dict(headers)
        with self._cache_lock:
            cached = self._cache.get(url)
        if cached:
            request_headers['If-None-Match'] = cached['etag']
        try:
            response = self.session.get(url, headers=request_headers,
                                        timeout=API_TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as e:
            if allow_fallback:
                raise _FallbackNeeded(str(e))
            raise _FetchError(str(e))
        except requests.RequestException as e:
            raise _FetchError(str(e))

        resp_headers = getattr(response, 'headers', {}) or {}
        try:
            if resp_headers.get('X-RateLimit-Remaining') is not None:
                self.rate_remaining = int(resp_headers['X-RateLimit-Remaining'])
            if resp_headers.get('X-RateLimit-Limit') is not None:
                self.rate_limit = int(resp_headers['X-RateLimit-Limit'])
        except (TypeError, ValueError):
            pass

        if response.status_code == 304 and cached:
            return 200, cached['payload']

        if allow_fallback and response.status_code in (401, 403, 429):
            raise _FallbackNeeded(f'HTTP {response.status_code}')

        if response.status_code != 200:
            return response.status_code, None
        try:
            payload = response.json()
        except ValueError as e:
            raise _FetchError(f'Invalid JSON response: {e}')
        etag = resp_headers.get('ETag') or resp_headers.get('etag')
        if etag:
            with self._cache_lock:
                self._cache[url] = {'etag': etag, 'payload': payload,
                                    'saved_at': time.time()}
                self._save_cache()
        return 200, payload

    def _fetch_from(self, base_url, owner, name, headers, allow_fallback):
        try:
            releases_url = (
                f"{base_url}/repos/{owner}/{name}/releases"
                f"?per_page={RELEASES_PER_PAGE}"
            )
            status, payload = self._get_json(releases_url, headers, allow_fallback)
            if status == 404:
                return {'status': 'not_found', 'error': 'Repository not found'}
            if status != 200:
                return {'status': 'error',
                        'error': f'Failed to fetch releases: HTTP {status}'}
            if not isinstance(payload, list):
                return {'status': 'error', 'error': 'Unexpected releases response'}

            releases = [_slim_release(r) for r in payload]
            if releases:
                latest = releases[0]
                return {
                    'status': 'success',
                    'name': name,
                    'tag_name': latest['tag_name'],
                    'published_at': latest['published_at'],
                    'body': latest['body'],
                    'prerelease': latest['prerelease'],
                    'draft': latest['draft'],
                    'assets': latest['assets'],
                    'releases': releases,
                }

            # リリースが無い場合のみ、更新日時表示のために基本情報を取得する
            repo_url = f"{base_url}/repos/{owner}/{name}"
            status, repo_data = self._get_json(repo_url, headers, allow_fallback)
            if status == 404:
                return {'status': 'not_found', 'error': 'Repository not found'}
            if status != 200:
                return {'status': 'error', 'error': f'HTTP {status}'}
            return {
                'status': 'success',
                'name': name,
                'tag_name': 'No releases',
                'published_at': repo_data.get('updated_at', ''),
                'body': 'No releases available',
                'prerelease': False,
                'draft': False,
                'assets': [],
                'releases': [],
            }
        except _FallbackNeeded:
            raise
        except _FetchError as e:
            return {'status': 'error', 'error': str(e)}


def fetch_repositories_parallel(repos, fetch_one, max_workers=MAX_PARALLEL_FETCHES,
                                on_result=None):
    """リポジトリを並列取得する。

    完了したものから on_result(repo, data) を呼び（逐次UI反映用）、
    戻り値の辞書は設定順（repos の順）を維持する。
    """
    results = {}
    if not repos:
        return results
    workers = max(1, min(max_workers, len(repos)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_repo = {executor.submit(fetch_one, repo): repo for repo in repos}
        for future in as_completed(future_to_repo):
            repo = future_to_repo[future]
            try:
                data = future.result()
            except Exception as e:  # fetch_one側で処理しきれなかった例外
                data = {'status': 'error', 'error': str(e)}
            results[repo] = data
            if on_result is not None:
                on_result(repo, data)
    return {repo: results[repo] for repo in repos if repo in results}


class GitHubRepoManager:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("RelDeck - GitHub リリースマネージャー")
        self.root.geometry("1100x780")
        self.root.minsize(900, 650)
        
        # ウィンドウを画面中央に配置
        self.root.update_idletasks()
        x = (self.root.winfo_screenwidth() - 1100) // 2
        y = (self.root.winfo_screenheight() - 780) // 2
        self.root.geometry(f"1100x780+{x}+{y}")
        
        # アプリケーションアイコンを設定
        self.setup_application_icon()
        
        # 実行ファイルの実際の場所を取得（PyInstaller対応）
        self.app_dir = self.get_app_directory()
        
        # 設定ファイルとダウンロードディレクトリのパス
        # PyInstaller環境では一時ディレクトリから設定ファイルを読み込み、
        # ユーザーディレクトリに保存する
        if getattr(sys, 'frozen', False):
            # ビルド版：リソースファイルは一時ディレクトリから読み込み
            self.config_template_path = self.get_resource_path("repositories.ini")
            # ユーザー設定は実行ファイルと同じ場所に保存
            self.config_file = self.app_dir / "repositories.ini"
        else:
            # 開発版：同じディレクトリの設定ファイルを使用
            self.config_template_path = self.app_dir / "repositories.ini"
            self.config_file = self.app_dir / "repositories.ini"
        
        self.download_dir = self.app_dir / "downloads"
        
        # アプリケーション設定
        self.config = {
            'api_endpoint': 'https://0d51831a.github-repo-manager-api.pages.dev/api/github',  # Cloudflare Workers プロキシ
            'fallback_endpoint': 'https://api.github.com',  # フォールバック
            'personal_token': '',
            'language': 'ja',
            'repositories': [],
            'use_proxy': False  # 配布向けにデフォルトは直接接続（制限は使い手ごと）
        }
        
        # 現在の状態
        self.current_language = 'ja'
        self.repository_data = {}
        self.selected_repository = None

        # API取得（Sessionはアプリ全体で1つを使い回す）
        self.client = GitHubClient(cache_path=self.app_dir / 'api_cache.json')
        self.session = self.client.session
        # refreshの世代管理：古い取得結果が新しい結果を上書きしないようにする
        self._refresh_generation = 0
        self._refresh_in_progress = False
        self._repo_row_ids = {}
        # リリースノート翻訳の状態
        self._notes_original = ''
        self._notes_key = None
        self._notes_showing_translated = False
        self._translation_cache = {}
        self._translating = False
        self._notes_mode = 'notes'  # 'notes' | 'readme'
        self._readme_cache = {}
        
        # 多言語対応
        self.translations = {
            'ja': {
                'app_title': 'RelDeck - GitHub リリースマネージャー',
                'refresh': '更新',
                'settings': '設定',
                'repository': 'リポジトリ',
                'release': 'リリース',
                'version': 'バージョン',
                'updated': '更新日時',
                'status': 'ステータス',
                'downloads_title': 'ダウンロード可能ファイル',
                'filename': 'ファイル名',
                'size': 'サイズ',
                'dl_count': 'DL数',
                'open_folder': 'フォルダを開く',
                'release_notes': 'リリースノート',
                'settings_title': '設定',
                'repositories_management': 'リポジトリ',
                'api_settings': 'API設定',
                'personal_token': '個人アクセストークン',
                'add': '追加',
                'remove': '削除',
                'save': '保存',
                'cancel': 'キャンセル',
                'success': '正常',
                'error': 'エラー',
                'not_found': '見つかりません',
                'loading': '読み込み中...',
                'no_data': 'データがありません',
                'latest': 'Latest',
                'pre': 'Pre',
                'draft': 'Draft',
                'language_changed': '言語変更',
                'language_changed_message': '言語を変更しました。',
                'menu_file': 'ファイル',
                'menu_view': '表示',
                'menu_help': 'ヘルプ',
                'language': '言語',
                'about': 'このアプリについて',
                'exit': '終了',
                'repositories': 'リポジトリ一覧',
                'release_info': 'リリース情報',  
                'files': 'ファイル',
                'download': 'ダウンロード',
                'repositories_management': 'リポジトリ',
                'downloads_title': 'ダウンロード可能ファイル',
                'no_repositories_info': 'リポジトリが設定されていません。設定からリポジトリを追加してください。',
                'download_confirm_title': 'ダウンロード確認',
                'download_confirm_message': 'をダウンロードしますか？',
                'download_complete_title': 'ダウンロード完了',
                'download_complete_message': 'ファイルをダウンロードしました',
                'download_error_title': 'ダウンロードエラー',
                'download_error_message': 'ダウンロードに失敗しました',
                'translate_to_japanese': '日本語に翻訳',
                'show_original': '原文を表示',
                'translating': '翻訳中...',
                'translation_failed': '翻訳に失敗しました'
            },
            'en': {
                'app_title': 'RelDeck - GitHub Release Manager',
                'refresh': 'Refresh',
                'settings': 'Settings',
                'repository': 'Repository',
                'release': 'Release',
                'version': 'Version',
                'updated': 'Updated',
                'status': 'Status',
                'downloads_title': 'Available Downloads',
                'filename': 'Filename',
                'size': 'Size',
                'dl_count': 'Downloads',
                'open_folder': 'Open Folder',
                'release_notes': 'Release Notes',
                'settings_title': 'Settings',
                'repositories_management': 'Repository Management',
                'api_settings': 'API Settings',
                'personal_token': 'Personal Access Token',
                'add': 'Add',
                'remove': 'Remove',
                'save': 'Save',
                'cancel': 'Cancel',
                'success': 'Success',
                'error': 'Error',
                'not_found': 'Not Found',
                'loading': 'Loading...',
                'no_data': 'No data available',
                'latest': 'Latest',
                'pre': 'Pre',
                'draft': 'Draft',
                'language_changed': 'Language Changed',
                'language_changed_message': 'Language has been changed.',
                'menu_file': 'File',
                'menu_view': 'View',
                'menu_help': 'Help',
                'language': 'Language',
                'about': 'About',
                'exit': 'Exit',
                'repositories': 'Repository List',
                'release_info': 'Release Info',
                'files': 'Files',
                'download': 'Download',
                'repositories_management': 'Repository Management',
                'downloads_title': 'Available Downloads',
                'no_repositories_info': 'No repositories configured. Please add repositories in Settings.',
                'download_confirm_title': 'Download Confirmation',
                'download_confirm_message': '?',  # Will be inserted after filename
                'download_complete_title': 'Download Complete',
                'download_complete_message': 'File downloaded successfully',
                'download_error_title': 'Download Error',
                'download_error_message': 'Download failed',
                'translate_to_japanese': 'Translate to Japanese',
                'show_original': 'Show original',
                'translating': 'Translating...',
                'translation_failed': 'Translation failed'
            }
        }
        
        # デバッグ情報出力
        self.print_debug_info()
        
        # 設定を読み込み
        self.load_config()
        
        # UIを作成
        self.setup_ui()
        
        # 初期データを取得（15分以内のキャッシュがあればAPIを叩かない）
        self.refresh_data(cache_max_age=900)

    def t(self, key):
        """多言語対応の翻訳関数"""
        return self.translations[self.current_language].get(key, key)
    
    def get_app_directory(self):
        """実行ファイルの実際のディレクトリを取得（PyInstaller対応）"""
        if getattr(sys, 'frozen', False):
            # PyInstallerで実行ファイル化されている場合
            # sys.executable が実際の .exe ファイルのパス
            return Path(sys.executable).parent
        else:
            # 開発環境（通常のPythonスクリプト実行）
            return Path(__file__).parent
    
    def get_resource_path(self, relative_path):
        """PyInstaller対応のリソースファイルパス取得"""
        if getattr(sys, 'frozen', False):
            # PyInstallerで実行ファイル化されている場合
            # 一時ディレクトリ内のリソースファイルを参照
            if hasattr(sys, '_MEIPASS'):
                return Path(sys._MEIPASS) / relative_path
            else:
                # フォールバック：実行ファイルと同じディレクトリ
                return Path(sys.executable).parent / relative_path
        else:
            # 開発環境
            return Path(__file__).parent / relative_path
    
    def show_custom_dialog(self, title, message, dialog_type="info"):
        """シンプルなダイアログをアプリケーション中央に表示"""
        # ダイアログウィンドウを作成
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()
        
        # ダイアログ種類別のサイズ調整
        if "URL補正" in title:
            dialog_width = 450
            dialog_height = 160
        elif "ダウンロード確認" in title or dialog_type == "question":
            # ダウンロード確認ダイアログは幅を広く、ボタンが見えるように高さも確保
            dialog_width = 400
            dialog_height = 140
        else:
            # シンプルなダイアログサイズ
            dialog_width = 300
            dialog_height = 120
        
        # 親ウィンドウの中央に配置
        parent_x = self.root.winfo_rootx()
        parent_y = self.root.winfo_rooty()
        parent_width = self.root.winfo_width()
        parent_height = self.root.winfo_height()
        
        # 中央座標を計算
        center_x = parent_x + (parent_width - dialog_width) // 2
        center_y = parent_y + (parent_height - dialog_height) // 2
        
        dialog.geometry(f"{dialog_width}x{dialog_height}+{center_x}+{center_y}")
        
        # シンプルな背景色
        dialog.configure(bg='white')
        
        # メインフレーム
        main_frame = ttk.Frame(dialog, padding=15)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # メッセージ（ダイアログタイプ別の調整）
        if "ダウンロード確認" in title:
            message_label = tk.Label(main_frame, text=message, font=('Arial', 10, 'bold'), 
                                    bg='#f0f8ff', wraplength=350, justify=tk.CENTER)
            message_label.pack(pady=(10, 20))
        elif "URL補正" in title:
            message_label = tk.Label(main_frame, text=message, font=('Arial', 10), 
                                    bg='#e8f4fd', wraplength=400, justify=tk.CENTER)
            message_label.pack(pady=(10, 15))
        else:
            message_label = tk.Label(main_frame, text=message, font=('Arial', 10), 
                                    bg='white', wraplength=250, justify=tk.CENTER)
            message_label.pack(pady=(10, 15))
        
        # ボタンフレーム
        button_frame = ttk.Frame(main_frame)
        button_frame.pack()
        
        # 結果を格納する変数
        result = [None]
        
        def on_ok():
            result[0] = True
            dialog.destroy()
        
        def on_cancel():
            result[0] = False
            dialog.destroy()
        
        if dialog_type == "question":
            # Yes/No ボタン（多言語対応）
            yes_text = "はい" if self.current_language == 'ja' else "Yes"
            no_text = "いいえ" if self.current_language == 'ja' else "No"
            
            # ボタン変数を初期化
            yes_button = None
            no_button = None
            
            # ダウンロード確認ダイアログの場合はボタンを大きく、間隔を広く
            if "ダウンロード確認" in title:
                yes_button = ttk.Button(button_frame, text=yes_text, command=on_ok, width=8)
                no_button = ttk.Button(button_frame, text=no_text, command=on_cancel, width=8)
                yes_button.pack(side=tk.LEFT, padx=10)
                no_button.pack(side=tk.LEFT, padx=10)
            else:
                yes_button = ttk.Button(button_frame, text=yes_text, command=on_ok)
                no_button = ttk.Button(button_frame, text=no_text, command=on_cancel)
                yes_button.pack(side=tk.LEFT, padx=5)
                no_button.pack(side=tk.LEFT, padx=5)
        else:
            # OK ボタンのみ（URL補正の場合は分かりやすいテキストに）
            button_text = "OK" if "URL補正" not in title else "了解"
            ttk.Button(button_frame, text=button_text, command=on_ok).pack()
        
        # ダイアログを前面に表示（より確実に）
        dialog.lift()
        dialog.focus_force()
        dialog.attributes('-topmost', True)
        
        # ダイアログタイプ別の背景色設定
        if "URL補正" in title:
            dialog.configure(bg='#e8f4fd')  # 薄い青色の背景
        elif "ダウンロード確認" in title:
            dialog.configure(bg='#f0f8ff')  # 薄いアリスブルーの背景
            
        # 少し待ってからtopmost属性を解除（他のウィンドウの邪魔にならないように）
        dialog.after(200, lambda: dialog.attributes('-topmost', False))
        
        # キーボード操作の設定
        if dialog_type == "question":
            # ダウンロード確認ダイアログではEscでキャンセル、Enterで確認
            dialog.bind('<Return>', lambda e: on_ok())
            dialog.bind('<Escape>', lambda e: on_cancel())
            # ダウンロード確認の場合はデフォルトフォーカスをNoボタンに（安全のため）
            if "ダウンロード確認" in title and no_button:
                dialog.after(100, lambda: no_button.focus_set())
        else:
            # 通常ダイアログではEnterとEscでOK
            dialog.bind('<Return>', lambda e: on_ok())
            dialog.bind('<Escape>', lambda e: on_ok())
        
        # ダイアログが閉じるまで待機
        dialog.wait_window()
        
        return result[0] if result[0] is not None else True
    
    def show_info(self, title, message):
        """情報ダイアログを中央に表示"""
        return self.show_custom_dialog(title, message, "info")
    
    def show_error(self, title, message):
        """エラーダイアログを中央に表示"""
        return self.show_custom_dialog(title, message, "error")
    
    def ask_yes_no(self, title, message):
        """確認ダイアログを中央に表示"""
        return self.show_custom_dialog(title, message, "question")

    def setup_application_icon(self):
        """アプリケーションアイコンを設定"""
        try:
            # 複数の方法でアイコンを設定
            icon_set = False
            
            # 1. ICOファイルを試す（Windowsに最適）
            ico_path = self.get_resource_path("github_icon.ico")
            if ico_path.exists():
                try:
                    self.root.iconbitmap(str(ico_path))
                    print(f"✅ ICOアイコンを設定: {ico_path}")
                    icon_set = True
                except Exception as e:
                    print(f"⚠️  ICOアイコン設定失敗: {e}")
            
            # 2. 埋め込みアイコンを試す
            if not icon_set:
                try:
                    from embedded_icon import get_icon_photoimage
                    icon_image = get_icon_photoimage()
                    
                    if icon_image:
                        self.root.iconphoto(True, icon_image)
                        self.icon_image = icon_image  # ガベージコレクション防止
                        print("✅ 埋め込みアイコンを設定")
                        icon_set = True
                except ImportError:
                    print("⚠️  embedded_icon.py が見つかりません")
                except Exception as e:
                    print(f"⚠️  埋め込みアイコン設定失敗: {e}")
            
            # 3. PNGファイルを試す（フォールバック）
            if not icon_set:
                png_path = self.get_resource_path("github_icon.png")
                if png_path.exists():
                    try:
                        icon_image = tk.PhotoImage(file=str(png_path))
                        self.root.iconphoto(True, icon_image)
                        self.icon_image = icon_image
                        print(f"✅ PNGアイコンを設定: {png_path}")
                        icon_set = True
                    except Exception as e:
                        print(f"⚠️  PNGアイコン設定失敗: {e}")
            
            if not icon_set:
                print("⚠️  すべてのアイコン設定方法が失敗しました。システムデフォルトを使用します。")
                
        except Exception as e:
            print(f"❌ アイコン設定エラー: {e}")
            print("システムデフォルトアイコンを使用します。")
        
        # アプリケーション終了時の処理を設定
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def on_closing(self):
        """アプリケーション終了時の処理"""
        # 枠の境界位置を覚えて次回も同じ配分で開く
        try:
            self.config['sash0'] = self.paned.sashpos(0)
            self.config['sash1'] = self.paned.sashpos(1)
        except Exception:
            pass
        # 現在の設定を保存
        self.save_config()
        # ウィンドウを閉じる
        self.root.destroy()

    def setup_ui(self):
        """UIを構築"""
        # メインフレーム
        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # ヘッダーフレーム
        header_frame = ttk.Frame(main_frame)
        header_frame.pack(fill=tk.X, pady=(0, 10))
        

        
        # API残量表示（左側）
        self.rate_label = ttk.Label(header_frame, text='')
        self.rate_label.pack(side=tk.LEFT)

        # ヘッダーボタン
        button_frame = ttk.Frame(header_frame)
        button_frame.pack(side=tk.RIGHT)
        
        # 言語選択
        self.language_var = tk.StringVar(value=self.current_language)
        language_combo = ttk.Combobox(button_frame, textvariable=self.language_var,
                                     values=['ja', 'en'], width=5, state='readonly')
        language_combo.pack(side=tk.RIGHT, padx=(0, 5))
        language_combo.bind('<<ComboboxSelected>>', self.change_language)
        
        # 設定ボタン
        settings_btn = ttk.Button(button_frame, text=self.t('settings'),
                                 command=self.open_settings)
        settings_btn.pack(side=tk.RIGHT, padx=(0, 5))
        
        # 更新ボタン
        refresh_btn = ttk.Button(button_frame, text=self.t('refresh'),
                               command=self.refresh_data)
        refresh_btn.pack(side=tk.RIGHT, padx=(0, 5))
        
        # パンドウィンドウでレイアウト分割
        paned = ttk.PanedWindow(main_frame, orient=tk.VERTICAL)
        self.paned = paned
        paned.pack(fill=tk.BOTH, expand=True)
        
        # 上部: リポジトリテーブル（125px/24%の比率）
        self.repo_frame = ttk.LabelFrame(paned, text=self.t('repositories_management'), padding=10)
        paned.add(self.repo_frame, weight=2)
        
        # リポジトリテーブル
        self.setup_repository_table(self.repo_frame)
        
        # 中部: リリースノート（250px/48%の比率）
        self.notes_frame = ttk.LabelFrame(paned, text=self.t('release_notes'), padding=10)
        paned.add(self.notes_frame, weight=3)
        
        # リリースノートのヘッダー（翻訳ボタン）
        notes_header = ttk.Frame(self.notes_frame)
        notes_header.pack(fill=tk.X, pady=(0, 5))
        self.notes_mode_btn = ttk.Button(
            notes_header, text=self.t('release_notes'),
            command=lambda: self.set_notes_mode('notes'), state=tk.DISABLED)
        self.notes_mode_btn.pack(side=tk.LEFT, padx=(0, 5))
        self.readme_mode_btn = ttk.Button(
            notes_header, text='README',
            command=lambda: self.set_notes_mode('readme'))
        self.readme_mode_btn.pack(side=tk.LEFT)
        self.translate_btn = ttk.Button(
            notes_header, text=self.t('translate_to_japanese'),
            command=self.toggle_notes_translation, state=tk.DISABLED)
        self.translate_btn.pack(side=tk.RIGHT)

        # リリースノート
        self.notes_text = scrolledtext.ScrolledText(self.notes_frame, height=10, 
                                                   wrap=tk.WORD, state=tk.DISABLED)
        self.notes_text.pack(fill=tk.BOTH, expand=True)
        
        # 下部: ダウンロードファイル（150px/29%の比率）
        download_frame_container = ttk.Frame(paned)
        paned.add(download_frame_container, weight=2)
        
        # ダウンロードファイルのヘッダー
        download_header = ttk.Frame(download_frame_container)
        download_header.pack(fill=tk.X, pady=(0, 5))
        
        self.download_title_label = ttk.Label(download_header, text=self.t('downloads_title'),
                 font=('Arial', 12, 'bold'))
        self.download_title_label.pack(side=tk.LEFT)
        
        ttk.Button(download_header, text=self.t('open_folder'),
                  command=self.open_download_folder).pack(side=tk.RIGHT)
        
        download_frame = ttk.Frame(download_frame_container)
        download_frame.pack(fill=tk.BOTH, expand=True)
        
        # ダウンロードテーブル
        self.setup_download_table(download_frame)
        self.root.after(150, self._restore_sash_positions)

    def _restore_sash_positions(self):
        try:
            sash0 = int(self.config.get('sash0', 0) or 0)
            sash1 = int(self.config.get('sash1', 0) or 0)
            if sash0 > 80:
                self.paned.sashpos(0, sash0)
            if sash1 > sash0 + 80:
                self.paned.sashpos(1, sash1)
        except Exception:
            pass

    def setup_repository_table(self, parent):
        """リポジトリテーブルを設定"""
        # テーブルフレーム
        table_frame = ttk.Frame(parent)
        table_frame.pack(fill=tk.BOTH, expand=True)
        
        # Treeview
        columns = ('repository', 'release', 'version', 'updated', 'status')
        self.repo_tree = ttk.Treeview(table_frame, columns=columns, show='headings', height=7)
        
        # ヘッダー設定
        self.repo_tree.heading('repository', text=self.t('repository'))
        self.repo_tree.heading('release', text=self.t('release'))
        self.repo_tree.heading('version', text=self.t('version'))
        self.repo_tree.heading('updated', text=self.t('updated'))
        self.repo_tree.heading('status', text=self.t('status'))
        
        # カラム幅設定
        self.repo_tree.column('repository', width=200, anchor='w')
        self.repo_tree.column('release', width=150, anchor='center')
        self.repo_tree.column('version', width=120, anchor='center')
        self.repo_tree.column('updated', width=150, anchor='e')
        self.repo_tree.column('status', width=100, anchor='e')
        
        # スクロールバー
        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.repo_tree.yview)
        self.repo_tree.configure(yscrollcommand=scrollbar.set)
        
        # パック
        self.repo_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        # 選択イベント
        self.repo_tree.bind('<<TreeviewSelect>>', self.on_repository_select)
        # ダブルクリックイベント（GitHubブラウザで開く）
        self.repo_tree.bind('<Double-1>', self.on_repository_double_click)
        # バージョン列クリックイベント（バージョン切り替えメニュー） - 優先度高
        self.repo_tree.bind('<Button-1>', self.on_version_column_click, add='+')
        # マウスオーバーイベント（カーソル変更）
        self.repo_tree.bind('<Motion>', self.on_mouse_motion)
        
        # Treeviewのスタイル設定（バージョン列のクリック可能性を視覚的に示す）
        style = ttk.Style()
        # ホバー時の色を設定
        style.map('Treeview', 
                 background=[('selected', '#0078d4')],
                 foreground=[('selected', 'white')])

    def setup_download_table(self, parent):
        """ダウンロードテーブルを設定"""
        # テーブルフレーム
        table_frame = ttk.Frame(parent)
        table_frame.pack(fill=tk.BOTH, expand=True)
        
        # Treeview
        columns = ('filename', 'size', 'downloads', 'updated')
        self.download_tree = ttk.Treeview(table_frame, columns=columns, show='headings', height=5)
        
        # ヘッダー設定
        self.download_tree.heading('filename', text=self.t('filename'))
        self.download_tree.heading('size', text=self.t('size'))
        self.download_tree.heading('downloads', text=self.t('dl_count'))
        self.download_tree.heading('updated', text=self.t('updated'))
        
        # カラム幅設定
        self.download_tree.column('filename', width=300, anchor='w')
        self.download_tree.column('size', width=100, anchor='e')
        self.download_tree.column('downloads', width=80, anchor='e')
        self.download_tree.column('updated', width=150, anchor='e')
        
        # スクロールバー
        scrollbar2 = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.download_tree.yview)
        self.download_tree.configure(yscrollcommand=scrollbar2.set)
        
        # パック
        self.download_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar2.pack(side=tk.RIGHT, fill=tk.Y)
        
        # ダブルクリックでダウンロード
        self.download_tree.bind('<Double-1>', self.download_file)

    def load_config(self):
        """設定ファイルを読み込み"""
        print(f"設定ファイル読み込み: {self.config_file}")
        
        # PyInstaller環境で設定ファイルが存在しない場合、テンプレートからコピー
        if not self.config_file.exists() and getattr(sys, 'frozen', False):
            print("PyInstaller環境：テンプレート設定ファイルからコピー中...")
            try:
                if hasattr(self, 'config_template_path') and self.config_template_path.exists():
                    import shutil
                    # 設定ファイルの親ディレクトリを作成
                    self.config_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(self.config_template_path), str(self.config_file))
                    print(f"テンプレート設定ファイルをコピー: {self.config_template_path} -> {self.config_file}")
                else:
                    print("テンプレート設定ファイルが見つかりません。デフォルト設定を作成します。")
                    self.create_default_config()
            except Exception as e:
                print(f"設定ファイルコピーエラー: {e}")
                self.create_default_config()
        
        if self.config_file.exists():
            config = configparser.ConfigParser()
            config.read(self.config_file, encoding='utf-8')
            
            if 'settings' in config:
                settings = config['settings']
                self.config['personal_token'] = settings.get('personal_token', '')
                self.config['use_proxy'] = settings.getboolean('use_proxy', False)
                self.config['sash0'] = settings.getint('sash0', 0)
                self.config['sash1'] = settings.getint('sash1', 0)
                self.config['language'] = settings.get('language', 'ja')
                self.current_language = self.config['language']
                print(f"設定読み込み: 言語={self.current_language}, トークン={'有' if self.config['personal_token'] else '無'}")
            
            if 'repositories' in config:
                repos = config['repositories']
                self.config['repositories'] = [repos[key] for key in repos]
                print(f"リポジトリ読み込み: {len(self.config['repositories'])} 個: {self.config['repositories']}")
            else:
                print("リポジトリ設定が見つかりません")
        else:
            print("設定ファイルが存在しません。デフォルト設定を作成します。")
            self.create_default_config()
    
    def create_default_config(self):
        """デフォルト設定ファイルを作成"""
        print("デフォルト設定ファイルを作成中...")
        self.config['repositories'] = list(DEFAULT_REPOSITORIES)
        self.config['personal_token'] = ''
        self.config['language'] = 'ja'
        self.current_language = 'ja'
        self.save_config()
        print("デフォルト設定ファイルを作成しました")
    
    def print_debug_info(self):
        """デバッグ情報を出力"""
        print("=== RelDeck Debug Info ===")
        print(f"sys.frozen: {getattr(sys, 'frozen', False)}")
        print(f"sys.executable: {sys.executable}")
        if hasattr(sys, '_MEIPASS'):
            print(f"sys._MEIPASS: {sys._MEIPASS}")
        print(f"__file__: {__file__}")
        print(f"app_dir: {self.app_dir}")
        print(f"config_file: {self.config_file}")
        print(f"download_dir: {self.download_dir}")
        if hasattr(self, 'config_template_path'):
            print(f"config_template_path: {self.config_template_path}")
        print("=" * 50)

    def save_config(self):
        """設定ファイルを保存"""
        config = configparser.ConfigParser()
        
        config['settings'] = {
            'personal_token': self.config['personal_token'],
            'language': self.config['language'],
            'use_proxy': str(bool(self.config.get('use_proxy', False))).lower(),
            'sash0': str(int(self.config.get('sash0', 0) or 0)),
            'sash1': str(int(self.config.get('sash1', 0) or 0))
        }
        
        config['repositories'] = {}
        for i, repo in enumerate(self.config['repositories'], 1):
            config['repositories'][f'repo{i}'] = repo
        
        # ディレクトリを作成
        self.config_file.parent.mkdir(exist_ok=True)
        
        with open(self.config_file, 'w', encoding='utf-8') as f:
            config.write(f)

    def change_language(self, event=None):
        """言語を変更"""
        new_lang = self.language_var.get()
        if new_lang != self.current_language:
            self.current_language = new_lang
            self.config['language'] = new_lang
            self.save_config()  # 設定を保存
            self.update_ui_texts()  # UIテキストをリアルタイム更新
            self.show_info(
                self.translations[self.current_language]["language_changed"],
                self.translations[self.current_language]["language_changed_message"]
            )
    
    def update_ui_texts(self):
        """UI要素のテキストをリアルタイム更新"""
        t = self.translations[self.current_language]
        
        # ウィンドウタイトル
        self.root.title(t["app_title"])
        
        # テーブルヘッダーの更新
        if hasattr(self, 'repo_tree'):
            self.repo_tree.heading('repository', text=t['repository'])
            self.repo_tree.heading('release', text=t['release'])
            self.repo_tree.heading('version', text=t['version'])
            self.repo_tree.heading('updated', text=t['updated'])
            self.repo_tree.heading('status', text=t['status'])
        
        if hasattr(self, 'download_tree'):
            self.download_tree.heading('filename', text=t['filename'])
            self.download_tree.heading('size', text=t['size'])
            self.download_tree.heading('downloads', text=t['dl_count'])
            self.download_tree.heading('updated', text=t['updated'])
        
        # フレームラベル
        if hasattr(self, 'repo_frame'):
            self.repo_frame.config(text=t['repositories_management'])
        if hasattr(self, 'notes_frame'):
            self.notes_frame.config(text=t['release_notes'])
        if hasattr(self, 'download_title_label'):
            self.download_title_label.config(text=t['downloads_title'])
        
        # ボタンテキスト更新（再帰的に全てのボタンを更新）
        self.update_button_texts_recursive(self.root, t)
        
        # テーブルデータの再表示（言語に依存する部分を更新）
        if hasattr(self, 'repository_data') and self.repository_data:
            self.update_repository_display()
            if hasattr(self, 'selected_repository') and self.selected_repository:
                self.update_download_display()
                self.update_release_notes()
    
    def update_button_texts_recursive(self, widget, translations):
        """再帰的にボタンテキストを更新"""
        try:
            for child in widget.winfo_children():
                # ボタン（tk.ButtonとttK.Button両方に対応）
                if isinstance(child, (tk.Button, ttk.Button)):
                    try:
                        current_text = child.cget("text")
                        # ボタンテキストのマッピング
                        if "更新" in current_text or "Refresh" in current_text:
                            child.config(text=translations["refresh"])
                        elif "設定" in current_text or "Settings" in current_text:
                            child.config(text=translations["settings"])
                        elif "フォルダを開く" in current_text or "Open Folder" in current_text:
                            child.config(text=translations["open_folder"])
                        elif "追加" in current_text or "Add" in current_text:
                            child.config(text=translations["add"])
                        elif "削除" in current_text or "Remove" in current_text:
                            child.config(text=translations["remove"])
                        elif "保存" in current_text or "Save" in current_text:
                            child.config(text=translations["save"])
                        elif "キャンセル" in current_text or "Cancel" in current_text:
                            child.config(text=translations["cancel"])
                    except tk.TclError:
                        # ボタンがtextを持たない場合はスキップ
                        pass
                
                # 子ウィジェットに対して再帰的に処理
                if hasattr(child, 'winfo_children'):
                    self.update_button_texts_recursive(child, translations)
        except Exception as e:
            # エラーが発生しても処理を続ける
            print(f"ボタンテキスト更新エラー: {e}")
            pass

    def refresh_data(self, force=False, cache_max_age=0):
        """データを更新（並列取得・完了したものから逐次表示）。

        取得中に再度呼ばれた場合は二重実行を防ぐ。設定変更時のように
        進行中の取得を置き換える必要がある場合だけ force=True で呼ぶ。
        """
        if self._refresh_in_progress and not force:
            print("データ取得中のため、更新要求をスキップ")
            return False

        if not self.config['repositories']:
            # 進行中の古い取得結果が後から表示されないよう世代を進める
            self._refresh_generation += 1
            self._refresh_in_progress = False
            self.repository_data = {}
            self.selected_repository = None
            if hasattr(self, 'repo_tree'):
                for item in self.repo_tree.get_children():
                    self.repo_tree.delete(item)
                self._repo_row_ids = {}
            info_text = self.t('no_repositories_info') if hasattr(self, 'translations') else "リポジトリが設定されていません。設定からリポジトリを追加してください。"
            self.show_info("情報", info_text)
            return False

        self._refresh_generation += 1
        generation = self._refresh_generation
        self._refresh_in_progress = True

        # 取得中に設定が変わっても混ざらないようスナップショットを取る
        repos = list(self.config['repositories'])
        config_snapshot = dict(self.config)
        config_snapshot['repositories'] = repos
        self.repository_data = {}
        if self.selected_repository not in repos:
            self.selected_repository = None

        print(f"データ更新開始: {len(repos)} 個のリポジトリ")
        self.show_loading(repos)

        thread = threading.Thread(
            target=self._fetch_data_thread,
            args=(generation, repos, config_snapshot, cache_max_age),
        )
        thread.daemon = True
        thread.start()
        return True

    def show_loading(self, repos=None):
        """設定順にプレースホルダ行を置き、完了した行から差し替える。"""
        if repos is None:
            repos = list(self.config['repositories'])
        for item in self.repo_tree.get_children():
            self.repo_tree.delete(item)
        self._repo_row_ids = {}
        for repo in repos:
            row_id = self.repo_tree.insert(
                '', 'end', values=(repo, '', '', self.t('loading'), ''))
            self._repo_row_ids[repo] = row_id

    def _fetch_data_thread(self, generation, repos, config_snapshot, cache_max_age=0):
        """バックグラウンドで並列取得し、完了順にUIへ反映する。"""
        def fetch_one(repo):
            # 世代が古くなっていたら、まだ開始していない取得は行わない
            if generation != self._refresh_generation:
                return {'status': 'error', 'error': 'cancelled'}
            return self.client.fetch_repository_data(
                repo, config_snapshot, cache_max_age=cache_max_age)

        def on_result(repo, data):
            self.root.after(0, self._apply_fetch_result, generation, repo, data)

        try:
            fetch_repositories_parallel(repos, fetch_one, on_result=on_result)
        except Exception as e:
            self.root.after(0, self._on_fetch_error, generation, str(e))
        finally:
            self.root.after(0, self._finish_refresh, generation)

    def _apply_fetch_result(self, generation, repo, data):
        """UIスレッドで1件分の結果を反映（古い世代は捨てる）。"""
        if generation != self._refresh_generation:
            return
        self.repository_data[repo] = data
        row_id = self._repo_row_ids.get(repo)
        if row_id is not None and self.repo_tree.exists(row_id):
            self.repo_tree.item(row_id, values=self._repository_row_values(repo, data))
        else:
            self.update_repository_display()
        # 選択中のリポジトリが更新されたら詳細も追随させる
        if self.selected_repository == repo:
            self.update_download_display()
            self.update_release_notes()

    def _on_fetch_error(self, generation, message):
        if generation == self._refresh_generation:
            self.show_error("エラー", f"データ取得に失敗しました: {message}")

    def _finish_refresh(self, generation):
        if generation == self._refresh_generation:
            self._refresh_in_progress = False
        self._update_rate_label()

    def _update_rate_label(self):
        if not hasattr(self, 'rate_label'):
            return
        remaining = getattr(self.client, 'rate_remaining', None)
        limit = getattr(self.client, 'rate_limit', None)
        if remaining is None:
            self.rate_label.config(text='')
        elif limit:
            label = 'API残り' if self.current_language == 'ja' else 'API remaining'
            self.rate_label.config(text=f"{label}: {remaining:,} / {limit:,}")
        else:
            label = 'API残り' if self.current_language == 'ja' else 'API remaining'
            self.rate_label.config(text=f"{label}: {remaining:,}")

    def fetch_repository_data(self, repo, config=None):
        """GitHubからリポジトリデータを取得（プロキシ経由、失敗時は直接）。"""
        return self.client.fetch_repository_data(
            repo, config if config is not None else self.config)

    def _repository_row_values(self, repo, data):
        if data is None:
            return (repo, '', '', self.t('loading'), '')
        if data['status'] == 'success':
            release_type = self.get_release_type(data)
            version = data.get('tag_name', '-')
            # バージョン切り替え可能か判定（複数リリースがある場合）
            releases_count = len(data.get('releases', []))
            if releases_count > 1 and version != '-':
                version_display = f"{version} ▼"
            else:
                version_display = version
            updated = self.format_date(data.get('published_at'))
            status = self.t('success')
            if data.get('warning') == 'token_invalid':
                status += ' (token無効)' if self.current_language == 'ja' else ' (invalid token)'
        else:
            release_type = '-'
            version_display = '-'
            updated = '-'
            status = self.t('error') if data['status'] == 'error' else self.t('not_found')
        return (repo, release_type, version_display, updated, status)

    def update_repository_display(self):
        """リポジトリ表示を更新（表示順は設定順を維持）。"""
        for item in self.repo_tree.get_children():
            self.repo_tree.delete(item)
        self._repo_row_ids = {}
        for repo in self.config['repositories']:
            data = self.repository_data.get(repo)
            row_id = self.repo_tree.insert(
                '', 'end', values=self._repository_row_values(repo, data))
            self._repo_row_ids[repo] = row_id

    def get_release_type(self, data):
        """リリースタイプを取得"""
        if data.get('draft'):
            return self.t('draft')
        elif data.get('prerelease'):
            return self.t('pre')
        else:
            return self.t('latest')

    def format_date(self, date_str):
        """日付をフォーマット"""
        if not date_str:
            return '-'
        try:
            dt = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
            return dt.strftime('%Y/%m/%d %H:%M')
        except:
            return date_str

    def on_repository_select(self, event):
        """リポジトリ選択時の処理"""
        selection = self.repo_tree.selection()
        if not selection:
            return
        
        item = self.repo_tree.item(selection[0])
        repo = item['values'][0]
        
        if repo in self.repository_data:
            self.selected_repository = repo
            self.update_download_display()
            self.update_release_notes()
    
    def on_repository_double_click(self, event):
        """リポジトリダブルクリック時にGitHubブラウザで開く"""
        selection = self.repo_tree.selection()
        if not selection:
            return
        
        item = self.repo_tree.item(selection[0])
        repo = item['values'][0]
        
        if repo:
            github_url = f"https://github.com/{repo}"
            try:
                webbrowser.open(github_url)
            except Exception as e:
                self.show_error(
                    self.t('error'), 
                    f"Failed to open browser: {str(e)}"
                )
    
    def on_mouse_motion(self, event):
        """マウス移動時の処理（カーソル変更）"""
        try:
            region = self.repo_tree.identify_region(event.x, event.y)
            if region == "cell":
                column = self.repo_tree.identify_column(event.x)
                row_id = self.repo_tree.identify_row(event.y)
                
                # バージョン列（3番目の列、#3）でかつ▼が表示されている場合カーソルを変更
                if column == '#3' and row_id:
                    item = self.repo_tree.item(row_id)
                    version_text = item['values'][2] if len(item['values']) > 2 else ""
                    if "▼" in str(version_text):
                        self.repo_tree.config(cursor="hand2")
                        return  # カーソル設定後に処理終了
                    else:
                        self.repo_tree.config(cursor="")
                else:
                    self.repo_tree.config(cursor="")
            else:
                self.repo_tree.config(cursor="")
        except:
            self.repo_tree.config(cursor="")
    
    def on_version_column_click(self, event):
        """バージョン列クリック時の処理"""
        try:
            region = self.repo_tree.identify_region(event.x, event.y)
            if region != "cell":
                return
            
            column = self.repo_tree.identify_column(event.x)
            print(f"クリック検出: region={region}, column={column}")
            
            # バージョン列（3番目の列、#3）をクリックした場合
            if column == '#3':
                row_id = self.repo_tree.identify_row(event.y)
                if row_id:
                    item = self.repo_tree.item(row_id)
                    repo = item['values'][0]
                    version_text = item['values'][2] if len(item['values']) > 2 else ""
                    
                    print(f"バージョン列クリック: repo={repo}, version={version_text}")
                    
                    # ▼が表示されている場合のみプルダウンを表示
                    if "▼" in str(version_text) and repo in self.repository_data:
                        repo_data = self.repository_data[repo]
                        if repo_data['status'] == 'success':
                            releases_count = len(repo_data.get('releases', []))
                            print(f"バージョンドロップダウン表示: {repo}, {releases_count}個のリリース")
                            
                            # メインウィンドウ内の相対座標を計算
                            widget_x = self.repo_tree.winfo_rootx() + event.x
                            widget_y = self.repo_tree.winfo_rooty() + event.y
                            self.show_version_selector(repo, widget_x, widget_y)
                            return "break"  # イベント伝播を停止
                    else:
                        print(f"バージョンドロップダウン表示なし: ▼={('▼' in str(version_text))}, データ={repo in self.repository_data})")
        except Exception as e:
            print(f"バージョン列クリックエラー: {e}")
    
    def show_version_selector(self, repository, x, y):
        """バージョン選択ポップアップを表示"""
        repo_data = self.repository_data.get(repository)
        if not repo_data or repo_data['status'] != 'success':
            print(f"バージョン選択: リポジトリデータなし or エラー状態: {repository}")
            return
        
        releases = repo_data.get('releases', [])
        if not releases:
            print(f"バージョン選択: リリースデータなし: {repository}")
            return
        
        print(f"バージョン選択ポップアップ表示: {repository}, リリース数: {len(releases)}")
        
        # ポップアップメニューを作成
        popup = tk.Menu(self.root, tearoff=0)
        
        for i, release in enumerate(releases[:10]):  # 最新10バージョンを表示
            tag_name = release.get('tag_name', 'Unknown')
            published_at = release.get('published_at', '')
            prerelease = release.get('prerelease', False)
            draft = release.get('draft', False)
            
            # リリースタイプを判定
            if draft:
                status_text = f"[Draft] {tag_name}"
            elif prerelease:
                status_text = f"[Pre] {tag_name}"
            elif i == 0:  # 最初のリリースのみLatest
                status_text = f"[Latest] {tag_name}"
            else:
                status_text = tag_name
            
            # 日付を追加
            if published_at:
                try:
                    date_obj = datetime.fromisoformat(published_at.replace('Z', '+00:00'))
                    date_str = date_obj.strftime('%Y-%m-%d')
                    status_text += f" ({date_str})"
                except:
                    pass
            
            popup.add_command(
                label=status_text,
                command=lambda r=release, repo=repository: self.switch_to_version(repo, r)
            )
        
        # ポップアップを表示（クリック位置付近に）
        try:
            # メインウィンドウを前面に持ってきてからポップアップを表示
            self.root.lift()
            self.root.focus_force()
            
            # スクリーン境界内に座標を調整
            screen_width = self.root.winfo_screenwidth()
            screen_height = self.root.winfo_screenheight()
            
            # ポップアップがスクリーン外に出ないように調整
            popup_width = 250  # 予想される幅
            popup_height = min(len(releases) * 25 + 10, 300)  # 動的な高さ計算
            
            if x + popup_width > screen_width:
                x = screen_width - popup_width - 10
            if y + popup_height > screen_height:
                y = y - popup_height - 20  # ポップアップを上に表示
            
            # 最小位置の確保
            if x < 0:
                x = 10
            if y < 0:
                y = 10
            
            popup.tk_popup(x, y)
        except Exception as e:
            print(f"ポップアップ表示エラー: {e}")
        finally:
            popup.grab_release()
    
    def switch_to_version(self, repository, release):
        """指定されたバージョンに切り替え"""
        print(f"バージョン切り替え: {repository} -> {release.get('tag_name', '')}")
        
        if repository in self.repository_data:
            # 選択されたリリースでデータを更新
            self.repository_data[repository]['tag_name'] = release.get('tag_name', '')
            self.repository_data[repository]['published_at'] = release.get('published_at', '')
            self.repository_data[repository]['body'] = release.get('body', '')
            self.repository_data[repository]['assets'] = release.get('assets', [])
            self.repository_data[repository]['prerelease'] = release.get('prerelease', False)
            self.repository_data[repository]['draft'] = release.get('draft', False)
            
            print(f"データ更新完了: {repository}")
            
            # 表示を更新
            self.update_repository_display()
            
            # 選択されたリポジトリの場合、詳細も更新
            if hasattr(self, 'selected_repository') and self.selected_repository == repository:
                self.update_download_display()
                self.update_release_notes()
                print(f"詳細表示更新完了: {repository}")

    def update_download_display(self):
        """ダウンロード表示を更新"""
        # テーブルをクリア
        for item in self.download_tree.get_children():
            self.download_tree.delete(item)
        
        if not self.selected_repository:
            return
        
        data = self.repository_data.get(self.selected_repository)
        if not data or data['status'] != 'success':
            # エラー情報を表示
            if data:
                error_msg = data.get('error', 'Unknown error')
                self.download_tree.insert('', 'end', values=(f"エラー: {error_msg}", "", "", ""))
            return
        
        # 通常のアセット（先に表示）
        assets = data.get('assets', [])
        if assets:
            for asset in assets:
                filename = asset['name']
                size = self.format_size(asset['size'])
                downloads = asset['download_count']
                updated = self.format_date(asset['updated_at'])
                
                self.download_tree.insert('', 'end', values=(filename, size, downloads, updated))
        
        # ソースコードアーカイブを追加（アセットの後）
        tag_name = data.get('tag_name', 'main')
        if tag_name and tag_name != 'No releases':
            # ZIP アーカイブ
            zip_name = f"{self.selected_repository.replace('/', '-')}-{tag_name}.zip"
            self.download_tree.insert('', 'end', values=(
                f"[SRC] {zip_name}",
                "N/A",
                "Source",
                self.format_date(data.get('published_at', ''))
            ))
            
            # Tarball アーカイブ  
            tarball_name = f"{self.selected_repository.replace('/', '-')}-{tag_name}.tar.gz"
            self.download_tree.insert('', 'end', values=(
                f"[SRC] {tarball_name}",
                "N/A", 
                "Source",
                self.format_date(data.get('published_at', ''))
            ))
        
        # アセットがない場合のメッセージ
        if not assets and (not tag_name or tag_name == 'No releases'):
            self.download_tree.insert('', 'end', values=(
                "[INFO] このリリースには追加のファイルがありません", "", "", ""
            ))

    def format_size(self, size_bytes):
        """ファイルサイズをフォーマット"""
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024**2:
            return f"{size_bytes/1024:.1f} KB"
        elif size_bytes < 1024**3:
            return f"{size_bytes/(1024**2):.1f} MB"
        else:
            return f"{size_bytes/(1024**3):.1f} GB"

    def _set_notes_text(self, text):
        self.notes_text.config(state=tk.NORMAL)
        self.notes_text.delete(1.0, tk.END)
        self.notes_text.insert(tk.END, text)
        self.notes_text.config(state=tk.DISABLED)

    def _update_translate_button(self):
        """日本語表示で、ノートが日本語以外らしく見えるときだけ有効化する。"""
        if not hasattr(self, 'translate_btn'):
            return
        if self._translating:
            self.translate_btn.config(text=self.t('translating'), state=tk.DISABLED)
            return
        enabled = (self.current_language == 'ja'
                   and looks_non_japanese(self._notes_original))
        text = (self.t('show_original') if self._notes_showing_translated
                else self.t('translate_to_japanese'))
        self.translate_btn.config(
            text=text, state=tk.NORMAL if enabled else tk.DISABLED)

    def set_notes_mode(self, mode):
        self._notes_mode = mode
        self.notes_mode_btn.config(
            state=tk.DISABLED if mode == 'notes' else tk.NORMAL)
        self.readme_mode_btn.config(
            state=tk.DISABLED if mode == 'readme' else tk.NORMAL)
        self.notes_frame.config(
            text=self.t('release_notes') if mode == 'notes' else 'README')
        self.update_release_notes()

    def _show_readme(self):
        repo = self.selected_repository
        language = self.current_language
        cache_key = (repo, language)
        cached = self._readme_cache.get(cache_key)
        if cached is not None:
            self._notes_original = cached
            self._notes_key = ('readme', repo, language, hash(cached))
            self._notes_showing_translated = False
            self._set_notes_text(cached)
            self._update_translate_button()
            return
        self._notes_original = ''
        self._notes_key = ('readme', repo, language, None)
        self._notes_showing_translated = False
        self._set_notes_text(self.t('loading'))
        self._update_translate_button()
        token = GitHubClient._token(self.config)

        def work():
            try:
                text = fetch_readme_text(self.session, repo, language, token)
            except Exception as e:
                text = None
                print(f"README取得エラー ({repo}): {e}")
            self.root.after(0, self._on_readme_loaded, cache_key, text)

        thread = threading.Thread(target=work)
        thread.daemon = True
        thread.start()

    def _on_readme_loaded(self, cache_key, text):
        if text is None:
            text = 'READMEが見つかりませんでした。' if self.current_language == 'ja' \
                else 'README not found.'
        self._readme_cache[cache_key] = text
        if (self._notes_mode == 'readme'
                and cache_key == (self.selected_repository, self.current_language)):
            self._show_readme()

    def update_release_notes(self):
        """リリースノート表示を更新"""
        if self._notes_mode == 'readme' and self.selected_repository:
            self._show_readme()
            return
        if not self.selected_repository:
            text = self.t('no_data')
            key = None
        else:
            data = self.repository_data.get(self.selected_repository)
            if data and data['status'] == 'success':
                body = data.get('body', '')
                if body and body.strip():
                    text = body
                else:
                    tag_name = data.get('tag_name', 'Unknown')
                    text = f"リリース: {tag_name}\n\n詳細なリリースノートはありません。"
                key = (self.selected_repository, data.get('tag_name', ''), hash(text))
            else:
                error_msg = data.get('error', 'Unknown error') if data else 'No data'
                text = f"データ取得エラー: {error_msg}"
                key = None
        self._notes_original = text
        self._notes_key = key
        self._notes_showing_translated = False
        self._set_notes_text(text)
        self._update_translate_button()

    def toggle_notes_translation(self):
        """原文⇔日本語訳を切り替える。訳はキャッシュして再利用する。"""
        if self._translating or not self._notes_original:
            return
        if self._notes_showing_translated:
            self._notes_showing_translated = False
            self._set_notes_text(self._notes_original)
            self._update_translate_button()
            return
        cached = self._translation_cache.get(self._notes_key)
        if cached is not None:
            self._notes_showing_translated = True
            self._set_notes_text(cached)
            self._update_translate_button()
            return
        key = self._notes_key
        original = self._notes_original
        self._translating = True
        self._update_translate_button()

        def work():
            try:
                translated = translate_text_to_japanese(self.session, original)
            except Exception as e:
                self.root.after(0, self._on_translation_error, key, str(e))
            else:
                self.root.after(0, self._on_translation_done, key, translated)

        thread = threading.Thread(target=work)
        thread.daemon = True
        thread.start()

    def _on_translation_done(self, key, translated):
        self._translating = False
        self._translation_cache[key] = translated
        if key == self._notes_key:
            self._notes_showing_translated = True
            self._set_notes_text(translated)
        self._update_translate_button()

    def _on_translation_error(self, key, message):
        self._translating = False
        self._update_translate_button()
        if key == self._notes_key:
            self.show_error(self.t('error'),
                            f"{self.t('translation_failed')}: {message}")

    def download_file(self, event):
        """ファイルをダウンロード"""
        selection = self.download_tree.selection()
        if not selection:
            return
        
        item = self.download_tree.item(selection[0])
        filename = item['values'][0]
        
        if not self.selected_repository:
            return
        
        data = self.repository_data.get(self.selected_repository)
        if not data or data['status'] != 'success':
            return
        
        # ソースコードアーカイブの場合
        if filename.startswith('[SRC]'):
            clean_filename = filename[5:].strip()  # [SRC] プレフィックスを除去
            tag_name = data.get('tag_name', 'main')
            
            if clean_filename.endswith('.zip'):
                download_url = f"https://github.com/{self.selected_repository}/archive/refs/tags/{tag_name}.zip"
            elif clean_filename.endswith('.tar.gz'):
                download_url = f"https://github.com/{self.selected_repository}/archive/refs/tags/{tag_name}.tar.gz"
            else:
                self.show_error("エラー", "サポートされていないファイル形式です")
                return
            
            # ダウンロード確認
            if self.current_language == 'ja':
                confirm_message = f"'{clean_filename}' {self.t('download_confirm_message')}"
            else:
                confirm_message = f"Do you want to download '{clean_filename}'{self.t('download_confirm_message')}"
            
            if self.ask_yes_no(self.t('download_confirm_title'), confirm_message):
                thread = threading.Thread(
                    target=self._download_file_thread,
                    args=(download_url, clean_filename,
                          self.selected_repository, tag_name))
                thread.daemon = True
                thread.start()
            return
        
        # 通常のアセットの場合
        asset = None
        for a in data.get('assets', []):
            if a['name'] == filename:
                asset = a
                break
        
        if not asset:
            self.show_error("エラー", "ファイルが見つかりません")
            return
        
        # ダウンロード確認
        if self.current_language == 'ja':
            confirm_message = f"'{filename}' {self.t('download_confirm_message')}"
        else:
            confirm_message = f"Do you want to download '{filename}'{self.t('download_confirm_message')}"
        
        if self.ask_yes_no(self.t('download_confirm_title'), confirm_message):
            # バックグラウンドでダウンロード
            thread = threading.Thread(
                target=self._download_file_thread,
                args=(asset['browser_download_url'], filename,
                      self.selected_repository, data.get('tag_name', 'unknown')))
            thread.daemon = True
            thread.start()

    def _download_file_thread(self, url, filename, repository, tag_name):
        """バックグラウンドでファイルをダウンロード"""
        try:
            # ダウンロードディレクトリを作成
            # （開始時点のリポジトリ/バージョンを固定し、途中の選択変更に影響されない）
            repo_dir = self.download_dir / repository.replace('/', '_')
            version_dir = repo_dir / tag_name
            version_dir.mkdir(parents=True, exist_ok=True)

            # ファイルをダウンロード（Sessionを使い回し、大きめのチャンクで書く）
            file_path = version_dir / filename

            with self.session.get(url, stream=True,
                                  timeout=DOWNLOAD_TIMEOUT) as response:
                response.raise_for_status()
                with open(file_path, 'wb') as f:
                    for chunk in response.iter_content(
                            chunk_size=DOWNLOAD_CHUNK_SIZE):
                        if chunk:
                            f.write(chunk)
            
            # 多言語対応のダウンロード完了メッセージ
            complete_message = f"{self.t('download_complete_message')}:\n{file_path}"
            self.root.after(0, lambda: self.show_info(self.t('download_complete_title'), complete_message))
        
        except Exception as e:
            # 多言語対応のダウンロードエラーメッセージ
            error_message = f"{self.t('download_error_message')}:\n{str(e)}"
            self.root.after(0, lambda: self.show_error(self.t('download_error_title'), error_message))

    def open_download_folder(self):
        """ダウンロードフォルダを開く"""
        if not self.download_dir.exists():
            self.download_dir.mkdir(exist_ok=True)
        
        # OSに応じてフォルダを開く
        if sys.platform == "win32":
            os.startfile(self.download_dir)
        elif sys.platform == "darwin":  # macOS
            subprocess.run(["open", str(self.download_dir)])
        else:  # Linux
            subprocess.run(["xdg-open", str(self.download_dir)])


    
    def normalize_github_url(self, url_input):
        """GitHubのURL形式を正規化して owner/repository 形式に変換"""
        import re
        
        # 既に owner/repository 形式の場合
        if re.match(r'^[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+$', url_input):
            return url_input
        
        # GitHub URLパターンのマッチング
        github_patterns = [
            # https://github.com/owner/repo (基本形)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/?$',
            # https://github.com/owner/repo/releases (リリースページ)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/releases/?$',
            # https://github.com/owner/repo/releases/tag/v1.5.6 (特定リリース)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/releases/tag/[^/?]+/?$',
            # https://github.com/owner/repo/releases/latest (最新リリース)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/releases/latest/?$',
            # https://github.com/owner/repo/tree/branch (ブランチ/タグ)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/tree/[^/?]+/?$',
            # https://github.com/owner/repo/blob/branch/file (ファイル)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/blob/[^/?]+/.*$',
            # https://github.com/owner/repo/commit/hash (コミット)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/commit/[a-f0-9]+/?$',
            # その他のGitHub URL（issues、pull、actions など）
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)/(?:issues|pull|discussions|wiki|actions|projects|security|insights|settings|stargazers|watchers|forks|network|pulse|graphs).*$',
            # https://github.com/owner/repo.git (Gitクローン用URL)
            r'https?://github\.com/([a-zA-Z0-9._-]+)/([a-zA-Z0-9._-]+)\.git/?$',
        ]
        
        for pattern in github_patterns:
            match = re.match(pattern, url_input)
            if match:
                owner, repo = match.groups()
                # .git サフィックスを除去
                if repo.endswith('.git'):
                    repo = repo[:-4]
                return f"{owner}/{repo}"
        
        # URLパターンにマッチしない場合はNoneを返す
        return None

    def open_settings(self):
        """設定ダイアログを開く"""
        before = (list(self.config['repositories']),
                  self.config.get('personal_token', ''))
        settings_window = SettingsDialog(self.root, self)
        self.root.wait_window(settings_window.window)
        after = (list(self.config['repositories']),
                 self.config.get('personal_token', ''))
        # リポジトリ一覧かトークンが変わったときだけ再取得する
        # （言語だけの変更やキャンセルでは取得し直さない）
        if after != before:
            self.refresh_data(force=True)

    def run(self):
        """アプリケーションを実行"""
        # アプリケーション起動時に前面に表示
        self.root.lift()
        self.root.focus_force()
        self.root.attributes('-topmost', True)
        self.root.after(100, lambda: self.root.attributes('-topmost', False))
        self.root.mainloop()


class SettingsDialog:
    def __init__(self, parent, app):
        self.parent = parent
        self.app = app
        
        # ダイアログウィンドウ
        self.window = tk.Toplevel(parent)
        self.window.title(app.t('settings_title'))
        self.window.geometry("600x500")
        self.window.transient(parent)
        self.window.grab_set()
        
        # 設定ダイアログにもアイコンを設定
        self.setup_dialog_icon(app)
        
        # ダイアログを前面に表示
        self.window.lift()
        self.window.focus_force()
        
        # ウィンドウを親ウィンドウの中央に配置
        self.center_on_parent()
        
        # 設定のコピーを作成
        self.temp_config = self.app.config.copy()
        self.temp_config['repositories'] = self.app.config['repositories'].copy()
        
        self.setup_ui()

    def setup_ui(self):
        """設定UIを構築"""
        main_frame = ttk.Frame(self.window, padding=10)
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # ノートブック（タブ）
        notebook = ttk.Notebook(main_frame)
        notebook.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        
        # リポジトリ管理タブ
        repo_frame = ttk.Frame(notebook, padding=10)
        notebook.add(repo_frame, text=self.app.t('repositories_management'))
        
        # リポジトリリスト
        ttk.Label(repo_frame, text="リポジトリ一覧:").pack(anchor=tk.W)
        
        list_frame = ttk.Frame(repo_frame)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(5, 10))
        
        self.repo_listbox = tk.Listbox(list_frame, height=8)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.repo_listbox.yview)
        self.repo_listbox.configure(yscrollcommand=scrollbar.set)
        
        self.repo_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        
        # リポジトリ追加/削除
        repo_buttons = ttk.Frame(repo_frame)
        repo_buttons.pack(fill=tk.X)
        
        self.repo_entry = ttk.Entry(repo_buttons, foreground='gray')
        self.repo_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        self._repo_placeholder = '例: owner/repository または https://github.com/owner/repository'
        self.repo_entry.insert(0, self._repo_placeholder)
        self.repo_entry.bind('<FocusIn>', self._clear_repo_placeholder)
        self.repo_entry.bind('<FocusOut>', self._restore_repo_placeholder)
        self.repo_entry.bind('<Return>', lambda e: self.add_repository())
        
        ttk.Button(repo_buttons, text=self.app.t('add'), 
                  command=self.add_repository).pack(side=tk.RIGHT, padx=(5, 0))
        ttk.Button(repo_buttons, text=self.app.t('remove'), 
                  command=self.remove_repository).pack(side=tk.RIGHT)

        # 追加例
        example_text = ("追加例:\n"
                        "  Atmosphere-NX/Atmosphere\n"
                        "  https://github.com/owner/repository\n"
                        "  https://github.com/owner/repository/releases/latest（リリースページのURLもOK）")
        ttk.Label(repo_frame, text=example_text, foreground='gray').pack(
            anchor=tk.W, pady=(8, 0))
        
        # API設定タブ
        api_frame = ttk.Frame(notebook, padding=10)
        notebook.add(api_frame, text=self.app.t('api_settings'))
        
        ttk.Label(api_frame, text=self.app.t('personal_token') + ":").pack(anchor=tk.W)
        self.token_entry = ttk.Entry(api_frame, show="*", width=50)
        self.token_entry.pack(fill=tk.X, pady=(5, 10))
        self.token_entry.insert(0, self.temp_config.get('personal_token', ''))
        
        # 説明
        info_text = ("GitHub Personal Access Token（オプション）\n"
                    "API制限が 60回/時 → 5,000回/時 に緩和されます。\n"
                    "権限なしのfine-grainedトークンでOKです。\n"
                    "作成: GitHub → Settings → Developer settings →\n"
                    "Personal access tokens → Fine-grained tokens")
        ttk.Label(api_frame, text=info_text, foreground='gray').pack(anchor=tk.W)
        
        # このアプリについてタブ
        about_frame = ttk.Frame(notebook, padding=10)
        notebook.add(about_frame, text="このアプリについて")
        
        # 中央揃えでKazumacXを表示
        about_container = ttk.Frame(about_frame)
        about_container.pack(expand=True, fill='both')
        
        about_label = ttk.Label(about_container, text=f"RelDeck v{APP_VERSION}\nby KazumacX", justify='center', 
                               font=('Arial', 16, 'bold'), 
                               anchor='center')
        about_label.place(relx=0.5, rely=0.5, anchor='center')
        
        # ボタン
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill=tk.X)
        
        ttk.Button(button_frame, text=self.app.t('cancel'), 
                  command=self.cancel).pack(side=tk.RIGHT, padx=(5, 0))
        ttk.Button(button_frame, text=self.app.t('save'), 
                  command=self.save).pack(side=tk.RIGHT)
        
        # リストを更新
        self.update_repository_list()

    def update_repository_list(self):
        """リポジトリリストを更新"""
        self.repo_listbox.delete(0, tk.END)
        for repo in self.temp_config['repositories']:
            self.repo_listbox.insert(tk.END, repo)

    def _clear_repo_placeholder(self, event=None):
        if self.repo_entry.get() == self._repo_placeholder:
            self.repo_entry.delete(0, tk.END)
            self.repo_entry.config(foreground='black')

    def _restore_repo_placeholder(self, event=None):
        if not self.repo_entry.get().strip():
            self.repo_entry.delete(0, tk.END)
            self.repo_entry.insert(0, self._repo_placeholder)
            self.repo_entry.config(foreground='gray')

    def add_repository(self):
        """リポジトリを追加"""
        repo_input = self.repo_entry.get().strip()
        if repo_input == self._repo_placeholder:
            repo_input = ''
        if not repo_input:
            return
        
        # URL自動補正
        repo = self.app.normalize_github_url(repo_input)
        if not repo:
            self.app.show_error("エラー", f"有効なGitHubリポジトリURLまたは 'owner/repository' 形式で入力してください\n\n例:\n- https://github.com/owner/repo\n- https://github.com/owner/repo/releases\n- https://github.com/owner/repo/releases/tag/v1.0.0\n- owner/repo")
            return
        
        if repo in self.temp_config['repositories']:
            self.app.show_error("エラー", "このリポジトリは既に追加されています")
            return
        
        self.temp_config['repositories'].append(repo)
        self.update_repository_list()
        self.repo_entry.delete(0, tk.END)
        self._restore_repo_placeholder()
        
        # 補正された場合は通知
        if repo_input != repo:
            self.app.show_info("URL補正", f"URLを正規化しました:\n\n入力: {repo_input}\n補正後: {repo}")

    def remove_repository(self):
        """リポジトリを削除"""
        selection = self.repo_listbox.curselection()
        if not selection:
            return
        
        index = selection[0]
        repo = self.temp_config['repositories'][index]
        
        if self.app.ask_yes_no("削除確認", f"'{repo}' を削除しますか？"):
            self.temp_config['repositories'].pop(index)
            self.update_repository_list()

    def center_on_parent(self):
        """ダイアログを親ウィンドウの中央に配置"""
        self.window.update_idletasks()
        
        # 親ウィンドウの位置とサイズを取得
        parent_x = self.parent.winfo_rootx()
        parent_y = self.parent.winfo_rooty()
        parent_width = self.parent.winfo_width()
        parent_height = self.parent.winfo_height()
        
        # ダイアログのサイズを取得
        dialog_width = self.window.winfo_width()
        dialog_height = self.window.winfo_height()
        
        # 中央座標を計算
        center_x = parent_x + (parent_width - dialog_width) // 2
        center_y = parent_y + (parent_height - dialog_height) // 2
        
        # ダイアログを配置
        self.window.geometry(f"+{center_x}+{center_y}")

    def setup_dialog_icon(self, app):
        """設定ダイアログのアイコンを設定"""
        try:
            # 親アプリケーションのアイコンを使用
            if hasattr(app, 'icon_image') and app.icon_image:
                self.window.iconphoto(True, app.icon_image)
            else:
                # 埋め込みアイコンを試す
                try:
                    from embedded_icon import get_icon_photoimage
                    icon_image = get_icon_photoimage()
                    if icon_image:
                        self.window.iconphoto(True, icon_image)
                except:
                    pass  # フォールバック：何もしない（システムデフォルト）
        except Exception as e:
            print(f"Warning: Dialog icon setup failed: {e}")

    def save(self):
        """設定を保存"""
        # Personal Tokenを更新
        self.temp_config['personal_token'] = self.token_entry.get().strip()
        
        # アプリの設定を更新
        self.app.config = self.temp_config
        self.app.save_config()
        
        self.app.show_info("保存完了", "設定を保存しました")
        self.window.destroy()

    def cancel(self):
        """キャンセル"""
        self.window.destroy()


if __name__ == "__main__":
    app = GitHubRepoManager()
    app.run()