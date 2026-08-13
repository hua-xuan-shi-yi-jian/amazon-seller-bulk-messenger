# -*- mode: python ; coding: utf-8 -*-

import os

_project_root = r'C:\Users\JGL\Desktop\项目源代码文档\亚马逊出货说明书批量发送'

a = Analysis(
    ['amazon_bulk_send.py'],
    pathex=[_project_root, os.path.join(_project_root, 'ziniao_amz2.0')],
    binaries=[('C:\\Users\\JGL\\AppData\\Local\\hermes\\hermes-agent\\venv\\Lib\\site-packages\\playwright\\driver\\node.exe', 'playwright/driver/')],
    datas=[
        ('C:\\Users\\JGL\\AppData\\Local\\hermes\\hermes-agent\\venv\\Lib\\site-packages\\playwright\\driver\\package', 'playwright/driver/package/'),
        (os.path.join(_project_root, 'amazon_mail_tool.ico'), '.'),
    ],
    hiddenimports=[
        'playwright', 'playwright.sync_api',
        'tkinter', 'tkinter.filedialog', 'tkinter.messagebox', 'tkinter.ttk',
        'a2autolib', 'a2autolib2', 'a2autolib2.amazon', 'a2autolib2.amazon.login',
        'a2autolib2.amazon.marketplace', 'a2autolib2.amazon.constants',
        'a2autolib2.amazon.utils', 'a2autolib2.common', 'a2autolib2.common.logging',
        'ziniao_browser',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='亚马逊批量发送邮件',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=['node.exe', 'playwright'],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(_project_root, 'amazon_mail_tool.ico'),
)
