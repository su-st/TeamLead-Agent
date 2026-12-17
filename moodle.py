"""學習平台（Moodle）匯入：只讀不寫。

會讀：課程清單、課程裡的作業說明與附檔、老師上傳的檔案與資料夾、說明頁、連結、
「最新消息／公告」討論區裡老師發的文章。
不會讀：同學在討論區的發文、別人的作業、成績。
不會做：交作業、發文，任何寫回學習平台的動作。登入是唯一送出資料的動作。
舊版密碼從 .env 讀取，新版課程探索由本人單次輸入，不寫進資料庫或紀錄。
"""
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

from dotenv import load_dotenv

import db
from file_reader import read_text

load_dotenv()
# 學習平台網址由使用者在 .env 設定 MOODLE_URL（例如 https://moodle.example.edu/），程式不內建任何學校的網址。
# 下面的 BASE 只是匯入時讀到的值，實際使用一律透過 base_url() 重新讀取，改了 .env 不必重啟
BASE = (os.getenv("MOODLE_URL") or "").strip().rstrip("/")
SETUP_HINT = ("想使用學習平台，請在 .env 加上 MOODLE_URL（你學校學習平台的網址）、MOODLE_USERNAME 和 MOODLE_PASSWORD。"
              "只會讀取，不會交作業或發文。")
SOURCE = "學習平台"
CHECK_EVERY = timedelta(hours=6)  # 打開專題時，距離上次檢查超過這麼久才自動檢查
READABLE = (".docx", ".pptx", ".pdf", ".txt", ".md", ".ipynb")
MAX_NEWS = 20

# 和專題有關的關鍵詞：符合的自動匯入，其他列出來讓組長勾選
KEYWORDS = ["期中", "期末", "專題", "報告", "計畫書", "企劃", "提案", "範本", "模板", "樣板", "格式", "評分", "規準", "修改建議", "回饋", "評語",
            "分組", "小組", "簡報", "成果", "demo", "project", "final", "midterm", "proposal", "template", "rubric", "report"]
TYPE_RULES = [("老師回饋", r"評語|回饋|講評|等第|修改建議|改進建議|建議事項|意見|feedback|comment"), ("評分標準", r"評分標準|評分表|評分方式|規準|rubric|grading"),
              ("範本", r"範本|模板|樣板|格式|template")]


class MoodleError(Exception):
    pass


def base_url():
    """目前設定的學習平台網址（去掉結尾的 /）。沒有設定或格式不對時回傳空字串。"""
    load_dotenv(override=True)
    url = (os.getenv("MOODLE_URL") or "").strip().rstrip("/")
    return url if url_problem(url) is None else ""


def url_problem(url):
    """網址有問題時回傳原因，沒問題回傳 None。只接受 https，避免帳號密碼以明文傳送。"""
    if not url:
        return "還沒有設定 MOODLE_URL"
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname:
        return "MOODLE_URL 必須是 https 開頭的完整網址"
    if u.username or u.password or u.query or u.fragment:
        return "MOODLE_URL 不能包含帳號、密碼、查詢參數或錨點"
    return None


def configured():
    load_dotenv(override=True)
    return bool(os.getenv("MOODLE_USERNAME") and os.getenv("MOODLE_PASSWORD") and base_url())


def _base():
    url = base_url()
    if not url:
        raise MoodleError("學習平台網址" + (url_problem((os.getenv("MOODLE_URL") or "").strip().rstrip("/")) or "有問題") + "。" + SETUP_HINT)
    return url


# ---------- 學期與課名 ----------
def current_term(today=None):
    """用電腦的日期算出學期代碼，例如 2026/12 → 1151。8 月到隔年 1 月是第 1 學期。"""
    today = today or date.today()
    roc = today.year - 1911
    if today.month >= 8:
        return f"{roc}1"
    if today.month == 1:
        return f"{roc - 1}1"
    return f"{roc - 1}2"


def term_of(name):
    m = re.match(r"\s*\((\d{4})\)", name)
    return m.group(1) if m else ""


def pick_courses(courses, today=None, show_all=False):
    """只列這學期的課。這學期一門都沒有時，改列最新有課的學期。"""
    if show_all or not courses:
        return courses
    term = current_term(today)
    mine = [c for c in courses if term_of(c["name"]) == term]
    if not mine:
        terms = [term_of(c["name"]) for c in courses if term_of(c["name"])]
        if terms:
            mine = [c for c in courses if term_of(c["name"]) == max(terms)]
    return mine or courses


def clean_name(name):
    """(1151)示範課程甲(0000)_示範系三A → 示範課程甲"""
    name = re.sub(r"^\s*\(\d{4}\)", "", name)
    name = re.sub(r"\(\d{3,5}\)_.*$", "", name)
    return name.strip(" ._")


def _norm(s):
    return re.sub(r"[\W_]+", "", (s or "").lower())


def match_course(course_name, courses):
    a = _norm(clean_name(course_name))
    return [c for c in courses if a and (a == _norm(clean_name(c["name"])) or a in _norm(c["name"]))]


