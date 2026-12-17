"""呼叫語言模型的共用模組。所有 Agent 都透過這裡呼叫模型，之後要換模型只需改這個檔案。"""
import json
import contextlib
import contextvars
from datetime import datetime
from pathlib import Path
import os
import re
import time

from dotenv import load_dotenv

load_dotenv()

_client = None


class StreamInterrupted(RuntimeError):
    """串流途中斷掉（網路、逾時、伺服器錯誤）。partial 是已經收到的文字，呼叫端保留，不重新呼叫、不補寫。"""

    def __init__(self, message, partial=""):
        super().__init__(message)
        self.partial = partial


class LLMError(RuntimeError):
    """模型呼叫失敗或回傳內容無法解析時拋出，畫面會顯示原因，不會自行假設結果。"""


_reserved = contextvars.ContextVar("model_attempt_reserved", default=False)


@contextlib.contextmanager
def _attempt(model, prompt, system, streaming):
    from core import gate, model_budget, netguard
    if netguard.isolated():
        # Public calls return mock output before this point. The real client
        # also refuses isolated execution, including direct helper calls.
        yield get_client()
        return
    pid, purpose, rev = gate.attempt_scope()
    if purpose == model_budget.PROBE and (prompt != model_budget.SAMPLE or system or not streaming):
        raise gate.GateRefused("單次測試只能傳送內建合成文字。")
    try:
        def validate():
            gate.validate_dispatch(model, prompt, system)
        ticket = model_budget.reserve(pid, model, purpose, rev=rev, validate=validate)
    except model_budget.RuleViolation as ex:
        raise gate.GateRefused(str(ex)) from ex
    marker = _reserved.set(True)
    try:
        client = get_client()
    finally:
        _reserved.reset(marker)
    try:
        model_budget.dispatch(pid, model, purpose, rev, ticket, validate)
    except model_budget.RuleViolation as ex:
        raise gate.GateRefused(str(ex)) from ex
    if os.getenv("TEAMLEAD_UAT"):
        from core import station
        marker=station._lane.set("Gemini")
        try:
            yield client
        finally:
            station._lane.reset(marker)
            client.close()
    else:
        yield client
    # A failed or interrupted attempt remains reserved. Never infer a refund.
    model_budget.settle(*ticket, 0)


def get_client():
    from core import gate, netguard
    if netguard.isolated() or not gate.via_gate() or not _reserved.get():
        raise LLMError("未經授權的模型用戶端操作。")
    if os.getenv("TEAMLEAD_UAT"):
        from core import station
        station.require("Gemini")
        key=station._secret.get()
        if not key:
            raise LLMError("缺少本人單次授權。")
        from google import genai
        from google.genai import types
        return genai.Client(api_key=key,http_options=types.HttpOptions(
            timeout=STREAM_TIMEOUT_MS,retry_options=types.HttpRetryOptions(attempts=1)))
    global _client
    if _client is None:
        from google import genai

        key = os.getenv("GEMINI_API_KEY")
        if not key or key.startswith("在這裡"):
            raise LLMError("找不到 GEMINI_API_KEY，請確認 .env 檔案已建立並填入金鑰。")
        from google.genai import types
        options = types.HttpOptions(timeout=STREAM_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1))
        _client = genai.Client(api_key=key, http_options=options)
    return _client


def main_model():
    if os.getenv("TEAMLEAD_FORMAL")=="1":
        from core import formal
        try: return formal.choose("一般",False)[1]
        except Exception: return ""
    return os.getenv("MODEL_MAIN", "")


def review_model():
    return os.getenv("MODEL_REVIEW", "") or main_model()


def fallback_model():
    """主要模型忙碌時改用的備用模型，可以不設定。"""
    return os.getenv("MODEL_FALLBACK", "")


last_model = ""  # 最近一次實際回應的模型，寫進紀錄用
last_finish = ""  # 最近一次回覆結束的原因，MAX_TOKENS 代表回覆太長被截斷
MAX_OUTPUT = 32768  # Gemini 回覆長度上限。目標與任務的 JSON 很長，預設值可能不夠


