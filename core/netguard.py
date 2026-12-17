"""實際對外傳輸的共同閘門（D6b）。

模擬模式（LLM_MOCK）、展示模式（TEAMLEAD_DEMO=1）、隔離測試（TEAMLEAD_ISOLATED=1）下，任何實際對外傳輸一律拒絕，
在發送前檢查，不先嘗試連線再回報失敗。假傳輸（測試替身）不受影響，結果標示模擬。
這個模組不依賴其他模組，通知與學習平台的舊程式也能使用。
"""
import os


def isolated():
    return bool(os.getenv("LLM_MOCK")) or os.getenv("TEAMLEAD_DEMO") == "1" or os.getenv("TEAMLEAD_ISOLATED") == "1"


def reason():
    return "目前是模擬、展示或隔離測試環境，不會實際連線或送出任何資料"