# ---------- 連線 ----------
class Moodle:
    def __init__(self, *, session=None, credentials=None):
        import requests
        from core import netguard
        if netguard.isolated():  # D6b：模擬、展示、隔離測試環境不登入學習平台
            raise MoodleError(netguard.reason())
        if session is not None:
            if not credentials or not all(credentials):
                raise MoodleError("缺少本次登入資料。")
            self.user,self.pwd=credentials
            self.s=session
            self.sesskey=""
            return
        load_dotenv(override=True)
        self.user, self.pwd = os.getenv("MOODLE_USERNAME", ""), os.getenv("MOODLE_PASSWORD", "")
        if not self.user or not self.pwd:
            raise MoodleError("還沒設定學習平台帳號。請在 .env 加上 MOODLE_USERNAME 和 MOODLE_PASSWORD。")
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 TeamLeadAgent"
        self.sesskey = ""

    def __enter__(self):
        self.login()
        return self

    def __exit__(self, *a):
        try:
            if self.sesskey:
                self.s.get(f"{_base()}/login/logout.php", params={"sesskey": self.sesskey}, timeout=15)
        except Exception:
            pass

    def get(self, url, **kw):
        import requests
        from core import netguard
        if netguard.isolated():
            raise MoodleError(netguard.reason())
        if url.startswith("http") and urlparse(url).hostname != urlparse(_base()).hostname:
            raise MoodleError("只會讀取學習平台網址底下的頁面，其他網站的連結不會開啟。")
        try:
            r = self.s.get(url if url.startswith("http") else _base() + url, timeout=30, **kw)
        except requests.RequestException as e:
            raise MoodleError(f"連不到學習平台：{type(e).__name__}。請確認網路，或學校網站是否正在維護。")
        if "/login/index.php" in r.url:
            raise MoodleError("學習平台的登入狀態失效了，請再試一次。")
        return r

    def soup(self, url, **kw):
        from bs4 import BeautifulSoup
        return BeautifulSoup(self.get(url, **kw).text, "html.parser")

    def login(self):
        import requests
        from bs4 import BeautifulSoup
        try:
            r = self.s.get(f"{_base()}/login/index.php", timeout=30)
            tok = BeautifulSoup(r.text, "html.parser").find("input", {"name": "logintoken"})
            r = self.s.post(f"{_base()}/login/index.php", timeout=30,
                            data={"username": self.user, "password": self.pwd, "logintoken": tok["value"] if tok else ""})
        except requests.RequestException as e:
            raise MoodleError(f"連不到學習平台：{type(e).__name__}。請確認網路，或學校網站是否正在維護。")
        m = re.search(r'"sesskey":"([^"]+)"', r.text)
        if "login/index.php" in r.url or not m:
            raise MoodleError("學習平台登入失敗，請確認 .env 裡的帳號密碼是否正確。")
        self.sesskey = m.group(1)

    # ---------- 課程 ----------
    def courses(self, dashboard_only=False):
        found = {}
        for page in (("/my/",) if dashboard_only else ("/my/", "/my/courses.php", "/user/profile.php")):
            try:
                soup = self.soup(page)
            except MoodleError:
                continue
            for a in soup.select('a[href*="course/view.php?id="]'):
                m = re.search(r"id=(\d+)", a["href"])
                name = a.get_text(" ", strip=True)
                if m and name and (int(m.group(1)) not in found or found[int(m.group(1))].endswith("...")):
                    found[int(m.group(1))] = name
        out = []
        for cid, name in found.items():
            out.append({"id": cid, "name": name})
        return sorted(out, key=lambda c: c["name"])

    def course_title(self, cid):
        soup = self.soup("/course/view.php", params={"id": cid})
        h = soup.select_one(".page-header-headings h1, #page-header h1, h1")
        return h.get_text(" ", strip=True) if h else ""

    def teacher(self, cid):
        """課程簡介頁列出的授課老師，讀不到就回傳空字串。"""
        try:
            soup = self.soup("/course/info.php", params={"id": cid})
        except MoodleError:
            return ""
        names = [a.get_text(strip=True) for a in soup.select(".teachers a, ul.teachers li a")]
        return "、".join(dict.fromkeys(n for n in names if n))

    def items(self, cid):
        """課程首頁上的項目：(類型, cmid, 名稱, 章節)。一頁只顯示一個章節的課程，會逐章讀取。"""
        soup = self.soup("/course/view.php", params={"id": cid})
        out = self._items_in(soup)
        if not out:
            secs = sorted({int(m.group(1)) for a in soup.select('a[href*="course/view.php"]')
                           if (m := re.search(r"[?&]section=(\d+)", a["href"]))})
            for n in secs[:30]:
                out += self._items_in(self.soup("/course/view.php", params={"id": cid, "section": n}))
        out += self._embedded_in(soup)
        self.page_texts = self._texts_in(soup)
        seen, uniq = set(), []
        for x in out:
            if x["cmid"] not in seen:
                seen.add(x["cmid"])
                uniq.append(x)
        return uniq

    def _texts_in(self, soup):
        """課程頁上老師直接寫的文字：章節說明和「文字與媒體」區塊，例如報告順序、停課公告。"""
        out, seen = [], set()
        for el in soup.select('li.modtype_label, .activity.label, [data-for="sectioninfo"], .section .summary, .section_summary'):
            text = el.get_text("\n", strip=True)
            if len(text) < 6 or text in seen:
                continue
            seen.add(text)
            sec = el.find_parent(attrs={"data-sectionname": True})
            name = sec["data-sectionname"] if sec else ""
            if not name:
                li = el.find_parent("li", class_=re.compile(r"\bsection\b"))
                h = li.select_one(".sectionname") if li else None
                name = h.get_text(" ", strip=True) if h else ""
            out.append({"section": name, "text": text})
        return out

    def _embedded_in(self, soup):
        """老師直接貼在章節文字裡的檔案連結（不是一般的「檔案」項目）。"""
        out = []
        for a in soup.select('a[href*="pluginfile.php"]'):
            href = urljoin(_base() + "/", a["href"])
            path = urlparse(href).path
            if "/user/icon" in path or "/theme/" in path or "/course/overviewfiles" in path:
                continue
            fname = unquote(path.rsplit("/", 1)[-1])
            if not fname.lower().endswith(READABLE):
                continue  # 圖片之類讀不到文字的檔案不列
            sec = a.find_parent(attrs={"data-sectionname": True})
            sec_name = sec["data-sectionname"] if sec else ""
            if not sec_name:
                li = a.find_parent("li", class_=re.compile(r"\bsection\b"))
                h = li.select_one(".sectionname") if li else None
                sec_name = h.get_text(" ", strip=True) if h else ""
            label = a.get_text(" ", strip=True) or fname
            out.append({"type": "embedded", "cmid": f"file:{path}", "name": label, "section": sec_name,
                        "url": href, "file": {"name": fname, "url": href}})
        return out

    def _items_in(self, soup):
        out = []
        for a in soup.select('a[href*="/mod/"][href*="view.php?id="]'):
            m = re.search(r"/mod/(\w+)/view\.php\?id=(\d+)", a["href"])
            if not m:
                continue
            name_el = a.select_one(".instancename") or a
            for hidden in name_el.select(".accesshide"):
                hidden.extract()
            name = name_el.get_text(" ", strip=True)
            sec = a.find_parent(attrs={"data-sectionname": True})
            sec_name = sec["data-sectionname"] if sec else ""
            if not sec_name:
                li = a.find_parent("li", class_=re.compile(r"\bsection\b"))
                h = li.select_one(".sectionname") if li else None
                sec_name = h.get_text(" ", strip=True) if h else ""
            if name:
                out.append({"type": m.group(1), "cmid": int(m.group(2)), "name": name, "section": sec_name,
                            "url": urljoin(_base() + "/", a["href"])})
        return out

    # ---------- 讀取各類項目 ----------
    def _main_text(self, soup, selectors):
        for sel in selectors:
            el = soup.select_one(sel)
            if el and el.get_text(strip=True):
                return el.get_text("\n", strip=True)
        return ""

    def _files_in(self, el):
        files = []
        for a in (el.select('a[href*="pluginfile.php"]') if el else []):
            url = a["href"].split("?")[0]
            if "/user/icon" in url or "/theme/" in url:
                continue
            files.append({"name": unquote(urlparse(url).path.rsplit("/", 1)[-1]), "url": urljoin(_base() + "/", a["href"])})
        return list({f["url"]: f for f in files}.values())

    def assignment(self, cmid):
        """作業說明、截止日、老師附的檔案。不讀繳交狀態裡任何人的檔案。"""
        soup = self.soup("/mod/assign/view.php", params={"id": cmid})
        intro = soup.select_one("#intro, .activity-description")
        text = intro.get_text("\n", strip=True) if intro else ""
        due = ""
        dates = soup.select_one('[data-region="activity-dates"], .activity-dates, [data-region="activity-information"]')
        if dates and re.search(r"截止|到期|due", dates.get_text(), re.I):
            due = dates.get_text(" ", strip=True)
        if not due:
            for tr in soup.select("table tr"):
                th = tr.find(["th", "td"])
                if th and re.search(r"截止|到期|規定繳交時間|繳交期限|繳交時間|Due date|Due", th.get_text(), re.I):
                    due = tr.get_text(" ", strip=True)
                    break
        if not due:  # 學校的版面不一樣時，從整頁文字找「截止」或「到期」後面的日期
            main = soup.select_one('[role="main"]') or soup
            m = re.search(r"(截止|到期|規定繳交時間|繳交期限|Due)[^\n]{0,15}?(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日[^\n]{0,20}|\d{4}[/-]\d{1,2}[/-]\d{1,2}[^\n]{0,10})",
                          main.get_text("\n", strip=True), re.I)
            due = m.group(0) if m else ""
        return {"text": text, "due": due, "due_date": parse_date(due), "files": self._files_in(intro)}

    def page(self, cmid):
        soup = self.soup("/mod/page/view.php", params={"id": cmid})
        main = soup.select_one('[role="main"]')
        text = self._main_text(soup, ['[role="main"] .box.generalbox', '[role="main"]'])
        return {"text": text, "files": self._files_in(main)}

    def folder(self, cmid):
        soup = self.soup("/mod/folder/view.php", params={"id": cmid})
        return {"files": self._files_in(soup.select_one('[role="main"]') or soup)}

    def resource_file(self, cmid):
        """老師上傳的單一檔案。學習平台會直接轉到檔案，或先顯示一個內含連結的頁面。"""
        r = self.get("/mod/resource/view.php", params={"id": cmid, "redirect": 1})
        if "text/html" not in r.headers.get("Content-Type", ""):
            return {"name": unquote(urlparse(r.url).path.rsplit("/", 1)[-1]), "url": r.url, "data": r.content}
        from bs4 import BeautifulSoup
        files = self._files_in(BeautifulSoup(r.text, "html.parser"))
        if not files:
            return None
        f = files[0]
        return {**f, "data": self.get(f["url"]).content}

    def download(self, url):
        return self.get(url).content

    def url_target(self, cmid):
        soup = self.soup("/mod/url/view.php", params={"id": cmid, "redirect": 0})
        a = soup.select_one(".urlworkaround a, [role='main'] a[href^='http']")
        return a["href"] if a else ""

    def news(self, cmid):
        """公告討論區裡每篇文章的第一則（老師發的那則），不讀回覆。"""
        soup = self.soup("/mod/forum/view.php", params={"id": cmid})
        posts, seen = [], set()
        self.news_coverage="僅檢查公告區首頁"
        if soup.select_one(".pagination, .paging, a[rel=next]"):
            self.news_coverage="公告有分頁，僅讀取首頁"
        for a in soup.select('a[href*="discuss.php?d="]'):
            match=re.search(r"[?&]d=(\d+)",a["href"])
            if not match:
                continue
            d=match.group(1)
            title = a.get_text(" ", strip=True)
            if d in seen or not title:
                continue
            seen.add(d)
            if len(posts) >= MAX_NEWS:
                self.news_coverage="已達單區首文讀取上限，尚有未讀公告"
                break
            ds = self.soup("/mod/forum/discuss.php", params={"d": d})
            first = ds.select_one("article.forum-post-container, div.forumpost")
            body = first.select_one(".post-content-container, .posting, .content") if first else None
            when = first.select_one("time") if first else None
            posts.append({"d": d, "title": title, "text": body.get_text("\n", strip=True) if body else "",
                          "date": (when.get("datetime") or when.get_text(strip=True)) if when else "",
                          "files": self._files_in(first)})
        if not posts:
            empty=re.search(r"尚無討論|沒有討論|目前沒有任何討論|no discussions|no topics",soup.get_text(" ",strip=True),re.I)
            self.news_coverage="平台顯示無討論" if empty else "未辨識公告首文，無法判定是否為空"
        elif any(not p["text"] for p in posts):
            self.news_coverage+="，部分首文無可讀文字"
        return posts


