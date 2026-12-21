"""豆包图片格式规范化测试（纯本地，不访问网络）。"""
import os
import shutil
import sys
import tempfile

from PIL import Image as PILImage

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.doubao_images import DOUBAO_IMAGE_EXTS, ensure_doubao_image


def main():
    tmp = tempfile.mkdtemp(prefix="db_images_test_")
    out_dir = os.path.join(tmp, "out")
    failed = []
    try:
        # 1. 白名单
        assert ".png" in DOUBAO_IMAGE_EXTS and ".jpg" in DOUBAO_IMAGE_EXTS and ".webp" in DOUBAO_IMAGE_EXTS
        assert ".gif" not in DOUBAO_IMAGE_EXTS and ".bmp" not in DOUBAO_IMAGE_EXTS

        # 2. 已在白名单 → 原样返回
        png = os.path.join(tmp, "red.png")
        PILImage.new("RGB", (8, 8), "red").save(png, "PNG")
        assert ensure_doubao_image(png, out_dir) == png

        # 3. 扩展名不在白名单但内容是 PNG → 复制成 .png
        bad = os.path.join(tmp, "wrong.img")
        shutil.copyfile(png, bad)
        fixed = ensure_doubao_image(bad, out_dir)
        assert fixed.lower().endswith(".png") and fixed != bad and os.path.getsize(fixed) == os.path.getsize(png)

        # 4. GIF（豆包 accept 不支持）→ Pillow 重编码成 PNG
        gif = os.path.join(tmp, "anim.gif")
        PILImage.new("P", (8, 8), 1).save(gif, "GIF")
        conv = ensure_doubao_image(gif, out_dir)
        assert conv.lower().endswith(".png") and conv != gif
        with PILImage.open(conv) as im:
            assert im.format == "PNG"

        # 5. 非图片 → ValueError
        txt = os.path.join(tmp, "note.txt")
        with open(txt, "w", encoding="utf-8") as f:
            f.write("not an image")
        try:
            ensure_doubao_image(txt, out_dir)
            failed.append("non-image did not raise")
        except ValueError:
            pass

        # 6. 不存在 → FileNotFoundError
        try:
            ensure_doubao_image(os.path.join(tmp, "missing.png"), out_dir)
            failed.append("missing did not raise")
        except FileNotFoundError:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failed:
        for line in failed:
            print("FAIL:", line)
        print("DOUBAO IMAGES: FAILED")
        sys.exit(1)
    print("ALL DOUBAO IMAGE CHECKS PASSED")


if __name__ == "__main__":
    main()
