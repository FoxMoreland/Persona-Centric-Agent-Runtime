"""Windows current-user host integration. Closing a browser never signals service exit."""

import ctypes
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from persona_runtime.channels.local.local_relay import require


class Login:
    KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def __init__(self, script, box):
        self.name = "PCAR-UC-" + box
        self.command = subprocess.list2cmdline(
            [
                str(Path(sys.executable).with_name("pythonw.exe")),
                "-I",
                "-B",
                "-X",
                "utf8",
                str(script),
                "--box",
                box,
                "serve",
                "--tray",
                *(["--allow-world"] if box.startswith("live") else []),
            ]
        )

    def read(self):
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY) as key:
                return winreg.QueryValueEx(key, self.name)[0]
        except FileNotFoundError:
            return None

    def enabled(self):
        return self.read() == self.command

    def set_enabled(self, enabled):
        import winreg

        require(self.read() in (None, self.command), "uc_startup_conflict")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, self.command)
            elif self.enabled():
                winreg.DeleteValue(key, self.name)
        return self.enabled()


def open_local(url):
    parts = urlsplit(url)
    require(
        parts.scheme == "http"
        and parts.hostname == "127.0.0.1"
        and parts.port
        and parts.path == "/"
        and parts.fragment
        and not parts.username
        and not parts.query,
        "uc_invalid_url",
    )
    launch = ctypes.windll.shell32.ShellExecuteW
    launch.argtypes = (
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    )
    launch.restype = ctypes.c_void_p
    require((launch(None, "open", url, None, None, 1) or 0) > 32, "browser_not_available")


def _tray_icon():
    from PIL import Image, ImageDraw

    icon = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(icon)
    accent, paper = "#a2452b", "#fffaf0"
    pen.rounded_rectangle((2, 2, 61, 61), 14, fill=accent)
    pen.rounded_rectangle((12, 13, 51, 43), 6, fill=paper)
    pen.polygon([(17, 40), (17, 52), (32, 40)], fill=paper)
    pen.rounded_rectangle((19, 21, 44, 25), 2, fill=accent)
    pen.rounded_rectangle((19, 31, 35, 35), 2, fill=accent)
    return icon


class Tray:
    def __init__(self, desktop, url, stop):
        import pystray

        self.desktop = desktop
        self.ready = threading.Event()
        icon = _tray_icon()

        def status():
            view = desktop.status()
            game = view["world"]["state"]
            title = "已暂停" if desktop.paused else "运行中"
            return title + (" · 已进入世界" if game == "running" else " · 世界未运行")

        def show(*_):
            open_local(url)

        def info(icon, item):
            icon.notify(status(), "PCAR")

        def quit_host(*_):
            stop()

        self.icon = pystray.Icon(
            "pcar-uc",
            icon,
            "PCAR · 共同交谈",
            pystray.Menu(
                pystray.MenuItem("打开工作台", show, default=True),
                pystray.MenuItem("查看运行状态", info),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("完全退出", quit_host),
            ),
        )
        self.thread = threading.Thread(
            target=self.icon.run, args=(self._setup,), name="pcar-tray", daemon=True
        )

    def _setup(self, icon):
        icon.visible = True
        self.ready.set()

    def start(self):
        self.thread.start()
        require(self.ready.wait(5), "uc_tray_unavailable")

    def close(self):
        if self.ready.is_set():
            self.icon.stop()
            self.thread.join(timeout=5)