def parse_date(text):
    """從「規定繳交時間 2026年 12月 18日(五) 00:00」或「2026/12/18」取出最後可以交的那一天。
    時間是 00:00 代表那天一開始就截止，實際上前一天晚上就要交完，所以往前算一天。取不到回傳空字串。"""
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text or "") or \
        re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", text or "")
    if not m:
        return ""
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return ""
    if is_midnight(text):
        d -= timedelta(days=1)
    return d.isoformat()


def is_midnight(text):
    """截止時間是不是 00:00（那天一開始就截止）。"""
    m = re.search(r"日[^\d\n]{0,8}(\d{1,2}):(\d{2})|\d{4}[/-]\d{1,2}[/-]\d{1,2}\s+(\d{1,2}):(\d{2})", text or "")
    if not m:
        return False
    h, mi = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return int(h) == 0 and int(mi) == 0


def has_content(text, name, files):
    """作業說明有沒有實際內容。只有作業名稱和附檔檔名的，不算有內容。"""
    rest = text or ""
    for x in [name] + [f["name"] for f in files] + [Path(f["name"]).stem for f in files]:
        rest = rest.replace(x, "")
    return len(re.sub(r"\s+", "", rest)) >= 15


# ---------- 判斷要不要自動匯入 ----------
def relevant(*texts, extra=()):
    t = " ".join(texts).lower()
    return any(k.lower() in t for k in list(KEYWORDS) + [x for x in extra if len(x) >= 2])


