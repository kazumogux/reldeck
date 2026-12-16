# RelDeck - GitHub リリースマネージャー

[English README](README.md)

RelDeck（レルデッキ）は、GitHubのリリースを見張るための小さなWindowsデスクトップアプリです（Python + tkinter）。気になるリポジトリを登録しておくと、最新リリースを並列で取得して一覧表示し、リリースノートやREADMEの閲覧、ファイルのダウンロードができます。

## 主な機能

- 最大8件並列で取得し、取れたものから順に表示
- バージョン切り替え（バージョン列から過去リリースを選択、最新10件まで）
- リリースノート／READMEタブ。日本語表示では `README.ja.md` があればそちらを優先
- リリースノート／READMEの日本語翻訳ボタン（下記の注記参照）
- リリースファイルのダウンロード（ソースアーカイブ zip / tar.gz 含む）
- ETagキャッシュ（`api_cache.json`）で変更のないデータは再取得せず、画面上部にAPI残量を表示
- 日本語／英語UI
- デフォルトはGitHub APIへ直接接続（制限は使い手ごと）

## 使い方

1. **設定**ボタンから、リポジトリタブでリポジトリを追加します。入力形式は次のどれでもOKです。
   - `owner/repository`（例: `Atmosphere-NX/Atmosphere`）
   - `https://github.com/owner/repository`
   - `https://github.com/owner/repository/releases/latest` のようなリリースページのURL
2. **更新**ボタンで最新リリース情報を取得します。
3. リポジトリを選ぶとリリースノート／READMEとダウンロード可能ファイルが表示されます。ファイルをダブルクリックでダウンロード開始です。

### デフォルトリポジトリ

初回起動時は次の5件が登録されています。

- `Atmosphere-NX/Atmosphere`
- `CTCaer/hekate`
- `impeeza/sys-patch`
- `kazumogux/nx2-windows-esp32`
- `kazumogux/civsetupwizard-esp32`

設定から自由に追加・削除できます。設定は実行ファイルと同じ場所の `repositories.ini` に保存されます。

## GitHub API制限とトークン

RelDeckはGitHub APIへ直接接続します。制限は使い手ごとです。

- トークン無し: 60回/時
- Personal Access Token有り: 5,000回/時

更新1回で使うのはおおよそリポジトリ1件につき1回で、変更のないデータはETagキャッシュで済みます（トークン有りの場合、「変更なし」の応答は制限を消費しません）。頻繁に更新する場合や登録数が多い場合はトークン設定がおすすめです。公開リポジトリの閲覧だけなら、権限なしのfine-grainedトークンで十分です。

作成場所: GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens。作成したら、RelDeckの設定 → API設定に貼り付けてください。

## 翻訳機能についての注記

「日本語に翻訳」ボタンは、表示中のリリースノート／READMEの本文をGoogle翻訳の無料エンドポイントに送って翻訳し、その場に表示します。原文表示への切り替えもできます。送られるのは公開されているリリース／README本文だけで、トークンや設定が送られることはありません。

## ソースから実行

必要環境: Python 3.7以上、`requests` ライブラリ。

```bash
python run.py
```

`run.py` は必要に応じて依存関係を自動インストールします。手動実行の場合は次の通りです。

```bash
pip install requests
python main.py
```

## Windows exeのビルド

```bash
python build_exe.py --build
```

`dist/RelDeck.exe` が生成されます（PyInstaller、onefile形式）。
