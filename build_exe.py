#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Build executable for RelDeck
Creates standalone executable with proper icon support
"""
import os
import sys
import subprocess
from pathlib import Path

# UTF-8エンコーディングを強制設定
if sys.platform.startswith('win'):
    # Windows環境でのUnicodeエンコーディング問題を解決
    os.environ['PYTHONIOENCODING'] = 'utf-8'

def ensure_icon_files():
    """アイコンが無ければ埋め込みPNGから生成する（ソース公開時にバイナリ不要）。"""
    if Path('github_icon.ico').exists() and Path('github_icon.png').exists():
        return
    import base64
    import struct
    from embedded_icon import GITHUB_ICON_B64
    png = base64.b64decode(GITHUB_ICON_B64)
    if not Path('github_icon.png').exists():
        Path('github_icon.png').write_bytes(png)
    if not Path('github_icon.ico').exists():
        # PNG入りICO（32x32）
        header = struct.pack('<HHH', 0, 1, 1)
        entry = struct.pack('<BBBBHHII', 32, 32, 0, 0, 1, 32,
                            len(png), len(header) + 16)
        Path('github_icon.ico').write_bytes(header + entry + png)
    print("🎨 Icon files generated from embedded icon")


def create_pyinstaller_spec():
    """Create PyInstaller spec file with icon configuration"""
    
    spec_content = '''# -*- mode: python ; coding: utf-8 -*-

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
    name='RelDeck',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX圧縮は起動時の展開で遅くなるため無効化（onefileのまま）
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # Windows GUI app (set to True for debugging)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='github_icon.ico'  # Use ICO file as executable icon
)
'''
    
    with open('RelDeck.spec', 'w', encoding='utf-8') as f:
        f.write(spec_content)
    
    print("✅ PyInstaller spec file created: RelDeck.spec")

def build_executable():
    """Build the executable using PyInstaller"""
    
    print("🔨 Building executable with PyInstaller...")
    
    # Check if PyInstaller is available
    try:
        result = subprocess.run(['pyinstaller', '--version'], 
                              capture_output=True, text=True, encoding='utf-8')
        print(f"📦 PyInstaller version: {result.stdout.strip()}")
    except FileNotFoundError:
        print("❌ PyInstaller not found. Installing...")
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'pyinstaller'])
    
    # Create spec file
    create_pyinstaller_spec()
    
    # Build executable
    print("\n🚀 Building executable...")
    cmd = ['pyinstaller', '--clean', 'RelDeck.spec']
    
    try:
        # UTF-8エンコーディング環境でビルド実行
        env = os.environ.copy()
        env['PYTHONIOENCODING'] = 'utf-8'
        env['LC_ALL'] = 'en_US.UTF-8' if 'LC_ALL' not in env else env['LC_ALL']
        
        result = subprocess.run(cmd, check=True, env=env, 
                              encoding='utf-8', text=True)
        print("\n✅ Build completed successfully!")
        print("\n📁 Executable location:")
        print("   dist/RelDeck.exe")
        print("\n💡 The executable includes:")
        print("   • Built-in icon (ICO format)")
        print("   • Embedded icon fallback")
        print("   • All required libraries")
        print("   • Configuration files")
        
    except subprocess.CalledProcessError as e:
        print(f"\n❌ Build failed: {e}")
        return False
    
    return True

def create_build_script():
    """Create a simple build script"""
    
    build_script = '''#!/bin/bash
# Build script for RelDeck

echo "🔨 RelDeck Build Script"
echo "=========================================="

# Install dependencies
echo "📦 Installing dependencies..."
pip install requests configparser Pillow pyinstaller

# Create icons
echo "🎨 Creating icons..."
python3 create_simple_icon.py

# Build executable  
echo "🚀 Building executable..."
python3 build_exe.py

echo "✅ Build complete!"
'''
    
    with open('build.sh', 'w', encoding='utf-8') as f:
        f.write(build_script)
    
    # Make executable
    os.chmod('build.sh', 0o755)
    print("✅ Build script created: build.sh")

if __name__ == "__main__":
    print("🔨 RelDeck Build Tool")
    print("=" * 50)
    
    # Check if we're in the right directory
    if not Path('main.py').exists():
        print("❌ main.py not found. Run this from the project directory.")
        sys.exit(1)
    
    # アイコンが無ければ埋め込みデータから生成
    ensure_icon_files()
    
    # Create build files
    create_build_script()
    
    # Ask user if they want to build now
    if len(sys.argv) > 1 and sys.argv[1] == '--build':
        build_executable()
    else:
        print("\n💡 Build files created. To build executable:")
        print("   python3 build_exe.py --build")
        print("   or")
        print("   ./build.sh")