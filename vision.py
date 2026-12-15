"""把用户提示里的图片路径变成 vision 消息片段。

触发方式：资源管理器里 Ctrl+C 复制图片文件 → 终端 Ctrl+V 粘贴 → 提示里多出一段
路径文本。agent 认出这是个存在的图片文件，就作为图片发出去，而不是只把路径当文字。

不碰剪贴板 API，也不依赖 PIL：缩图走 Windows 自带的 System.Drawing（.NET）。
"""

import base64
import ctypes
import os
import re
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

MAX_SIDE = 1024  # 长边上限：4K 截图直接发，vision token 和请求体都会炸
SMALL_ENOUGH = 200 * 1024  # 已经够小的 jpg 就不折腾了

_EXT = r"(?:png|jpe?g|webp|bmp)"
_PATTERN = re.compile(
    rf'"([^"\n]+\.{_EXT})"'  # "C:\path\a.png"
    rf"|'([^'\n]+\.{_EXT})'"  # 'C:\path\a.png'
    rf"|([^\s\"'<>|]+\.{_EXT})",  # 裸路径（相对/绝对都认，is_file 才作数）
    re.IGNORECASE,
)

_RESIZE_PS = r"""
Add-Type -AssemblyName System.Drawing
$src = [System.Drawing.Image]::FromFile($env:SRC)
try {
  $s = [Math]::Min(1.0, __MAX__ / [Math]::Max($src.Width, $src.Height))
  $w = [int]($src.Width * $s); $h = [int]($src.Height * $s)
  $bmp = New-Object System.Drawing.Bitmap($w, $h)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = 'HighQualityBicubic'
  $g.DrawImage($src, 0, 0, $w, $h)
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() |
    Where-Object { $_.MimeType -eq 'image/jpeg' }
  $params = New-Object System.Drawing.Imaging.EncoderParameters(1)
  $params.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter(
    [System.Drawing.Imaging.Encoder]::Quality, 75L)
  $bmp.Save($env:DST, $codec, $params)
  "$w x $h"
} finally { $src.Dispose() }
"""


def find_images(text: str) -> list[Path]:
    """从一段提示里找出真实存在的图片文件路径（保序去重）。"""
    found: list[Path] = []
    for match in _PATTERN.finditer(text or ""):
        raw = next(g for g in match.groups() if g)
        path = Path(raw.strip().strip('"').strip("'"))
        if path.is_file() and path not in found:
            found.append(path)
    return found


def _shrink(path: Path) -> bytes | None:
    """长边超限就缩到 MAX_SIDE 并存成 JPEG。返回新文件的字节。"""
    out = Path(tempfile.gettempdir()) / f"agent-img-{path.stem[:20]}.jpg"
    script = _RESIZE_PS.replace("__MAX__", str(MAX_SIDE))
    env = {"SRC": str(path), "DST": str(out), "PATH": __import__("os").environ["PATH"]}
    r = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, timeout=60,
    )
    if r.returncode != 0 or not out.exists():
        return None
    data = out.read_bytes()
    out.unlink(missing_ok=True)
    return data


def to_data_url(path: Path) -> str | None:
    """图片文件 → data URL。缩小失败就退回原文件。"""
    if not path.is_file():
        return None
    mime = "jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else path.suffix.lower()[1:]
    data = None
    if sys.platform == "win32" and not (
        path.suffix.lower() in (".jpg", ".jpeg") and path.stat().st_size <= SMALL_ENOUGH
    ):
        data = _shrink(path)
        mime = "jpeg" if data else mime
    if data is None:
        data = path.read_bytes()
    return f"data:image/{mime};base64,{base64.b64encode(data).decode()}"


