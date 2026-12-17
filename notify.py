"""通知組長：LINE 為主，Windows 通知備用。Agent 只通知組長，不會傳訊息給組員。

LINE 使用 Messaging API 的推播（push message），只推給 .env 裡設定的組長本人。
需要 LINE_CHANNEL_ACCESS_TOKEN 與 LINE_USER_ID，不需要 Webhook。
"""
import os
import subprocess
from core import netguard

from dotenv import load_dotenv

LINE_PUSH = "https://api.line.me/v2/bot/message/push"
LINE_MAX = 4900  # 單則訊息上限 5000 字，留一點空間
WIN_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def line_configured():
    load_dotenv(override=True)
    return bool(os.getenv("LINE_CHANNEL_ACCESS_TOKEN") and os.getenv("LINE_USER_ID"))


def send_line(text):
    """推播到組長的 LINE。成功回傳 (True, "")，失敗回傳 (False, 原因)。"""
    import requests
    if os.getenv("TEAMLEAD_NO_NOTIFY") == "1":  # 展示模式：不發任何通知
        return False, "展示模式不發通知"
    if netguard.isolated():  # D6b：模擬、展示、隔離測試環境不實際發送
        return False, netguard.reason()
    load_dotenv(override=True)
    token, uid = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", ""), os.getenv("LINE_USER_ID", "")
    if not token or not uid:
        return False, "還沒設定 LINE（.env 需要 LINE_CHANNEL_ACCESS_TOKEN 與 LINE_USER_ID）"
    chunks = [text[i:i + LINE_MAX] for i in range(0, len(text), LINE_MAX)][:5]  # 一次最多 5 則
    try:
        r = requests.post(LINE_PUSH, timeout=20, headers={"Authorization": f"Bearer {token}"},
                          json={"to": uid, "messages": [{"type": "text", "text": c} for c in chunks]})
    except requests.RequestException as e:
        return False, f"連不到 LINE：{type(e).__name__}"
    if r.status_code == 200:
        return True, ""
    reason = {401: "token 不正確或已失效", 400: "LINE_USER_ID 不正確，或你還沒把官方帳號加為好友",
              429: "這個月的免費訊息則數用完了，或傳送太頻繁"}.get(r.status_code, f"錯誤代碼 {r.status_code}")
    return False, reason


def send_windows(title, body):
    """Windows 右下角的通知，失敗時改用提示視窗。"""
    if netguard.isolated() or os.getenv("TEAMLEAD_NO_NOTIFY") == "1":
        return False, "隔離或禁止通知"
    if os.name != "nt":
        return False, "不是 Windows"
    esc = lambda s: s.replace("'", "''")[:250]  # noqa: E731
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        f"$x = $t.GetElementsByTagName('text'); $x.Item(0).AppendChild($t.CreateTextNode('{esc(title)}')) > $null;"
        f"$x.Item(1).AppendChild($t.CreateTextNode('{esc(body)}')) > $null;"
        "$n = [Windows.UI.Notifications.ToastNotification]::new($t);"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{WIN_APP_ID}').Show($n)"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
        return True, ""
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, body, title, 0x40 | 0x40000)
            return True, ""
        except Exception as e:
            return False, str(e)


def send(title, body, pid=None):
    """先試 LINE，不行再用 Windows 通知。回傳實際使用的管道，例如「LINE」「Windows 通知」或「失敗：原因」。"""
    import db
    if netguard.isolated() or os.getenv("TEAMLEAD_NO_NOTIFY") == "1":
        if pid:
            db.log(pid, "系統", "通知組長（展示模式，未發送）", result=title)
        return "展示模式：未發送"
    ok, why = send_line(f"【{title}】\n{body}") if line_configured() else (False, "還沒設定 LINE")
    channel = "LINE"
    if not ok:
        ok2, why2 = send_windows(title, body[:250])
        channel = "Windows 通知" if ok2 else f"失敗：{why}，{why2}"
        if line_configured():
            channel += f"（LINE 失敗：{why}）"
    if pid:
        db.log(pid, "系統", "通知組長", basis=channel, result=title)
    return channel
