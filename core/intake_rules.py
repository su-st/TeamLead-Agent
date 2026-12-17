"""Conservative evidence extraction. No fabricated people, dates, or submission sites."""
import re
from datetime import date

_NUMBER="零一二三四五六七八九"
def _size(text):
    m=re.search(r"(?:共有|共計|一共|總共|小組有|組內有|我們有|團隊有|共)\s*([1-9]\d?|[一二兩三四五六七八九十]{1,3})\s*個?人",text)
    if not m:
        return None
    n=m[1].replace("兩","二")
    if n.isdigit():
        return int(n)
    a,sep,b=n.partition("十")
    if sep and len(a)<=1 and len(b)<=1 and "十" not in b:
        return (_NUMBER.index(a) if a else 1)*10+(_NUMBER.index(b) if b else 0)
    return _NUMBER.index(n) if len(n)==1 and n in _NUMBER else None


def evidence(text):
    m=re.search(r"(?:老師|教授|教師)(?:要求|規定|希望)[：:]?\s*([^，。,；;\n]{1,120})",text)
    outputs=list(dict.fromkeys(re.findall(r"(?:書面|研究|期末)?報告|(?:口頭)?簡報|投影片|海報|原始碼|程式碼|影片|企劃書|計畫書",text)))
    return dict(team_size=_size(text),requirement=m[1] if m else "",outputs=outputs[:12])


def due(text,pattern):
    matches=list(re.finditer(pattern,text))
    if len(matches)!=1:
        return ""
    m=matches[0]
    if not (re.search(r"截止|繳交|提交|交件|期限|完成|交付",text[max(0,m.start()-20):m.end()+18])):
        return ""
    try:
        return date(*map(int,m.groups())).isoformat()
    except ValueError:
        return ""


def brief(text,raw):
    result=evidence(text)
    if "brief" not in raw:
        return result
    b=raw["brief"]
    from core.tx import RuleViolation
    if not isinstance(b,dict):
        raise RuleViolation("請核對專題摘要。")
    size=b.get("team_size")
    if size is not None and (type(size)!=int or not 1<=size<=99):
        raise RuleViolation("請輸入 1 至 99 人，或留空。")
    req=b.get("requirement","")
    out=b.get("outputs",[])
    if (not isinstance(req,str) or len(req)>500 or not isinstance(out,list) or len(out)>12
            or any(not isinstance(x,str) or not x.strip() or len(x)>80 for x in out)):
        raise RuleViolation("請核對要求及繳交成果，最多十二項。")
    return dict(team_size=size,requirement=req.strip(),outputs=list(dict.fromkeys(x.strip() for x in out)))
