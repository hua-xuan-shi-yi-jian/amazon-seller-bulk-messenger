# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

root = Path(SPECPATH).parents[1]
analysis = Analysis(
    [str(root / "config/packaging/runner_entry.py")],
    pathex=[str(root / "src/rpa"), str(root / "src/rpa/ziniao_amz2.0")],
    hiddenimports=["amazon_rpa.amazon_bulk_send", "playwright.sync_api"],
    excludes=["tkinter"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="rpa-runner", console=True)
collect = COLLECT(exe, analysis.binaries, analysis.datas, name="rpa-runner")
