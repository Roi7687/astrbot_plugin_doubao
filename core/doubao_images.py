"""豆包附件上传的图片规范化（纯函数，可单测）。

2026-12 实测豆包聊天页的 ``input[data-testid="upload-file-input"]`` 的 accept：
.pdf/.txt/.csv/.docx/.doc/.xlsx/.xls/.pptx/.ppt/.md/.mobi/.epub/
.png/.jpeg/.jpg/.webp/.mp3/...（gif/bmp 等不在图片白名单内）。
本模块只处理图片：不在豆包图片白名单内的格式，复制/重编码为 .png。
"""

from __future__ import annotations

import hashlib
import os
import time

from .config import TMP_DIR
from .file_utils import sniff_image_ext

# 豆包 2026-12 网页端 accept 里的图片扩展名（大小写不敏感）
DOUBAO_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def _unique_dest(stem: str, ext: str, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    digest = hashlib.sha1((stem + str(time.time_ns())).encode("utf-8")).hexdigest()[:10]
    dest = os.path.join(out_dir, f"db_img_{digest}{ext}")
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(out_dir, f"db_img_{digest}_{n}{ext}")
        n += 1
    return dest


def ensure_doubao_image(path: str, out_dir: str | None = None) -> str:
    """保证返回的图片文件扩展名在豆包网页端白名单内。

    - 扩展名已在白名单：原样返回；
    - 扩展名不在白名单，但魔数显示是 png/jpg/webp：复制成正确扩展名；
    - 其它能被 Pillow 解码的图片（gif/bmp/tiff...）：重编码成 PNG；
    - 非图片或不存在：抛 ValueError / FileNotFoundError。
    """
    if not path or not os.path.isfile(path):
        raise FileNotFoundError(f"图片不存在: {path}")
    out_dir = out_dir or TMP_DIR
    ext = os.path.splitext(path)[1].lower()
    if ext in DOUBAO_IMAGE_EXTS:
        return path

    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except Exception as e:
        raise ValueError(f"无法读取图片: {e}") from e

    sniffed = sniff_image_ext(head)
    if sniffed in DOUBAO_IMAGE_EXTS:
        dest = _unique_dest(os.path.splitext(os.path.basename(path))[0], sniffed, out_dir)
        with open(path, "rb") as src, open(dest, "wb") as dst:
            dst.write(src.read())
        return dest

    try:
        from PIL import Image as PILImage, ImageOps
    except Exception as e:
        raise ValueError(f"图片格式 {ext or '无扩展名'} 不在豆包白名单，且 Pillow 不可用") from e

    try:
        with PILImage.open(path) as im:
            im.seek(0)
            im.load()
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
            dest = _unique_dest(os.path.splitext(os.path.basename(path))[0], ".png", out_dir)
            im.save(dest, "PNG")
            return dest
    except Exception as e:
        raise ValueError(
            f"无法把图片转为豆包支持的 png/jpg/webp 格式（{os.path.basename(path)}）: {e}"
        ) from e
