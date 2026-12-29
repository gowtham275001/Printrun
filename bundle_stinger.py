#!/usr/bin/env python3
"""Pack Print Controller into a folder and a zip that run on Windows as they are.

  python -m pip install -r requirements-stinger.txt pyinstaller
  python bundle_stinger.py

The result is dist/Print Controller and dist/Print-Controller-VERSION-windows.zip.
"""
import os
import shutil

import PyInstaller.__main__
import wx

import stinger

VERSION = "1.1.0"
HERE = stinger.HERE
DIST = os.path.join(HERE, "dist")
WORK = os.path.join(HERE, "build", "stinger")
README = f"""Print Controller {VERSION}
by GZ Studios

Print Controller.exe    controls your printer
Try without printer.cmd uses a simulated printer, with its own settings

Keep all files in this folder together. The window needs Microsoft Edge
WebView2, which Windows 11 already has. Settings and stinger.log are in
%LOCALAPPDATA%\\Printrun\\Printrun\\Stinger.

Print Controller is built on Printrun (https://github.com/kliment/Printrun) and is free
software under the GNU GPL version 3, see COPYING.txt. If you give this app to
others, also offer them its source code.
"""
VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),
  kids=[StringFileInfo([StringTable("040904B0", [
    StringStruct("CompanyName", "GZ Studios"), StringStruct("ProductName", "Print Controller"),
    StringStruct("FileDescription", "Print Controller"), StringStruct("FileVersion", "{version}"),
    StringStruct("ProductVersion", "{version}"),
    StringStruct("LegalCopyright", "GNU GPL version 3. Based on Printrun.")])]),
  VarFileInfo([VarStruct("Translation", [1033, 1200])])])
"""


def main():
    stinger.build()
    os.makedirs(WORK, exist_ok=True)
    info = os.path.join(WORK, "version.txt")
    with open(info, "w", encoding="utf-8") as f:
        f.write(VERSION_INFO.format(numbers=(*map(int, VERSION.split(".")), 0), version=VERSION))

    data = [("webui/dist/wwwroot", "webui/dist/wwwroot"), ("printrun/stinger/profile.json", "printrun/stinger"),
            ("branding/gz-studios.ico", "branding")]
    options = [f"--add-data={os.path.join(HERE, a)}{os.pathsep}{b}" for a, b in data]
    loader = os.path.join(os.path.dirname(wx.__file__), "WebView2Loader.dll")
    options.append(f"--add-binary={loader}{os.pathsep}wx")
    options += [f"--exclude-module={name}" for name in (
        "numpy", "scipy", "matplotlib", "pyglet", "PIL", "tkinter", "trimesh", "lxml", "pytest", "shapely", "networkx")]
    PyInstaller.__main__.run([
        os.path.join(HERE, "stinger.py"), "--name=Print Controller", "--windowed", "--noconfirm", "--log-level=WARN",
        "--icon=" + os.path.join(HERE, "branding", "gz-studios.ico"), "--version-file=" + info,
        "--distpath=" + DIST, "--workpath=" + WORK, "--specpath=" + WORK, *options])

    folder = os.path.join(DIST, "Print Controller")
    shutil.copy(os.path.join(HERE, "COPYING"), os.path.join(folder, "COPYING.txt"))
    with open(os.path.join(folder, "Read me.txt"), "w", encoding="utf-8") as f:
        f.write(README)
    with open(os.path.join(folder, "Try without printer.cmd"), "w", encoding="utf-8") as f:
        f.write('@start "" "%~dp0Print Controller.exe" --demo\n')
    archive = shutil.make_archive(os.path.join(DIST, f"Print-Controller-{VERSION}-windows"), "zip", DIST, "Print Controller")
    print(f"{archive}: {os.path.getsize(archive) / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
