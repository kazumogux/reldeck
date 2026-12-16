# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

# Include icon files as data files
added_files = [
    ('github_icon.ico', '.'),
    ('github_icon.png', '.'), 
    ('embedded_icon.py', '.'),
    ('repositories.ini', '.'),
]

# Hidden imports for tkinter and other modules
hidden_imports = [
    'tkinter',
    'tkinter.ttk',
    'tkinter.scrolledtext',
    'tkinter.filedialog',
    'configparser',
    'requests',
    'json',
    'threading',
    'webbrowser',
    'subprocess',
    'pathlib',
    'datetime',
    'shutil',
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=added_files,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyd = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyd,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='RelDeck_Debug',
    debug=True,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,  # Show console for debugging translation
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='github_icon.ico'  # Use ICO file as executable icon
)
