"""图片文件扩展名规范化（纯函数，无第三方依赖，可单测）。

**为什么需要这个模块（v2.3.4）**

DeepSeek 新版网页端把文件上传的校验改成了**扩展名白名单**：
`input[type=file]` 的 `accept` 变成一长串点号扩展名（实测 985 个，含
`.png/.jpg/.webp/.gif/...`，**不含 `.img`**），页面 `onChange` 里再按扩展名过滤，
不在白名单内的文件会被直接丢弃并弹提示：

    上传的文件包含暂未支持的文件格式，请转换文件格式后重试。支持PDF、DOC、XLSX、PPT、图片、文本、代码等。

插件此前把从 URL 下载的图片（例如引用的卡片封面）存成
``ais_img_<时间戳>_<hash>.img``，于是新版 UI 一律拒收 → 表现为
「上传缩略图未出现 ×3 → 图片上传超时」（真机复现：
同一张 PNG 改名为 ``.img`` 立即失败，改回 ``.png`` 立刻成功）。

本模块负责：按**文件头魔数**识别图片真实格式，给出 DeepSeek 接受的扩展名；
必要时把文件复制/重编码成合规扩展名。识别不了的非图片文件明确报错，
不再让调用方盲目重试。
"""

from __future__ import annotations

import os
import time

# DeepSeek 新 UI 扩展名白名单中的图片类扩展名（accept 里可查到的子集）
SUPPORTED_IMAGE_EXTS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".jpe",
        ".jfif",
        ".pjpeg",
        ".pjp",
        ".webp",
        ".gif",
        ".bmp",
        ".dib",
        ".ico",
        ".cur",
        ".svg",
        ".svgz",
        ".tif",
        ".tiff",
        ".avif",
        ".apng",
        ".heic",
        ".heif",
    }
)

# 文件头魔数 → 扩展名（按顺序匹配，前缀越具体越靠前）
_MAGIC_RULES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
    (b"\x00\x00\x01\x00", ".ico"),
)


def _is_webp(head: bytes) -> bool:
    return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def _is_svg(head: bytes) -> bool:
    try:
        text = head.lstrip()[:256].lower()
    except Exception:
        return False
    return text.startswith(b"<svg") or (text.startswith(b"<?xml") and b"<svg" in text)


def _ftyp_ext(head: bytes) -> str | None:
    """AVIF / HEIF 之类的 ISO-BMFF 容器：偏移 4 起为 'ftyp' + brand"""
    if len(head) < 12 or head[4:8] != b"ftyp":
        return None
    brand = head[8:12].lower()
    if brand in (b"avif", b"avis"):
        return ".avif"
    if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
        return ".heic"
    return None


def sniff_image_ext(head: bytes) -> str | None:
    """按文件头识别图片扩展名（识别不了返回 None）。"""
    if not head:
        return None
    for magic, ext in _MAGIC_RULES:
        if head.startswith(magic):
            return ext
    if _is_webp(head):
        return ".webp"
    ftyp = _ftyp_ext(head)
    if ftyp:
        return ftyp
    if _is_svg(head):
        return ".svg"
    return None


def is_supported_image_ext(path: str) -> bool:
    """扩展名是否在 DeepSeek 的图片白名单内。"""
    return os.path.splitext(path or "")[1].lower() in SUPPORTED_IMAGE_EXTS


def _copy_with_ext(path: str, ext: str) -> str:
    """在源文件同目录复制一份带合规扩展名的副本（保留原文件不动）。"""
    base = os.path.splitext(os.path.basename(path))[0] or "image"
    dest = os.path.join(
        os.path.dirname(os.path.abspath(path)),
        f"{base}_ais{ext}",
    )
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(
            os.path.dirname(os.path.abspath(path)),
            f"{base}_ais{n}{ext}",
        )
        n += 1
    with open(path, "rb") as src, open(dest, "wb") as dst:
        dst.write(src.read())
    return dest


def _reencode_as_png(path: str) -> str | None:
    """文件头识别不出来时，尝试用 Pillow 解码并重编码成 PNG（Pillow 缺失则放弃）。"""
    try:
        from PIL import Image as PILImage
    except Exception:
        return None
    try:
        with PILImage.open(path) as im:
            im.load()
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
            dest = os.path.join(
                os.path.dirname(os.path.abspath(path)),
                f"ais_reencoded_{int(time.time() * 1000)}.png",
            )
            im.save(dest, "PNG")
            return dest
    except Exception:
        return None


def ensure_supported_image_file(path: str) -> str:
    """保证返回的路径扩展名在 DeepSeek 白名单内。

    - 扩展名已合规 → 原样返回（零开销）
    - 扩展名不合规但文件头可识别 → 复制一份带正确扩展名的副本并返回
    - 文件头不可识别但 Pillow 能解码 → 重编码为 PNG 并返回
    - 都不是图片 → 抛 ValueError（调用方据此给出明确报错，而不是盲目重试）
    """
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"文件不存在: {path}")
    if is_supported_image_ext(path):
        return path

    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except Exception as e:
        raise ValueError(f"无法读取文件: {e}") from e

    ext = sniff_image_ext(head)
    if ext:
        return _copy_with_ext(path, ext)

    reencoded = _reencode_as_png(path)
    if reencoded:
        return reencoded

    raise ValueError(
        f"无法识别的图片格式（当前扩展名 {os.path.splitext(path)[1] or '无'}）；"
        "DeepSeek 新 UI 按扩展名白名单校验，请提供 png/jpg/webp/gif/bmp 等常见图片"
    )