BUSY_CODES = (429, 500, 503)
BUSY_TEXT = {
    429: "免費額度每分鐘的使用量暫時用完了，通常等一分鐘就會恢復",
    500: "Google 的伺服器發生暫時錯誤",
    503: "Google 的伺服器目前太多人在用，這是暫時的，不是你的設定或文件有問題",
}


STUDENT_ID = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]\d{7,9}(?!\d)")


def mask_ids(text):
    """送給模型前把學號遮掉，例如 BXXXXXXXX 變成＜學號＞。名單與成果裡的學號都不會離開電腦。"""
    return STUDENT_ID.sub("＜學號＞", text or "")


def generate(prompt, model=None, system=None, want_json=False, max_retries=4, task=""):
    """送出一次請求。遇到限流（429）或伺服器忙碌（500、503）時，等待後自動重試。
    重試仍失敗且有設定備用模型時，改用備用模型再試。"""
    global last_model
    prompt, system = mask_ids(prompt), (mask_ids(system) if system else system)
    from core import netguard
    if netguard.isolated():  # 模擬、展示、隔離測試一律模擬，不會因為重新讀 .env 而改成真的呼叫（D6c 統一判斷）
        from mock_llm import mock_reply

        last_model = "mock"
        return mock_reply(task, prompt)

    from core import gate
    if not gate.via_gate():  # 真的要送出時，只能經過安全閘道（core/gate.py）
        raise LLMError("模型呼叫必須經過安全閘道，這次沒有送出任何內容。")
    from core import formal
    if formal.enabled(): return formal.infer(prompt,system,want_json)
    model = model or main_model()
    if not model:
        raise LLMError("尚未設定模型，請在 .env 填入 MODEL_MAIN。")
    try:
        if os.getenv("TEAMLEAD_UAT")=="Ollama":
            from core import station
            return station.infer(model,prompt,system,want_json)
        return _call(model, prompt, system, want_json, max_retries)
    except _Busy as e:
        backup = fallback_model()
        if backup and backup != model:
            print(f"{model} 持續忙碌，改用備用模型 {backup}……")
            try:
                return _call(backup, prompt, system, want_json, 1)
            except _Busy as e2:
                if e.daily and e2.daily:
                    raise LLMError(f"主要模型與備用模型{DAILY_TEXT}。") from e2
                raise LLMError(f"主要模型與備用模型都暫時無法使用（代碼 {e2.code}）：{_why(e2)}。請過幾分鐘再試。") from e2
        if e.daily or e.too_big:
            raise LLMError(f"{model}：{_why(e)}。可以在 .env 設定 MODEL_FALLBACK 改用其他模型。") from e
        raise LLMError(f"模型暫時無法使用（代碼 {e.code}）：{BUSY_TEXT[e.code]}。已自動重試 {max_retries} 次，請過幾分鐘再試。") from e


def _why(e):
    if e.daily:
        return DAILY_TEXT
    return TOO_BIG_TEXT if e.too_big else BUSY_TEXT[e.code]


class _Busy(Exception):
    def __init__(self, code, daily=False, too_big=False):
        super().__init__(code)
        self.code = code
        self.daily = daily
        self.too_big = too_big


TOO_BIG_TEXT = "這次送出的內容超過這個模型免費版每分鐘能處理的字數，等待重試也不會成功"


def _is_too_big(e):
    """429 若是「每分鐘輸入字數」超過上限，單次請求就超量，重試沒有用。"""
    text = f"{e.message} {e.details}"
    return e.code == 429 and "input_token" in text


DAILY_TEXT = "今天的免費額度已經用完，再等也不會恢復。額度大約在台灣時間下午 4 點重置（美國太平洋時間半夜）"


def _is_daily(e):
    """429 若是「每日」額度用完，回應內容會提到 PerDay。"""
    text = f"{e.message} {e.details}"
    return e.code == 429 and ("PerDay" in text or "per day" in text.lower())