def guess_types(name, base="作業要求"):
    """檔案：依檔名判斷，判斷不出來就用 base。作業說明、說明頁、公告本身一定算作業要求。"""
    types = [t for t, pat in TYPE_RULES if re.search(pat, name, re.I)]
    if base == "作業要求":
        return ["作業要求"] + [t for t in types if t != "範本"]  # 「作業_期末報告範本繳交」是作業說明，不是範本
    return types or [base]


def guess_stage(name, default):
    if re.search(r"期中|midterm", name, re.I):
        return "期中"
    if re.search(r"期末|final", name, re.I):
        return "期末"
    return default


def is_news(name):
    return bool(re.search(r"公告|最新消息|news|announcement", name, re.I))


# ---------- 同步 ----------
def _sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def _existing(pid):
    return {d["source_key"]: d for d in db.list_documents(pid) if d["source"] == SOURCE and d["source_key"]}


GROUP_NO = re.compile(r"第\s*([一二三四五六七八九十\d]{1,3})\s*組")


CN = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def group_int(s):
    """「第九組」「9」「第十二組」「G9」都轉成 9、12。轉不出來回傳 None。"""
    s = str(s or "").strip()
    m = re.search(r"\d{1,3}", s)
    if m:
        return int(m.group(0))
    m = re.search(r"[一二三四五六七八九十]{1,3}", s)
    if not m:
        return None
    t = m.group(0)
    if "十" in t:
        a, _, b = t.partition("十")
        return (CN.get(a, 1) if a else 1) * 10 + (CN.get(b, 0) if b else 0)
    return CN.get(t)


def _line_group(line):
    """這一行開頭標的是第幾組（例如「第9組：」「【第九組】」「G9」），沒有就回傳 None。"""
    m = re.match(r"\s*[\(（【\[]?\s*(第\s*[一二三四五六七八九十\d]{1,3}\s*組|G\s*\d{1,2}\b|Group\s*\d{1,2}\b)", line, re.I)
    return group_int(m.group(1)) if m else None


def extract_group(text, no):
    """從全班的評語擷取自己組的部分。表格取標題列和自己組那一列，文字取自己組到下一組之前的段落。
    只用程式比對組別，不改寫老師的原話。找不到回傳空字串。"""
    lines, keep, current, header = (text or "").split("\n"), [], None, None
    for i, ln in enumerate(lines):
        if ln.startswith("[表格"):
            header, current = (lines[i + 1] if i + 1 < len(lines) else None), None
            continue
        if " | " in ln:
            cells = [c.strip() for c in ln.split(" | ")]
            hit = any(_line_group(c) == no for c in cells) or (
                header and "組" in header.split(" | ")[0] and group_int(cells[0]) == no and cells[0].strip().isdigit())
            if hit:
                if header and header != ln and header not in keep:
                    keep.append(header)
                keep.append(ln)
            continue
        g = _line_group(ln)
        if g is not None:
            current = g
        if current == no:
            keep.append(ln)
    return "\n".join(keep).strip()


def _sections(text):
    """把文字切成各組的段落：{組別: 那一組的文字}。表格每一列看裡面標的組別，段落看開頭的「第N組」。"""
    out, current, header = {}, None, None
    lines = (text or "").split("\n")
    for i, ln in enumerate(lines):
        if ln.startswith("[表格"):
            header, current = (lines[i + 1] if i + 1 < len(lines) else ""), None
            continue
        if " | " in ln:
            cells = [c.strip() for c in ln.split(" | ")]
            g = next((x for x in (_line_group(c) for c in cells) if x is not None), None)
            if g is None and header and "組" in header.split(" | ")[0] and cells[0].isdigit():
                g = int(cells[0])
            if g is not None:
                out[g] = out.get(g, "") + "\n" + ln
            continue
        g = _line_group(ln)
        if g is not None:
            current = g
        if current is not None:
            out[current] = out.get(current, "") + "\n" + ln
    return out


def guess_group(pid, stage, extra_text="", extra_name="學習平台的文件"):
    """從這個階段的文件找出自己是第幾組：全班名單或評語裡列了兩位以上組員姓名的那一組，
    或組長上傳的檔名裡的「第N組」。期中、期末的組號可能不同，所以只看同一階段的文件。
    回傳 (組別, 依據)，找不到或有兩種以上可能時回傳 (None, "")。"""
    from collections import defaultdict
    names = [m["name"] for m in db.list_members(pid) if m["name"]]
    docs = db.list_documents(pid, stage)
    score, basis = defaultdict(int), {}
    if len(names) >= 2:
        for fname, text in [(d["filename"], d["text"] or "") for d in docs] + [(extra_name, extra_text)]:
            for g, sec in _sections(text).items():
                hit = [n for n in names if n in sec]
                if len(hit) >= 2:
                    score[g] += len(hit) * 2
                    basis.setdefault(g, f"「{fname}」的第 {g} 組列了 {'、'.join(hit[:3])}")
    for d in docs:
        if d["source"] != SOURCE:
            for m in GROUP_NO.finditer(d["filename"]):
                g = group_int(m.group(0))
                if g:
                    score[g] += 3
                    basis.setdefault(g, f"你上傳的「{d['filename']}」檔名寫了第 {g} 組")
    if not score:
        return None, ""
    ranked = sorted(score.items(), key=lambda x: -x[1])
    if len(ranked) > 1 and ranked[1][1] == ranked[0][1]:
        return None, ""  # 有兩種可能，不替組長猜
    return ranked[0][0], basis[ranked[0][0]]


