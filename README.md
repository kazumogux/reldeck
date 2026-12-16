# RelDeck - GitHub Release Manager

[日本語版 README](README.ja.md)

RelDeck is a small Windows desktop app (Python + tkinter) for keeping an eye on GitHub releases. Register the repositories you care about, and RelDeck fetches their latest releases in parallel, shows the release notes or README, and lets you download release assets with a double-click.

## Features

- Parallel fetching (up to 8 repositories at once), with rows appearing as they complete
- Version switching: pick an older release from the version column (latest 10 releases)
- Release notes and README tabs; in Japanese UI mode, `README.ja.md` is preferred when available
- One-click Japanese translation of release notes / README (see note below)
- Asset downloads, including source archives (zip / tar.gz)
- ETag cache (`api_cache.json`) so unchanged data is not re-downloaded, plus an API remaining-quota indicator in the header
- Japanese / English UI
- Direct connection to the GitHub API by default, so rate limits apply per user

## Usage

1. Click **Settings** and add repositories in the repository tab. Accepted formats:
   - `owner/repository` (e.g. `Atmosphere-NX/Atmosphere`)
   - `https://github.com/owner/repository`
   - Release page URLs such as `https://github.com/owner/repository/releases/latest`
2. Click **Refresh** to fetch the latest release information.
3. Select a repository to see its release notes / README and downloadable files. Double-click a file to download it.

### Default repositories

A fresh install starts with these five repositories:

- `Atmosphere-NX/Atmosphere`
- `CTCaer/hekate`
- `impeeza/sys-patch`
- `kazumogux/nx2-windows-esp32`
- `kazumogux/civsetupwizard-esp32`

You can add or remove repositories freely in Settings. Settings are stored in `repositories.ini` next to the executable.

## GitHub API rate limits and tokens

RelDeck talks to the GitHub API directly. The rate limit is per user:

- Without a token: 60 requests/hour
- With a personal access token: 5,000 requests/hour

Each refresh uses roughly one request per repository, and unchanged data is served from the ETag cache (with a token, "not modified" responses do not consume quota). If you refresh often or track many repositories, setting a token is recommended. A fine-grained personal access token with no extra permissions is enough for public repositories.

Create one at: GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens, then paste it in RelDeck under Settings → API Settings.

## Note on translation

The "Translate to Japanese" button sends the displayed release notes / README text to Google Translate's free endpoint and shows the result in place. You can switch back to the original text at any time. Only public release/README text is sent; your token and settings are never sent.

## Running from source

Requirements: Python 3.7+ and the `requests` library.

```bash
python run.py
```

`run.py` installs dependencies automatically if needed. To run manually:

```bash
pip install requests
python main.py
```

## Building the Windows executable

```bash
python build_exe.py --build
```

This produces `dist/RelDeck.exe` (PyInstaller, one-file).