"""剪贴板垫片：终端不给粘贴时，我们自己去拿。

有的控制台会把 Ctrl+V 原样回显成 ^V（0x16），而不是把内容粘进 stdin。
遇到这种就向 Windows 剪贴板要图片，没有图再要文本。
"""
GRAB_PS = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$img = [System.Windows.Forms.Clipboard]::GetImage()
if (-not $img) { exit 1 }
$img.Save($env:DST, [System.Drawing.Imaging.ImageFormat]::Png)
"""

# 每次启动算一个会话：图片各存各的文件夹，不堆在一起
SESSION_ID = f"{datetime.now():%Y%m%d-%H%M%S}"
CLIP_DIR = Path("output") / "images" / SESSION_ID
CTRL_V = "\x16"


def _pwsh(script: str, **env_extra: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ["PATH"], **env_extra}
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, timeout=60,
    )


def grab_clipboard_image() -> Path | None:
    """剪贴板里的图存成 PNG 返回路径；只复制了图片文件（CF_HDROP）就返回那个文件。"""
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    out = CLIP_DIR / f"clip-{datetime.now():%Y%m%d-%H%M%S-%f}.png"
    if _pwsh(GRAB_PS, DST=str(out)).returncode == 0 and out.exists():
        return out
    files = grab_clipboard_files()
    return files[0] if files else None


def grab_clipboard_files() -> list[Path]:
    """剪贴板里的文件列表（资源管理器 Ctrl+C 出来的那种），只留图片。"""
    out = Path(tempfile.gettempdir()) / "agent-clip-files.txt"
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "[IO.File]::WriteAllText($env:DST,"
        " ([System.Windows.Forms.Clipboard]::GetFileDropList() -join \"`n\"),"
        " [Text.Encoding]::UTF8)"
    )
    if _pwsh(script, DST=str(out)).returncode != 0 or not out.exists():
        return []
    lines = out.read_text(encoding="utf-8", errors="replace").splitlines()
    out.unlink(missing_ok=True)
    return [p for p in (Path(l.strip()) for l in lines if l.strip()) if p.suffix.lower()[1:] in
            ("png", "jpg", "jpeg", "webp", "bmp") and p.is_file()]


def grab_clipboard_text() -> str:
    """剪贴板文本。经临时文件读，不经控制台输出——管道下 pwsh 会按代码页写，读回来是乱码。"""
    out = Path(tempfile.gettempdir()) / "agent-clip.txt"
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "[IO.File]::WriteAllText($env:DST, [System.Windows.Forms.Clipboard]::GetText(),"
        " [Text.Encoding]::UTF8)"
    )
    if _pwsh(script, DST=str(out)).returncode != 0 or not out.exists():
        return ""
    text = out.read_text(encoding="utf-8-sig", errors="replace").strip()
    out.unlink(missing_ok=True)
    return text


def ctrl_v_count(prompt: str) -> int:
    """终端可能回显 0x16，也可能真塞两个字符 '^V'，两种都算。"""
    return prompt.count(CTRL_V) + prompt.replace(CTRL_V, "").count("^V")


def expand_ctrl_v(prompt: str, verbose: bool = True) -> str:
    """把输入里的 ^V 换成剪贴板内容：有图给图片路径，否则给文本。"""
    seen = ctrl_v_count(prompt)
    if not seen:
        return prompt
    text = prompt.replace(CTRL_V, "").replace("^V", "")
    image = grab_clipboard_image()
    if image:
        if verbose:
            print(f"[剪贴板] 取到图片：{image.resolve()}", flush=True)
        return f"{text} {image.resolve()}".strip()
    clip = grab_clipboard_text()
    if clip:
        if verbose:
            print(f"[剪贴板] 没有图片，取到文本 {len(clip)} 字", flush=True)
        return (text + clip).strip()
    if verbose:
        print(
            "[剪贴板] 检测到 ^V，但剪贴板里既没有图片也没有文本 —— "
            "确认一下复制的是图片文件本身（或截图后的位图）",
            flush=True,
        )
    return text.strip()



# ---------- Ctrl+V 看守：只有真的按了键才抓，复制本身不算 ----------

VK_CONTROL, VK_V = 0x11, 0x56


def _key_down(vk: int) -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


class PasteWatcher(threading.Thread):
    """轮询键盘状态，检测 Ctrl+V 按下的那一刻就抓图并显示。

    用 GetAsyncKeyState 而不是读 stdin：控制台的行编辑（含中文输入法）照常用，
    我们只是旁观按键状态，不动输入流。
    """

    def __init__(self, interval: float = 0.03, prompt: str = "You> "):
        super().__init__(daemon=True)
        self.interval = interval
        self.prompt = prompt
        self.image: Path | None = None
        self._stop_event = threading.Event()

    def run(self):
        was_down = False
        while not self._stop_event.wait(self.interval):
            down = _key_down(VK_CONTROL) and _key_down(VK_V)
            if down and not was_down:
                self._on_paste()
            was_down = down

    def _on_paste(self):
        image = grab_clipboard_image()
        if not image:
            return  # 文本粘贴归终端自己处理，别插话、别擦掉已粘贴的行
        self.image = image
        self._announce(f"[图片] 已捕获 {image.resolve()}（直接回车就发送）")

    def _announce(self, text: str):
        # 回车 + 清行：抹掉当前输入行，免得提示符和提示语糊在一起
        msg = f"\r\x1b[K{text}\n"
        sys.stdout.write(msg + self.prompt)
        sys.stdout.flush()

    def stop(self):
        self._stop_event.set()


def user_content(text: str, images: list[Path]) -> str | list[dict]:
    """提示 + 图片 → OpenAI vision 的 content。没有图就还是纯文本。"""
    if not images:
        return text
    parts: list[dict] = [{"type": "text", "text": text.strip() or "请看这张图"}]
    for path in images:
        url = to_data_url(path)
        if url:
            parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts if len(parts) > 1 else text
