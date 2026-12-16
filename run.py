#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RelDeck - GitHub Release Manager
簡単起動用スクリプト
"""

import sys
import subprocess
import os
from pathlib import Path

# 文字エンコーディング環境変数を設定
os.environ['PYTHONIOENCODING'] = 'utf-8'
if os.name == 'nt':  # Windows
    os.environ['PYTHONUTF8'] = '1'

def check_python_version():
    """Pythonバージョンをチェック"""
    if sys.version_info < (3, 7):
        print("❌ Python 3.7以降が必要です")
        print(f"現在のバージョン: {sys.version}")
        return False
    return True

def install_dependencies():
    """依存関係をインストール"""
    print("📦 依存関係をインストールしています...")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"])
        print("✅ 依存関係のインストール完了")
        return True
    except subprocess.CalledProcessError:
        print("❌ 依存関係のインストールに失敗しました")
        return False

def run_app():
    """アプリケーションを起動"""
    print("🚀 RelDeck を起動しています...")
    try:
        from main import GitHubRepoManager
        app = GitHubRepoManager()
        app.run()
    except ImportError as e:
        print(f"❌ モジュールのインポートに失敗: {e}")
        return False
    except Exception as e:
        print(f"❌ アプリケーションの起動に失敗: {e}")
        return False

def main():
    """メイン関数"""
    print("🐍 RelDeck - GitHub Release Manager")
    print("=" * 50)
    
    # Pythonバージョンチェック
    if not check_python_version():
        input("Enterキーを押して終了...")
        return
    
    # 依存関係チェック・インストール
    try:
        import requests
        print("✅ 依存関係は既にインストール済みです")
    except ImportError:
        if not install_dependencies():
            input("Enterキーを押して終了...")
            return
    
    # アプリケーション起動
    run_app()

if __name__ == "__main__":
    # スクリプトのディレクトリに移動
    script_dir = Path(__file__).parent
    os.chdir(script_dir)
    
    main()