def _call(model, prompt, system, want_json, max_retries):
    global last_model
    from google.genai import errors, types

    # Gemma 系列不支援系統指示與 JSON 模式，改為把指示放進提示內容
    is_gemma = model.startswith("gemma")
    if is_gemma and system:
        prompt = f"{system}\n\n{prompt}"
        system = None
    config = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json" if (want_json and not is_gemma) else None,
        max_output_tokens=None if is_gemma else MAX_OUTPUT,
    )

    wait = 10
    for attempt in range(max_retries + 1):
        try:
            with _attempt(model, prompt, system, False) as client:
                resp = client.models.generate_content(model=model, contents=prompt, config=config)
            global last_finish
            try:
                last_finish = str(resp.candidates[0].finish_reason or "")
            except (AttributeError, IndexError, TypeError):
                last_finish = ""
            if not resp.text:
                raise LLMError("模型沒有回傳內容。")
            last_model = model
            return resp.text
        except errors.APIError as e:
            if e.code in BUSY_CODES:
                if _is_daily(e):  # 每日額度用完，重試沒有用，直接換備用模型或告知
                    print(f"{model} 今天的額度已用完，不再重試。")
                    raise _Busy(e.code, daily=True) from e
                if _is_too_big(e) and attempt >= 1:  # 等過一次仍超量，代表單次內容太大
                    print(f"{model} 每分鐘能處理的字數不夠這次的內容，不再重試。")
                    raise _Busy(e.code, too_big=True) from e
                if attempt < max_retries:
                    print(f"{model} 暫時無法回應（代碼 {e.code}），{wait} 秒後重試……")
                    time.sleep(wait)
                    wait *= 2
                    continue
                raise _Busy(e.code) from e
            raise LLMError(f"呼叫模型失敗（代碼 {e.code}）：{e.message}") from e


STREAM_TIMEOUT_MS = 60_000   # 串流時單次等待模型回應的上限（毫秒），網路卡住時不會一直等
MOCK_PIECE = 7               # 模擬串流每段的字數（讓測試能看到逐段寫入）


def generate_stream(prompt, model=None, system=None, task="", max_retries=2):
    """真正的模型串流：逐段產生文字。只在還沒收到任何內容時重試或改用備用模型，收到內容後中斷就丟出
    StreamInterrupted（帶已收到的部分），不重新開始，避免同一段回答出現兩次。"""
    global last_model
    prompt, system = mask_ids(prompt), (mask_ids(system) if system else system)
    from core import netguard
    if netguard.isolated():  # D6c 統一判斷
        from mock_llm import mock_stream_text
        last_model = "mock"
        text = mock_stream_text(task, prompt)
        for i in range(0, len(text), MOCK_PIECE):
            yield text[i:i + MOCK_PIECE]
        return
    from core import gate
    if not gate.via_gate():
        raise LLMError("模型呼叫必須經過安全閘道，這次沒有送出任何內容。")
    from core import formal
    if formal.enabled():
        yield formal.infer(prompt,system,False)
        return
    model = model or main_model()
    if not model:
        raise LLMError("尚未設定模型，請在 .env 填入 MODEL_MAIN。")
    try:
        if os.getenv("TEAMLEAD_UAT")=="Ollama":
            from core import station
            yield station.infer(model,prompt,system,False)
            return
        yield from _stream(model, prompt, system, 0 if os.getenv("TEAMLEAD_UAT") else max_retries)
    except _Busy as e:
        backup = fallback_model()
        if backup and backup != model:
            print(f"{model} 持續忙碌，改用備用模型 {backup}……")
            try:
                yield from _stream(backup, prompt, system, 1)
                return
            except _Busy as e2:
                raise LLMError(f"主要模型與備用模型都暫時無法使用（代碼 {e2.code}）：{_why(e2)}。請過幾分鐘再試。") from e2
        raise LLMError(f"模型暫時無法使用（代碼 {e.code}）：{_why(e)}。請過幾分鐘再試。") from e


