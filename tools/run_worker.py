"""在獨立的程序執行工作 worker（網頁伺服器用 TEAMLEAD_WORKER=external 啟動時使用）。

用法：python -m tools.run_worker            一直執行，按 Ctrl+C 停止
      python -m tools.run_worker --once     把目前可以執行的工作做完就結束
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv=None):
    ap = argparse.ArgumentParser(description="組長小助理 工作 worker")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    from core import worker
    print("啟動時對帳：", worker.reconcile() or "沒有中斷的工作")
    if a.once:
        for jid, status in worker.drain():
            print(f"工作 {jid}：{status}")
        return 0
    w = worker.Worker()
    w.start()
    print("worker 執行中，按 Ctrl+C 停止")
    try:
        while w.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        w.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
