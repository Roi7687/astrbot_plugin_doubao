"""真实人工扫码登录测试：输出二维码并等待用户扫码，成功后保留 auth_state.json。

运行方式：后台启动，轮询 tests/login_live_ready.txt；扫码完成后进程自行退出。
"""
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.config import QR_FILE, STATE_FILE
from core.login_core import DoubaoAuthenticator, LoginTaskState

READY_FILE = os.path.join(ROOT, "tests", "login_live_ready.txt")
STATUS_FILE = os.path.join(ROOT, "tests", "login_live_status.json")
SCAN_FILE = os.path.join(ROOT, "tests", "login_qr_scan.png")


def write_status(**kw):
    kw["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump(kw, f, ensure_ascii=False, indent=2)


def main():
    if os.path.exists(STATE_FILE):
        # 不覆盖已有真实凭证；让测试者先备份/移走
        print("ERROR: auth_state.json already exists; refuse to overwrite", flush=True)
        sys.exit(2)
    for p in (READY_FILE, STATUS_FILE, SCAN_FILE):
        if os.path.exists(p):
            os.remove(p)
    if os.path.exists(QR_FILE):
        os.remove(QR_FILE)
    wait_seconds = int(os.environ.get("DOUBAO_LOGIN_WAIT_SECONDS", "240"))
    state = LoginTaskState()
    state.wait_seconds = wait_seconds
    write_status(state="starting", qr_path=QR_FILE, scan_path=SCAN_FILE, wait_seconds=wait_seconds)
    print(f"STARTING wait_seconds={wait_seconds}", flush=True)
    auth = DoubaoAuthenticator()
    th = threading.Thread(target=auth.execute_login_flow, args=(state,), daemon=True)
    th.start()
    t0 = time.time()
    while not state.qr_ready.is_set() and not state.done.is_set() and time.time() - t0 < wait_seconds + 20:
        time.sleep(0.15)
    if not state.qr_ready.is_set():
        write_status(state="failed_before_qr", success=state.success, error=repr(state.error), done=state.done.is_set())
        print("NO_QR", repr(state.error), flush=True)
        th.join(timeout=15)
        return
    # qrcode.png 由登录线程先保存文件再 set(qr_ready)；再放大 4 倍（最近邻）方便手机扫
    qr_stat = os.stat(QR_FILE)
    scan_info = {}
    try:
        from PIL import Image

        im = Image.open(QR_FILE).convert("RGB")
        up = im.resize((im.width * 4, im.height * 4), Image.Resampling.NEAREST)
        up.save(SCAN_FILE, "PNG")
        scan_info = {"size": [up.width, up.height], "file_size": os.path.getsize(SCAN_FILE)}
    except Exception as e:
        scan_info = {"error": repr(e)}
    with open(READY_FILE, "w", encoding="utf-8") as f:
        json.dump({"qr_file": QR_FILE, "scan_file": SCAN_FILE, "qr_size": qr_stat.st_size, **scan_info}, f, ensure_ascii=False)
    write_status(state="waiting_scan", qr_path=QR_FILE, scan_path=SCAN_FILE, **scan_info)
    print("QR_READY", json.dumps({"qr_file": QR_FILE, "scan_file": SCAN_FILE, **scan_info}, ensure_ascii=False), flush=True)
    while not state.done.is_set() and time.time() - t0 < wait_seconds + 30:
        time.sleep(0.5)
    th.join(timeout=10)
    if state.success:
        write_status(state="success", success=True, auth_state_exists=os.path.exists(STATE_FILE), auth_state_size=(os.path.getsize(STATE_FILE) if os.path.exists(STATE_FILE) else 0))
        print("LOGIN_SUCCESS", os.path.exists(STATE_FILE), os.path.getsize(STATE_FILE) if os.path.exists(STATE_FILE) else 0, flush=True)
    else:
        write_status(state="failed", success=False, error=repr(state.error), auth_state_exists=os.path.exists(STATE_FILE))
        print("LOGIN_FAILED", repr(state.error), flush=True)


if __name__ == "__main__":
    main()