def stage_group(pid, stage):
    st_row = db.get_stage(pid, stage)
    return group_int(st_row["group_no"]) if st_row else None


def fill_group(pid, stage, report=None, extra_text="", extra_name="學習平台的文件"):
    """這個階段的組別還沒填，或是之前 Agent 自動填的，就從文件找出來填上。組長自己改過的不覆蓋。"""
    p, st_row = db.get_project(pid), db.get_stage(pid, stage)
    if p["kind"] != "小組" or not st_row:
        return
    now = (st_row["group_no"] or "").strip()
    auto = db.get_meta(f"group_auto:{pid}:{stage}")
    if now and now != auto:
        return  # 組長自己填的
    g, why = guess_group(pid, stage, extra_text, extra_name)
    if g and f"第{g}組" != now:
        db.update_stage(pid, stage, group_no=f"第{g}組")
        db.set_meta(f"group_auto:{pid}:{stage}", f"第{g}組")
        db.log(pid, "學習平台", "自動填寫組別", basis=why, result=f"{stage}：第{g}組", stage=stage)
        msg = (f"Agent 找到你們{stage}是第 {g} 組（{why}），已經填進基本資料的「{stage}組別」。不對的話可以在基本資料修改")
        if report is not None:
            report["notes"].append(msg)
        return msg


NAME_TOKEN = re.compile(r"^[\u4e00-\u9fff]{2,4}$")
NOT_NAMES = {"組長", "組員", "姓名", "學號", "組別", "系級", "班級", "備註", "題目", "報告", "成員", "名單", "分組", "順序",
             "主題", "日期", "時間", "簽名", "學生", "同學"}


def _name_tokens(text):
    """取出可能是姓名的詞：連續 2 到 4 個中文字。名單常把學號和姓名連在一起（BXXXXXXXX範例甲），所以只看中文的部分。"""
    out = []
    for t in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        if NAME_TOKEN.match(t) and t not in NOT_NAMES and not t.endswith("組") and not t.startswith("第"):
            out.append(t)
    return out


def roster_suggest(pid, stage=None):
    """從名單找出組長那一組的其他人，建議加為組員。用組長的姓名找組別，只取姓名，不取學號。
    在很多組都出現的詞（例如系級）不是姓名，會排除。找不到或組長出現在兩組以上時回傳 None。"""
    from collections import Counter
    members = db.list_members(pid)
    leader = next((m["name"] for m in members if m["role"] == "組長" and m["name"]), None)
    if not leader:
        return None
    have = {m["name"] for m in members}
    docs = [d for d in db.list_documents(pid) if db.has_type(d, "名單")]
    docs.sort(key=lambda d: d["stage"] != stage)  # 目前階段的名單優先
    for d in docs:
        secs = _sections(d["text"])
        mine = [g for g, sec in secs.items() if leader in sec]
        if len(mine) != 1:
            continue
        count = Counter(t for sec in secs.values() for t in set(_name_tokens(sec)))
        names = [t for t in dict.fromkeys(_name_tokens(secs[mine[0]]))
                 if t != leader and t not in have and count[t] < 3 and t not in leader]
        if names:
            return {"group": mine[0], "names": names, "doc": d["filename"], "stage": d["stage"]}
    return None


def class_wide(text):
    """內容提到三個以上不同的組別，多半是全班共用的評語或成績，不是只給自己組的。"""
    return len(set(GROUP_NO.findall(text or ""))) >= 3


ROSTER_ID = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]\d{7,9}(?!\d)")


def is_roster(text):
    """有很多學號的文件多半是全班名單，標成「名單」，只用來找組別，不送給模型。"""
    return len(set(ROSTER_ID.findall(text or ""))) >= 5


