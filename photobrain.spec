# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for PhotoBrain Desktop."""
import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

sys.path.insert(0, SPECPATH)
from app.version import APP_VERSION

block_cipher = None

# What Windows shows under Properties > Details.
_numbers = tuple(int(n) for n in APP_VERSION.split('.')) + (0,)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=_numbers, prodvers=_numbers),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'PhotoBrain'), StringStruct('ProductName', 'PhotoBrain'),
            StringStruct('FileVersion', APP_VERSION), StringStruct('ProductVersion', APP_VERSION),
        ])]),
        VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
    ])

# Collect mediapipe data files and dynamic libs
mediapipe_datas = collect_data_files('mediapipe')
mediapipe_libs = collect_dynamic_libs('mediapipe')

# pillow-heif ships a native extension + bundled libheif DLLs (FEAT-02).
heif_libs = collect_dynamic_libs('pillow_heif')

a = Analysis(
    ['run.py'],
    pathex=[],
    binaries=mediapipe_libs + heif_libs,
    datas=[
        ('assets', 'assets'),
        *mediapipe_datas,
    ],
    hiddenimports=[
        'mediapipe',
        'mediapipe.tasks',
        'mediapipe.tasks.python',
        'mediapipe.tasks.python.vision',
        'mediapipe.tasks.python.core',
        'mediapipe.tasks.python.components',
        'cv2',
        'numpy',
        'PIL',
        'pillow_heif',
        '_pillow_heif',
        'imagehash',
        'send2trash',
        'scipy',
        'scipy.spatial',
        'scipy.spatial.transform',
        'PySide6',
        'PySide6.QtWidgets',
        'PySide6.QtCore',
        'PySide6.QtGui',
        'PySide6.QtMultimedia',         # plays videos (FEAT-13)
        'PySide6.QtMultimediaWidgets',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        # Not matplotlib: mediapipe imports it, and without it no face is ever found.
        'pandas',
        'IPython',
        'jupyter',
        'notebook',
        'pytest',
        # Records sound for mediapipe, which PhotoBrain never does; part of it is not open source (ASIO).
        'sounddevice',
        '_sounddevice_data',
    ],
    noarchive=False,
    optimize=0,
    cipher=block_cipher,
)

# Not ours to give away yet (ADOPT-11): in a package for others it is left out.
if os.environ.get('PHOTOBRAIN_PUBLIC'):
    a.datas = [item for item in a.datas if 'face_recognition_sface' not in item[0]]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='PhotoBrain',
    version=version_info,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX-packed PyInstaller exes are a classic antivirus/SmartScreen
    # false-positive pattern, and compression is irrelevant next to the
    # mediapipe payload. Never re-enable for distributed builds.
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/photobrain.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='PhotoBrain',
)
