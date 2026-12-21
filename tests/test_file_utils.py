"""图片扩展名规范化单元测试（纯函数，无第三方硬依赖；Pillow 可选）。

对应 v2.3.4 修复：DeepSeek 新 UI 按**扩展名白名单**校验上传文件，
插件把下载的图片存成 `.img` 会被直接拒收（实测「上传缩略图未出现 ×3 →
图片上传超时」）。本测试覆盖魔数识别、扩展名规范化与非法文件报错。
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.file_utils import (
    SUPPORTED_IMAGE_EXTS,
    ensure_supported_image_file,
    is_supported_image_ext,
    sniff_image_ext,
)

# 1x1 PNG（真实字节）
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05"
    b"\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPG_HEAD = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
GIF_HEAD = b"GIF89a\x01\x00\x01\x00\x80\x00\x00"
WEBP_HEAD = b"RIFF\x1a\x00\x00\x00WEBPVP8 "
BMP_HEAD = b"BM\x3a\x00\x00\x00\x00\x00\x00\x00"
TIFF_LE = b"II*\x00\x08\x00\x00\x00"
ICO_HEAD = b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00"
AVIF_HEAD = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00"
SVG_HEAD = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"></svg>'


def check_sniff(failed):
    cases = [
        ("png", PNG, ".png"),
        ("jpg", JPG_HEAD, ".jpg"),
        ("gif", GIF_HEAD, ".gif"),
        ("webp", WEBP_HEAD, ".webp"),
        ("bmp", BMP_HEAD, ".bmp"),
        ("tiff", TIFF_LE, ".tif"),
        ("ico", ICO_HEAD, ".ico"),
        ("avif", AVIF_HEAD, ".avif"),
        ("svg", SVG_HEAD, ".svg"),
        ("空数据", b"", None),
        ("非图片", b"hello world, not an image", None),
        ("PDF", b"%PDF-1.7\n", None),
    ]
    for name, data, expect in cases:
        got = sniff_image_ext(data)
        if got != expect:
            failed.append(f"sniff [{name}]: {got!r} != {expect!r}")


def check_ext_whitelist(failed):
    if ".img" in SUPPORTED_IMAGE_EXTS:
        failed.append("白名单不应包含 .img")
    for good in ("a.png", "b.JPG", "c.webp", "d.gif", "e.bmp", "f.jpeg", "g.svg"):
        if not is_supported_image_ext(good):
            failed.append(f"is_supported_image_ext({good!r}) 应为 True")
    for bad in ("a.img", "b.bin", "c", "d.tmp.jpg.img", "e.pdf"):
        if is_supported_image_ext(bad):
            failed.append(f"is_supported_image_ext({bad!r}) 应为 False")


def check_ensure(tmp, failed):
    # ① 扩展名已合规 → 原样返回（不复制）
    ok = os.path.join(tmp, "already_ok.png")
    open(ok, "wb").write(PNG)
    if ensure_supported_image_file(ok) != ok:
        failed.append("合规扩展名不应被改动")
    if len([f for f in os.listdir(tmp) if f.startswith("already_ok")]) != 1:
        failed.append("合规扩展名不应产生副本")

    # ② `.img` + PNG 内容 → 复制成 .png，字节一致，原文件保留（这就是线上 bug 场景）
    bad = os.path.join(tmp, "ais_img_123_456.img")
    open(bad, "wb").write(PNG)
    fixed = ensure_supported_image_file(bad)
    if not fixed.endswith(".png"):
        failed.append(f"'.img' 应被规范化为 .png，实际 {fixed!r}")
    if open(fixed, "rb").read() != PNG:
        failed.append("规范化后内容不一致")
    if not os.path.exists(bad):
        failed.append("原文件不应被删除")

    # ③ 扩展名未知但魔数可识别（.dat 里是 GIF）→ 复制成 .gif
    gif = os.path.join(tmp, "pic.dat")
    open(gif, "wb").write(GIF_HEAD)
    if not ensure_supported_image_file(gif).endswith(".gif"):
        failed.append("魔数为 GIF 的 .dat 应被规范化为 .gif")

    # ④ 非图片（Pillow 也解不了）→ ValueError
    junk = os.path.join(tmp, "junk.img")
    open(junk, "wb").write(b"hello world, definitely not an image")
    try:
        ensure_supported_image_file(junk)
        failed.append("非图片文件应抛 ValueError")
    except ValueError:
        pass
    except Exception as e:
        failed.append(f"非图片文件应抛 ValueError，实际 {type(e).__name__}: {e}")

    # ⑤ 文件不存在 → FileNotFoundError
    try:
        ensure_supported_image_file(os.path.join(tmp, "nope.png"))
        failed.append("不存在的文件应抛 FileNotFoundError")
    except FileNotFoundError:
        pass

    # ⑥ Pillow 可解码但魔数不认识的格式（PPM）→ 重编码为 PNG（Pillow 缺失则跳过）
    try:
        from PIL import Image as PILImage

        ppm = os.path.join(tmp, "plain.dat")
        PILImage.new("RGB", (8, 8), (10, 20, 30)).save(ppm, "PPM")
        out = ensure_supported_image_file(ppm)
        if not out.endswith(".png"):
            failed.append(f"PPM(.dat) 应被重编码为 .png，实际 {out!r}")
        else:
            with PILImage.open(out) as im:
                if im.size != (8, 8):
                    failed.append(f"重编码后尺寸异常: {im.size}")
    except ImportError:
        pass
    except Exception as e:
        failed.append(f"PPM 重编码异常: {type(e).__name__}: {e}")

    # ⑦ 重名副本不覆盖已有文件
    dup = os.path.join(tmp, "dup.img")
    open(dup, "wb").write(PNG)
    first = ensure_supported_image_file(dup)
    second = ensure_supported_image_file(dup)
    if first == second:
        failed.append("重复规范化应生成不同文件名（不覆盖）")
    if not (os.path.exists(first) and os.path.exists(second)):
        failed.append("两次规范化结果都应存在")


def main():
    failed = []
    tmp = tempfile.mkdtemp(prefix="ais_file_utils_")
    try:
        check_sniff(failed)
        check_ext_whitelist(failed)
        check_ensure(tmp, failed)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        for line in failed:
            print(f"FAIL: {line}")
        print(f"FILE UTILS: {len(failed)} CHECK(S) FAILED")
        sys.exit(1)
    print("ALL FILE UTILS CHECKS PASSED")


if __name__ == "__main__":
    main()