def _save(pid, stage, key, filename, data, text, types, report):
    """新的就新增，內容變了就更新，沒變就略過。和已有文件內容相同的不重複匯入。"""
    from file_reader import select_pages
    prev = _existing(pid).get(key)
    if prev is not None and prev["page_range"]:
        text = select_pages(text, prev["page_range"])  # 組長只要其中幾頁，老師更新檔案時也只比對這幾頁
    if is_roster(text):
        types = ["名單"]
    if "老師回饋" in types and class_wide(text):
        # 全班的評語不當成自己組的老師回饋，避免把別組要改的地方當成自己的目標
        types = [t for t in types if t != "老師回饋"] or ["其他"]
        fill_group(pid, stage, report, extra_text=text, extra_name=filename)
        no = stage_group(pid, stage)
        mine = extract_group(text, no) if no else ""
        if mine:  # 擷取自己組的部分，另存一份老師回饋
            sub = (f"（由 Agent 從學習平台的「{filename}」擷取第 {no} 組的部分，只比對組別，沒有改寫老師的原話。請核對是否完整）\n\n"
                   + mine)
            name = f"{Path(filename).stem}_第{no}組.txt"
            before = len(report["added"])
            _save(pid, stage, f"{key}#group{no}", name, sub.encode("utf-8"), sub, ["老師回饋"], report)
            if len(report["added"]) > before:
                report["notes"].append(f"已從全班的「{filename}」擷取第 {no} 組的部分，存成「{name}」（老師回饋），請打開核對一下")
        elif not db.get_meta(f"moodle_classwide:{pid}:{key}:{stage}:{no}"):
            db.set_meta(f"moodle_classwide:{pid}:{key}:{stage}:{no}", "1")
            report["notes"].append(
                f"「{filename}」看起來是全班的評語（提到好幾組），沒有標成老師回饋。"
                + (f"Agent 從文件找不到你們{stage}是第幾組，請到「基本資料」填上{stage}組別，再按「檢查學習平台」，Agent 就會擷取你們組的部分。" if not no else
                   f"在裡面找不到第 {no} 組的段落，請手動整理自己組的部分，上傳到期中階段並選「老師回饋」。"))
    have = _existing(pid)
    sha = _sha(text) if (text or "").strip() else _sha(data)  # 比對文字內容，檔案重新存檔但內容沒變時不算更新
    doc_type = db.TYPE_SEP.join(types)
    ignored = db.get_meta(f"moodle_ignore:{pid}:{key}")
    if ignored is not None:
        if ignored == sha:
            return  # 組長刪掉的，內容沒變就不再匯入
        db.execute("DELETE FROM meta WHERE key=?", (f"moodle_ignore:{pid}:{key}",))
        report["notes"].append(f"你之前刪掉的「{filename}」，老師改了內容，所以重新匯入")
    if key not in have:
        for d in db.list_documents(pid):
            if d["source_key"] == key:
                continue
            same = (d["sha"] == sha) if d["sha"] else ((d["text"] or "").strip() and _sha(d["text"]) == sha)
            if same:
                mark = f"moodle_dup:{pid}:{key}"
                if d["source"] != SOURCE and db.get_meta(mark) != sha:
                    report["notes"].append(f"「{filename}」和你上傳的「{d['filename']}」內容相同，沒有重複匯入")
                db.set_meta(mark, sha)
                return
        for d in db.list_documents(pid):
            if d["source"] != SOURCE and d["filename"] == filename and d["stage"] == stage:
                report["notes"].append(
                    f"學習平台上的「{filename}」和你上傳的同名檔案內容不同（學習平台 {len(text or '')} 字，"
                    f"你上傳的 {len(d['text'] or '')} 字），可能是老師更新了。兩份都保留，目標檢查會一起比對，不需要的可以刪掉")
    if key in have:
        old_types = db.doc_types(have[key])
        if key.startswith("pagetext:") and old_types == ["作業要求"]:
            old_types = ["其他"]  # 課程頁文字之前標成作業要求，改成補充資料
            db.update_document_type(have[key]["id"], "其他")
        if old_types == ["其他"] and types != ["其他"]:  # 之前判斷不出類型，現在判斷得出來就補上，組長改過的不動
            db.update_document_type(have[key]["id"], doc_type)
            report["notes"].append(f"「{filename}」的類型改成「{doc_type}」")
        if have[key]["sha"] == sha:
            return
        db.update_document(have[key]["id"], data=data, text=text, sha=sha)
        db.log(pid, "學習平台", "老師更新了學習平台上的內容", result=filename, stage=have[key]["stage"])
        report["updated"].append(filename)
        return
    db.add_document(pid, stage, doc_type, filename, data, text, source=SOURCE, source_key=key, sha=sha)
    report["added"].append(f"{filename}（{doc_type}）")
    from file_reader import suggest_pages
    sug = suggest_pages(text).get(stage)
    if sug:
        report["notes"].append(f"「{filename}」很長，第 {sug} 頁看起來是{stage}報告的要求。可以在文件清單展開它，按「只用第 {sug} 頁」")


def _save_file(m, pid, stage, key, f, types, report, data=None):
    name = f["name"]
    if not name.lower().endswith(READABLE):
        report["skipped"].append(f"{name}（這種檔案讀不到文字）")
        return
    data = data if data is not None else m.download(f["url"])
    try:
        text = read_text(name, data)
    except Exception as e:
        report["skipped"].append(f"{name}（無法讀取：{e}）")
        return
    _save(pid, stage, key, name, data, text, types, report)


def assignment_list_text(items):
    out = ["學習平台上和專題有關的作業（由 Agent 從學習平台整理，作業名稱通常寫了要交什麼）", ""]
    for it in items:
        out.append(f"■ {it['name']}")
        last = parse_date(it["due"])
        if last and is_midnight(it["due"]):
            out.append(f"截止：學習平台寫「{it['due'].strip()}」，00:00 就截止，所以最後一天是 {last}（前一天晚上要交完）")
        else:
            out.append(f"截止：{last or it['due'] or '學習平台上沒有寫'}")
        if it["files"]:
            out.append("老師附的檔案：" + "、".join(it["files"]))
        if it["text"]:
            out.append("作業說明：\n" + it["text"])
        out.append("")
    return "\n".join(out).strip()


MAIN_DUE = re.compile(r"期中|期末|midterm|final", re.I)
MAIN_WORK = re.compile(r"報告|繳交|成果|專題|簡報|上傳|report|project", re.I)


def reconcile_deadlines(pid, report):
    """截止日以學習平台為主，但組長自己設定、而且比學習平台早的日期會保留：
    1. 還沒設定截止日，或學習平台的日期比專題設定早，改成學習平台的日期，並告訴組長原本是哪天。
    2. 組長自己設定的日期比學習平台早（例如老師口頭說要提早交），保留組長的設定，只提醒。
    3. 目前的日期本來就是從學習平台來的，老師延後或提前，都跟著學習平台更新並通知組長。
    任務截止日不會自動跟著動，由組長決定要不要一起調整。"""
    best = {}
    for d in report.get("dues", []):
        if d["date"] and MAIN_DUE.search(d["name"]) and MAIN_WORK.search(d["name"]):
            if d["stage"] not in best or d["date"] > best[d["stage"]]["date"]:
                best[d["stage"]] = d  # 同一階段有好幾個（報告、簡報），取最晚的那個當階段截止日
    for stage, d in best.items():
        st_row = db.get_stage(pid, stage)
        if not st_row:
            continue
        key = f"moodle_deadline:{pid}:{stage}"
        state = json.loads(db.get_meta(key) or "{}")
        mine, plat = st_row["deadline"], d["date"]
        teacher_changed = bool(state.get("platform")) and state["platform"] != plat
        from_platform = bool(state.get("applied")) and mine == state["applied"]  # 目前的日期是 Agent 從學習平台套用的
        if mine == plat:
            db.set_meta(key, json.dumps({"platform": plat, "applied": plat}))
            continue
        if mine and not from_platform and mine < plat:
            # 組長自己設定的日期比學習平台早，保留組長的設定
            db.set_meta(key, json.dumps({"platform": plat, "applied": state.get("applied")}))
            report["deadline_notes"].append({"stage": stage, "kind": "override", "mine": mine, "platform": plat, "name": d["name"]})
            continue
        db.update_stage(pid, stage, deadline=plat)
        db.set_meta(key, json.dumps({"platform": plat, "applied": plat}))
        why = ("老師在學習平台改了截止日" if teacher_changed and from_platform else
               "學習平台的截止日比專題設定早" if mine and mine > plat else "依學習平台的作業截止日更新")
        if is_midnight(d["due"]):
            why += "（學習平台寫的是隔天 00:00，所以最後一天是前一天）"
        db.log(pid, "學習平台", "更新截止日", basis=f"{why}：{d['name']}", result=f"{stage}：{mine or '未設定'} → {plat}", stage=stage)
        report["deadline_notes"].append({"stage": stage, "kind": "applied", "old": mine, "platform": plat, "name": d["name"], "why": why})