def _stream(model, prompt, system, max_retries):
    global last_model, last_finish
    from google.genai import errors, types
    is_gemma = model.startswith("gemma")
    if is_gemma and system:
        prompt, system = f"{system}\n\n{prompt}", None
    kw = dict(system_instruction=system, max_output_tokens=None if is_gemma else MAX_OUTPUT)
    try:
        config = types.GenerateContentConfig(**kw, http_options=types.HttpOptions(timeout=STREAM_TIMEOUT_MS, retry_options=types.HttpRetryOptions(attempts=1)))
    except (TypeError, ValueError, AttributeError):  # 舊版套件沒有 http_options，改用沒有逾時設定的方式
        config = types.GenerateContentConfig(**kw)
    wait = 10
    for attempt in range(max_retries + 1):
        got = ""
        try:
            with _attempt(model, prompt, system, True) as client:
                for chunk in client.models.generate_content_stream(model=model, contents=prompt, config=config):
                    try:
                        t = chunk.text or ""
                    except (AttributeError, ValueError):
                        t = ""
                    try:
                        last_finish = str(chunk.candidates[0].finish_reason or "") or last_finish
                    except (AttributeError, IndexError, TypeError):
                        pass
                    if t:
                        got += t
                        yield t
            if not got:
                raise LLMError("模型沒有回傳內容。")
            last_model = model
            return
        except errors.APIError as e:
            if got:
                raise StreamInterrupted(f"模型串流中斷（代碼 {e.code}），已保留收到的部分", partial=got) from e
            if e.code in BUSY_CODES:
                if _is_daily(e):
                    raise _Busy(e.code, daily=True) from e
                if attempt < max_retries:
                    print(f"{model} 暫時無法回應（代碼 {e.code}），{wait} 秒後重試……")
                    time.sleep(wait)
                    wait *= 2
                    continue
                raise _Busy(e.code) from e
            raise LLMError(f"呼叫模型失敗（代碼 {e.code}）：{e.message}") from e
        except (LLMError, StreamInterrupted):
            raise
        except Exception as e:  # noqa: BLE001  網路逾時或中斷
            if got:
                raise StreamInterrupted(f"模型串流中斷（{type(e).__name__}），已保留收到的部分", partial=got) from e
            raise LLMError(f"模型沒有回應（{type(e).__name__}），請稍後再試。") from e


def save_raw(text, task):
    """解析失敗時把模型的原始回覆存起來，方便找出原因。"""
    import db

    folder = db.DATA_DIR / "模型原始回覆"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d_%H%M%S}_{task or 'reply'}.txt"
    path.write_text(f"模型：{last_model}\n結束原因：{last_finish}\n\n{text}", encoding="utf-8")
    return path


def parse_json(text, task=""):
    """從模型回覆中取出 JSON。模型有時會包上 ```json 標記、加上多餘文字，或少了逗號、引號沒跳脫，這裡一併處理。"""
    raw = text
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start = min([i for i in (text.find("{"), text.find("[")) if i != -1], default=-1)
    end = max(text.rfind("}"), text.rfind("]"))
    candidates = [text] + ([text[start : end + 1]] if start != -1 and end > start else [])
    for c in candidates:
        try:
            return json.loads(c)
        except json.JSONDecodeError:
            pass
    # 回覆被截斷時不修復，否則會默默少掉後面的目標或任務
    truncated = "MAX_TOKENS" in last_finish
    try:  # 寬鬆修復：補上缺少的逗號、引號
        if truncated:
            raise ImportError
        from json_repair import repair_json

        fixed = repair_json(text[start:] if start != -1 else text, return_objects=True)
        if isinstance(fixed, (dict, list)) and fixed:
            print("模型回傳的 JSON 有小錯誤，已自動修復。")
            return fixed
    except ImportError:
        pass
    path = save_raw(raw, task)
    print(f"無法解析模型回覆，原始內容存在：{path}")
    if truncated:
        raise LLMError("模型的回覆太長被截斷了，請再試一次。如果一直發生，請告訴開發者。")
    raise LLMError(f"模型回傳的格式無法解析，請再試一次。原始回覆已存到 data/模型原始回覆/{path.name}")


def generate_json(prompt, model=None, system=None, task=""):
    return parse_json(generate(prompt, model=model, system=system, want_json=True, task=task), task=task)
