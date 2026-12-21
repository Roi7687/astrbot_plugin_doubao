"""真实验证 /db登录 的二维码截图链路（不扫码，短超时后自动退出）。"""
import os
import shutil
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.config import QR_FILE, STATE_FILE

_HAD_STATE = os.path.exists(STATE_FILE)
if _HAD_STATE:
    print("SKIP: auth_state.json already exists; login probe would not overwrite real state")
    sys.exit(0)

from core.login_core import DoubaoAuthenticator, LoginTaskState


def main():
    state = LoginTaskState()
    state.wait_seconds = 8
    auth = DoubaoAuthenticator()
    t0 = time.time()
    th = threading.Thread(target=auth.execute_login_flow, args=(state,), daemon=True)
    th.start()
    # 只轮询事件（事件对象由 login_core 创建）
    while not state.qr_ready.is_set() and not state.done.is_set() and time.time() - t0 < 70:
        time.sleep(0.2)
    print("QR_READY", state.qr_ready.is_set(), "elapsed", round(time.time() - t0, 1))
    if state.qr_ready.is_set():
        print("QR_PATH", state.qr_path, "exists", os.path.exists(state.qr_path), "size", os.path.getsize(state.qr_path) if state.qr_path and os.path.exists(state.qr_path) else None)
        shutil.copyfile(state.qr_path, os.path.join(os.path.dirname(__file__), "captured_login_qr.png"))
    th.join(timeout=40)
    print("DONE", state.done.is_set(), "success", state.success, "error", repr(state.error)[:800], "elapsed", round(time.time() - t0, 1))
    if os.path.exists(QR_FILE):
        os.remove(QR_FILE)
    if os.path.exists(STATE_FILE):
        print("UNEXPECTED_STATE_FILE_CREATED", os.path.getsize(STATE_FILE))


if __name__ == "__main__":
    main()