def cleanup(pid, report):
    """整理之前匯入的學習平台文件：內容相同的只留一份，沒有實際內容的作業說明移除。
    這些都是 Agent 自己匯入的副本，組長上傳的文件不會動。"""
    seen = {}
    mine = {}  # 組長自己上傳的文件，內容指紋 → 文件
    for d in db.list_documents(pid):
        if d["source"] != SOURCE and (d["text"] or "").strip():
            mine.setdefault(d["sha"] or _sha(d["text"]), d)
    for d in sorted(db.list_documents(pid), key=lambda d: d["id"]):
        if d["source"] != SOURCE:
            continue
        # 修正之前匯入時標錯的類型：全班名單改成「名單」，課程頁文字改成「其他」
        if is_roster(d["text"]) and not db.has_type(d, "名單"):
            db.update_document_type(d["id"], "名單")
            report["notes"].append(f"「{d['filename']}」是全班名單，改標成「名單」，只用來找組別，不會送給模型")
        elif (d["source_key"] or "").startswith("pagetext:") and db.doc_types(d) == ["作業要求"]:
            db.update_document_type(d["id"], "其他")
        sha = d["sha"] or _sha(d["text"] or "")
        if sha in mine:  # 和組長上傳的內容相同，留組長那份
            db.set_meta(f"moodle_dup:{pid}:{d['source_key']}", sha)
            db.execute("DELETE FROM documents WHERE id=?", (d["id"],))
            report["notes"].append(f"移除學習平台匯入的「{d['filename']}」，和你上傳的「{mine[sha]['filename']}」內容相同")
            continue
        if (d["stage"], sha) in seen:
            db.delete_document(d["id"])
            report["notes"].append(f"移除重複匯入的「{d['filename']}」（和另一份內容相同）")
            continue
        seen[(d["stage"], sha)] = d["id"]
        if (d["source_key"] or "").startswith("assign:"):
            listed = any(x["source_key"] == f"assign-list:{d['stage']}" for x in db.list_documents(pid))
            if listed:  # 已經整理進作業清單，單一作業的舊文件不再需要
                db.delete_document(d["id"])
                report["notes"].append(f"「{d['filename']}」已經整理進「學習平台作業清單_{d['stage']}.txt」，移除舊的單一作業文件")


def _name_words(name):
    """項目名稱裡可以拿來比對的詞：三個字以上的中文，或四個字元以上的英數（例如課程代碼）。"""
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name or "")
    return re.findall(r"[\u4e00-\u9fff]{3,}|[A-Za-z][A-Za-z0-9]{3,}", stem)


def oral_mention(name, notes):
    """組長記下的老師口頭說明有提到這個學習平台項目，回傳那份筆記。例如老師說「參考課程介紹第 22 到 36 頁」。"""
    words = _name_words(name)
    return next((n for n in notes if any(w in (n["text"] or "") for w in words)), None) if words else None


def apply_oral_notes(pid, report):
    """老師口頭說明提到的學習平台檔案（例如「參考課程介紹 SCM115-1 的第 22 到 36 頁」）：
    類型只有「其他」的改成作業要求，口頭說明有講頁數的話只用那幾頁。每份文件只自動處理一次，組長之後改回來不會再被蓋掉。"""
    from file_reader import pages_from_notes
    notes = [d for d in db.list_documents(pid) if d["source"] == "老師口頭說明"]
    if not notes:
        return
    for d in db.list_documents(pid):
        key = d["source_key"] or ""
        if d["source"] != SOURCE or db.has_type(d, "名單") or key.startswith(("pagetext:", "assign-list:")):
            continue
        done = f"oral_applied:{d['id']}"
        if db.get_meta(done):
            continue
        note = oral_mention(d["filename"], notes)
        if not note:
            continue
        changes = []
        if db.doc_types(d) == ["其他"]:
            db.execute("UPDATE documents SET doc_type=? WHERE id=?", ("作業要求", d["id"]))
            db.log(pid, "學習平台", "依老師口頭說明設定文件類型", basis=note["filename"],
                   result=f"{d['filename']}：其他 → 作業要求", stage=d["stage"])
            changes.append("類型改成作業要求")
        if d["filename"].lower().endswith((".pdf", ".pptx")) and not d["page_range"]:
            spec, _ = pages_from_notes(d, [{"text": note["text"], "only_long": False}])
            if spec:
                db.set_document_pages(d["id"], spec, actor="學習平台", basis=f"老師口頭說明：{note['filename']}")
                changes.append(f"只使用第 {spec} 頁")
        db.set_meta(done, db.now())
        if changes:
            report["notes"].append(f"你記下的老師口頭說明提到「{d['filename']}」，已經" + "，".join(changes)
                                   + "。不對的話可以在文件清單修改")


def sync(pid, picked=()):
    """檢查綁定的課程。和專題相關的自動匯入，其他列成候選。picked 是組長勾選要匯入的候選項目。
    回傳 {"added", "updated", "skipped", "candidates", "checked_at"}。"""
    p = db.get_project(pid)
    if not p["moodle_course_id"]:
        raise MoodleError("這個專題還沒有連結學習平台的課程。")
    stage_default = p["current_stage"]
    extra = [w for w in re.split(r"[\s、，,／/]+", p["topic"] or "") if w]
    report = {"added": [], "updated": [], "skipped": [], "candidates": [], "notes": [], "dues": [], "deadline_notes": []}
    cleanup(pid, report)
    have = _existing(pid)
    assignments = {}
    # 老師口頭說明提到的學習平台檔案（例如「看課程介紹第 22 到 36 頁」），名稱沒有期末、報告等關鍵詞也自動匯入
    notes = [d for d in db.list_documents(pid) if d["source"] == "老師口頭說明"]
    with Moodle() as m:
        for it in m.items(p["moodle_course_id"]):
            kind, cmid, name = it["type"], it["cmid"], it["name"]
            auto = relevant(name, it["section"], extra=extra)
            hit = None if auto or kind == "forum" else oral_mention(name, notes)
            want = auto or bool(hit) or (cmid if kind == "embedded" else f"{kind}:{cmid}") in picked
            stage = hit["stage"] if hit else guess_stage(f"{name} {it['section']}", stage_default)
            if kind == "forum":
                if not is_news(name):
                    continue  # 一般討論區有同學的發文，不讀
                for post in m.news(cmid):
                    key = f"news:{post['d']}"
                    if relevant(post["title"], post["text"][:300], extra=extra) or key in picked or key in have:
                        stg = guess_stage(post["title"], stage_default)
                        text = f"學習平台公告：{post['title']}\n日期：{post['date']}\n\n{post['text']}"
                        _save(pid, stg, key, f"公告_{_safe(post['title'])}.txt", text.encode("utf-8"), text,
                              guess_types(post["title"]), report)
                        for f in post["files"]:
                            _save_file(m, pid, stg, f"file:{urlparse(f['url']).path}", f, guess_types(f["name"], "其他"), report)
                    else:
                        report["candidates"].append({"key": key, "type": "公告", "name": post["title"]})
                continue
            key = f"{kind}:{cmid}" if kind != "embedded" else cmid
            if kind not in ("assign", "page", "resource", "folder", "url", "embedded"):
                continue
            if not (want or key in have):
                report["candidates"].append({"key": key, "type": TYPE_NAME.get(kind, kind), "name": name})
                continue
            if kind == "assign":
                a = m.assignment(cmid)
                if a["due"]:
                    report["dues"].append({"name": name, "stage": stage, "due": a["due"], "date": a["due_date"]})
                # 作業不再各建一份文件，整理進「學習平台作業清單」，名稱裡的「要交 WORD+PPT」和截止日才不會漏掉
                assignments.setdefault(stage, []).append({"name": name, "due": a["due"], "files": [f["name"] for f in a["files"]],
                                                          "text": a["text"] if has_content(a["text"], name, a["files"]) else ""})
                for f in a["files"]:
                    _save_file(m, pid, stage, f"file:{urlparse(f['url']).path}", f, guess_types(f["name"], "其他"), report)
            elif kind == "page":
                pg = m.page(cmid)
                text = f"學習平台說明頁：{name}\n\n{pg['text']}"
                _save(pid, stage, key, f"說明_{_safe(name)}.txt", text.encode("utf-8"), text, guess_types(name), report)
                for f in pg["files"]:
                    _save_file(m, pid, stage, f"file:{urlparse(f['url']).path}", f, guess_types(f["name"], "其他"), report)
            elif kind == "resource":
                f = m.resource_file(cmid)
                if f:
                    _save_file(m, pid, stage, key, f, guess_types(f"{name} {f['name']}", "其他"), report, data=f["data"])
            elif kind == "embedded":
                _save_file(m, pid, stage, key, it["file"], guess_types(f"{name} {it['file']['name']}", "其他"), report)
            elif kind == "folder":
                for f in m.folder(cmid)["files"]:
                    _save_file(m, pid, stage, f"file:{urlparse(f['url']).path}", f, guess_types(f["name"], "其他"), report)
            elif kind == "url":
                text = f"學習平台連結：{name}\n網址：{m.url_target(cmid)}"
                _save(pid, stage, key, f"連結_{_safe(name)}.txt", text.encode("utf-8"), text, guess_types(name, "其他"), report)
        texts = {}
        for blk in getattr(m, "page_texts", []):
            if relevant(blk["section"], blk["text"][:400], extra=extra):
                stg = guess_stage(f"{blk['section']} {blk['text'][:200]}", stage_default)
                texts.setdefault(stg, []).append(f"【{blk['section'] or '課程頁'}】\n{blk['text']}")
        for stg, blocks in texts.items():
            text = "老師寫在學習平台課程頁上的文字（由 Agent 整理，例如報告順序、停課或繳交提醒）\n\n" + "\n\n".join(blocks)
            _save(pid, stg, f"pagetext:{stg}", f"學習平台課程頁文字_{stg}.txt", text.encode("utf-8"), text, ["其他"], report)
            fill_group(pid, stg, report)
        for stg, items in assignments.items():
            text = assignment_list_text(items)
            _save(pid, stg, f"assign-list:{stg}", f"學習平台作業清單_{stg}.txt", text.encode("utf-8"), text, ["作業要求"], report)
    apply_oral_notes(pid, report)
    reconcile_deadlines(pid, report)
    report["checked_at"] = db.now()
    db.update_project(pid, moodle_checked_at=report["checked_at"],
                      moodle_candidates=json.dumps(report["candidates"], ensure_ascii=False),
                      moodle_last_report=json.dumps(report, ensure_ascii=False))
    db.log(pid, "學習平台", "檢查學習平台", basis=p["moodle_course_name"],
           result=f"新增 {len(report['added'])}、更新 {len(report['updated'])}、可選匯入 {len(report['candidates'])}")
    return report


TYPE_NAME = {"assign": "作業", "page": "說明頁", "resource": "檔案", "folder": "資料夾", "url": "連結", "embedded": "章節裡的檔案"}


def _safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name)[:40]


def due_for_check(p):
    """打開專題時要不要自動檢查：有連結課程、有設定帳號、距離上次超過 6 小時。"""
    if not p["moodle_course_id"] or not configured():
        return False
    last = p["moodle_checked_at"]
    try:
        return not last or datetime.now() - datetime.fromisoformat(last) > CHECK_EVERY
    except ValueError:
        return True
