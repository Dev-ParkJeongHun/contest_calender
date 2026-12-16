"""
공공기관 공모전 수집기
- 콘테스트코리아: 주최 '정부·지자체·공공기관'(197) 전부
                 + '학교·학회·협회·재단'(195), '단체(센터·위원회·협의회)'(305) 중 공적 주최처만
- 위비티: 주최사 '정부/공공기관'(6), '공기업'(7) 전부 + '비영리/협회/재단'(37) 중 공적 주최처만
- 제외: 참가비가 있는 대회, 공고문에 AI(생성형 AI, 챗GPT, 에이전트 등) 사용 금지가 적힌 대회
  (콘테스트코리아는 세부요강 본문, 위비티는 크롬(헤드리스)으로 연 상세내용으로 판별)
결과: feed.json (접수 마감이 지나지 않은 대회만)
실행: python3 scraper.py [출력경로]
"""
import json, re, sys, time, html, hashlib
from datetime import date, datetime, timedelta, timezone
import urllib.request, urllib.parse, shutil, subprocess
from html.parser import HTMLParser

KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).date()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Accept-Language": "ko-KR,ko;q=0.9"}
DELAY = 0.6

def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        b = r.read()
    time.sleep(DELAY)
    for enc in ("utf-8", "cp949"):
        try: return b.decode(enc)
        except UnicodeDecodeError: pass
    return b.decode("utf-8", "replace")

def txt(s):
    s = re.sub(r"<!--.*?-->", "", s or "", flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()

def norm(t):
    t = re.sub(r"^\s*[\[\(][^\]\)]{1,30}[\]\)]\s*", "", t)  # 앞머리 [기관명] 제거
    return re.sub(r"[^0-9a-z가-힣]", "", t.lower())

# 공모전·경진대회가 아닌 공고(장학생 선발, 체육행사, 교육생 모집, 지원사업 등) 제외
SKIP_RE = re.compile(r"장학생|마라톤|레이스|트레일|철인|부트캠프|교육생|참가자\s*모집|정기공모|지원사업|서포터즈|기자단|봉사단")

# ---------------------------------------------------------------- 같은 대회 묶기
BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>|「|」|『|』|【[^】]*】|〈|〉|《|》|‘|’|“|”|'|\"")
GENERIC = re.compile(r"공모전|공모|경진대회|대회|콘테스트|챌린지|모집|작품|접수|안내|개최|공고|참가자|\d{4}\s*년?|제\s*\d+\s*회|\d+\s*회")
def host_key(h):
    h = re.sub(r"\((재|사|주)\)|㈜|재단법인|사단법인|주식회사|\s", "", h or "")
    return re.sub(r"[^0-9a-z가-힣]", "", h.lower())
def core(title, host=""):
    t = BRACKETS.sub(" ", title or "")
    hk = host_key(host)
    t = GENERIC.sub(" ", t)
    t = re.sub(r"[^0-9a-z가-힣]", "", t.lower())
    if hk and len(hk) >= 3: t = t.replace(hk, "")
    return t
def grams(t):
    return {t[i:i+2] for i in range(len(t)-1)} or {t}
def sim(a, b):
    A, B = grams(a), grams(b)
    return 2 * len(A & B) / (len(A) + len(B)) if A and B else 0
def days_apart(a, b):
    try: return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except Exception: return 99
def same_contest(x, y):
    """마감일이 같거나 하루 차이이고, 핵심 이름이 거의 같거나(또는 한쪽이 다른 쪽을 포함) 주최가 같고 이름이 비슷하면 같은 대회"""
    if x.get("regEnd") and y.get("regEnd") and days_apart(x["regEnd"], y["regEnd"]) > 1: return False
    a, b = core(x["title"], x.get("host")), core(y["title"], y.get("host"))
    if not a or not b: return False
    if a == b or (min(len(a), len(b)) >= 4 and (a in b or b in a)): return True
    s_ = sim(a, b)
    hx, hy = host_key(x.get("host")), host_key(y.get("host"))
    same_host = bool(hx and hy and (hx in hy or hy in hx or sim(hx, hy) >= 0.6))
    return s_ >= 0.75 or (same_host and s_ >= 0.5)

def ymd(s):
    m = re.search(r"(20\d\d)[.\-/](\d{1,2})[.\-/](\d{1,2})", s or "")
    if not m: return ""
    try: return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError: return ""

def money(s):
    """시상내역 문자열에서 총상금(원) 추정. 없으면 0"""
    if not s: return 0
    m = re.search(r"총\s*상금\s*[:：]?\s*([\d,\.]+)\s*(억|천만|백만|만)?\s*원", s)
    if not m:
        m = re.search(r"([\d,\.]+)\s*(억|천만|백만|만)\s*원", s)
    if not m: return 0
    n = float(m[1].replace(",", "") or 0)
    mul = {"억": 1e8, "천만": 1e7, "백만": 1e6, "만": 1e4, None: 1}[m[2]]
    return int(n * mul)

# ---------------------------------------------------------------- 참가비 / AI 금지 판별
EXCLUDED = []   # 제외된 대회 (다른 사이트에 올라온 같은 대회도 빼기 위해)
AI_TERM = r"(생성형\s*)?(AI|A\.I|인공\s*지능|챗\s*GPT|ChatGPT|GPT|미드저니|Midjourney|Gemini|제미나이|Claude|클로드|Copilot|에이전트|생성\s*도구|자동\s*생성)"
BAN_TERM = r"(금지|불가|불허|허용하지\s*않|사용할\s*수\s*없|사용\s*시\s*(실격|탈락|제외|수상\s*취소)|(사용|활용|작성|제작|생성)(한|된|된\s*것으로\s*확인된)\s*(작품|경우|것|사실)[^.]{0,25}(제외|실격|탈락|불가|취소|무효|박탈)|(작성|제작|생성)한\s*경우[^.]{0,10}(실격|제외|탈락)|제출\s*불가|심사\s*(대상\s*)?(에서\s*)?제외|인정하지\s*않|접수\s*불가)"
AI_BAN_RE = re.compile(AI_TERM + r"[^.\n※]{0,40}" + BAN_TERM, re.I)
AI_BAN_RE2 = re.compile(BAN_TERM[:-1] + r")[^.\n※]{0,10}(대상|사항)[^.\n※]{0,30}" + AI_TERM, re.I)

def fee_status(fee_text, body):
    """'free' | 'paid' | '' (모름)"""
    f = (fee_text or "").strip()
    if f:
        if "무료" in f or f in ("없음", "-"): return "free"
        if "유료" in f or re.search(r"\d[\d,]*\s*원", f): return "paid"
    m = re.search(r"참가\s*(비|비용|료)\s*[:：]?\s*([^\n.]{0,30})", body or "")
    if m:
        v = m[2]
        if re.search(r"무료|없음|없습니다|면제", v): return "free"
        if re.search(r"\d[\d,]*\s*(원|만원)|\$\s*\d|유료", v): return "paid"
    return "free" if f else ""

def ai_banned(body):
    for sent in re.split(r"[.\n※]|(?<=[다요])\s", body or ""):
        if AI_BAN_RE.search(sent) or AI_BAN_RE2.search(sent):
            if re.search(r"(사용|활용)\s*(이\s*)?(가능|허용)", sent) and not re.search(r"불가|금지", sent): continue
            return sent.strip()[:160]
    return ""

# ---------------------------------------------------------------- 콘테스트코리아
CK = "https://www.contestkorea.com/sub/"
CK_HOSTS = {"197": "정부·공공기관", "195": "협회·위원회", "305": "협회·위원회"}
# 협회·재단·단체 분류에서는 이름에 공적 성격이 드러나는 주최처만 남김
PUBLIC_RE = re.compile(r"(부|처|청|원|공단|공사|진흥|위원회|대사관|대사|영사관|문화원|협회|협의회|재단|연구원|센터|공제회|조합|시청|도청|군청|구청|교육청|특별자치|광역시|국립|한국|대한)")
PRIVATE_RE = re.compile(r"(주식회사|\(주\)|㈜|컴퍼니|스튜디오|학원|아카데미|기획|엔터|출판사|카페|동아리)")
def is_public(host, label):
    if label == "정부·공공기관" or label == "공기업": return True
    return bool(PUBLIC_RE.search(host or "")) and not PRIVATE_RE.search(host or "")

def ck_list(host, page):
    q = ("displayrow=12&int_gbn=1&Txt_sGn=1&Txt_key=all&Txt_word=&Txt_bcode=&Txt_code1=&Txt_aarea=&Txt_area="
         "&Txt_sortkey=a.int_sort&Txt_sortword=desc&Txt_ahost=&Txt_host%5B%5D=" + host +
         "&Txt_award=&Txt_award2=&Txt_code3=&Txt_tipyn=&Txt_comment=&Txt_resultyn=&Txt_actcode=&page=" + str(page))
    t = get(CK + "list.php?" + q)
    i = t.find('class="list_style_2"')
    if i < 0: return []
    t = t[i:t.find("</ul>\n\t\t\t</div>", i) if t.find("</ul>\n\t\t\t</div>", i) > 0 else i + 200000]
    out = []
    for li in re.split(r"<li(?: class=\"[^\"]*\")?>\s*<!--", t)[1:]:
        m = re.search(r'href="(view\.php\?[^"]+)"', li)
        if not m: continue
        cond = txt((re.search(r'class="condition">(.*?)</span>', li, re.S) or [None, ""])[1])
        ann = txt((re.search(r'class="step-3"><em>발표</em>(.*?)</span>', li, re.S) or [None, ""])[1])
        out.append({"href": html.unescape(m[1]), "cond": cond, "ann": ann,
                    "title": txt((re.search(r'class="txt">(.*?)</span>', li, re.S) or [None, ""])[1]),
                    "category": txt((re.search(r'class="category">(.*?)</span>', li, re.S) or [None, ""])[1])})
    return out

ANN_BODY = re.compile(r"(결과|수상자|당선작|입상자|최종)\s*(발표|공지|안내)[^0-9\n]{0,12}(20\d\d)\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
def announce_date(list_ann, body, reg_end):
    """목록의 '발표 MM.DD'(연도 없음)를 접수 마감 연도 기준으로 계산. 없으면 본문에서 찾음."""
    m = re.match(r"(\d{1,2})\.(\d{1,2})", list_ann or "")
    if m and reg_end:
        y = int(reg_end[:4]); d = _mk(y, int(m[1]), int(m[2]))
        if d and d < reg_end: d = _mk(y + 1, int(m[1]), int(m[2]))
        if d: return d
    b = ANN_BODY.search(body or "")
    if b: return _mk(int(b[3]), int(b[4]), int(b[5])) or ""
    return ""
def _mk(y, mo, d):
    try: return date(y, mo, d).isoformat()
    except ValueError: return ""

def ck_detail(href):
    t = get(CK + href)
    rows = dict((txt(a), b) for a, b in re.findall(r'<th scope="row">(.*?)</th>\s*<td[^>]*>(.*?)</td>', t, re.S))
    def f(k): return txt(rows.get(k, ""))
    reg = f("접수기간")
    dates = re.findall(r"20\d\d[.\-/]\d{1,2}[.\-/]\d{1,2}", reg)
    hp = re.search(r'val2="(https?://[^"]+)"', rows.get("홈페이지", ""))
    ap = re.search(r'href="(https?://[^"]+)"', rows.get("접수하기", ""))
    judge = re.findall(r"20\d\d[.\-/]\d{1,2}[.\-/]\d{1,2}", f("심사기간"))
    title = txt((re.search(r"<h1>(.*?)</h1>", t, re.S) or [None, ""])[1])
    i = t.find("view_detail_area"); j = t.find("tab_style", i + 10) if i >= 0 else -1
    raw = t[i:j if j > 0 else i + 60000] if i >= 0 else ""
    raw = re.sub(r'<h2 class="tip\d".*?</p>', " ", raw, flags=re.S)        # 사이트가 붙인 AI 요약은 빼고
    raw = re.sub(r"<script.*?</script>", " ", raw, flags=re.S)
    raw = re.sub(r"<(br|/p|/li|/div|/tr|/h\d)[^>]*>", "\n", raw, flags=re.I)
    body = "\n".join(x for x in (txt(l) for l in raw.split("\n")) if x)
    return {"title": title, "host": f("주최 . 주관"), "category": f("대표분야"), "target": f("참가대상"),
            "regStart": ymd(dates[0]) if dates else "", "regEnd": ymd(dates[-1]) if dates else "",
            "judgeEnd": ymd(judge[-1]) if judge else "", "region": f("대회지역"),
            "award": f("시상내역")[:300], "benefit": f("특전")[:200], "method": f("접수방법"),
            "homepage": html.unescape(hp[1]) if hp else "", "applyUrl": html.unescape(ap[1]) if ap else "",
            "fee": f("참가비용")[:80], "_body": body}

def collect_ck(max_pages=12):
    res = []
    for host, label in CK_HOSTS.items():
        dead = 0
        for p in range(1, max_pages + 1):
            rows = ck_list(host, p)
            if not rows: break
            live = [r for r in rows if r["cond"] in ("접수중", "접수예정", "마감임박", "")]
            dead = dead + 1 if not live else 0
            if dead >= 2: break
            for r in live:
                try: d = ck_detail(r["href"])
                except Exception as e:
                    print("detail fail", r["href"], e, file=sys.stderr); continue
                if d["regEnd"] and d["regEnd"] < TODAY.isoformat(): continue
                no = re.search(r"str_no=(\d+)", r["href"])
                d.update({"id": "ck" + (no[1] if no else hashlib.md5(r["href"].encode()).hexdigest()[:10]),
                          "src": "콘테스트코리아", "url": CK + r["href"], "hostType": label,
                          "title": d["title"] or r["title"], "category": d["category"] or r["category"]})
                d["prize"] = money(d["award"])
                body = d.pop("_body", "")
                d["announce"] = announce_date(r.get("ann"), body, d["regEnd"])
                fs = fee_status(d["fee"], body); ab = ai_banned(body)
                if fs == "paid" or ab:
                    EXCLUDED.append({"title": d["title"], "host": d["host"], "regEnd": d["regEnd"]})
                    print(f"  제외: {d['title'][:40]} / {'참가비 ' + d['fee'] if fs == 'paid' else 'AI 금지: ' + ab}", file=sys.stderr)
                    continue
                d["feeStatus"] = fs or "unknown"
                d["aiRule"] = "확인됨(금지 문구 없음)" if body else "확인 불가"
                d["checked"] = bool(body)
                if is_public(d["host"], label): res.append(d)
            print(f"ck host={host} page={p} rows={len(rows)} live={len(live)} total={len(res)}", file=sys.stderr)
    return res

# ---------------------------------------------------------------- 위비티
# 위비티 상세 페이지는 일반 요청에는 내용을 비워서 보내고, 실제 브라우저로 열어야 내용이 나옵니다.
# 그래서 설치된 크롬(헤드리스)으로 열어 읽습니다. 크롬이 없으면 상세는 건너뜁니다.
CHROME = next((shutil.which(c) for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if shutil.which(c)), None)

def browser_html(url):
    if not CHROME: return ""
    try:
        r = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu", "--blink-settings=imagesEnabled=false",
                            "--virtual-time-budget=4000", "--dump-dom", url], capture_output=True, timeout=60)
        time.sleep(DELAY)
        return r.stdout.decode("utf-8", "replace")
    except Exception as e:
        print("browser fail", url, e, file=sys.stderr); return ""

class _ById(HTMLParser):
    """id 가 일치하는 요소 안의 글자만 줄 단위로 모음"""
    def __init__(self, target):
        super().__init__(); self.t = target; self.depth = 0; self.lines = [""]
    def handle_starttag(self, tag, attrs):
        if self.depth: 
            self.depth += tag not in ("br", "img", "hr", "input", "meta", "link")
            if tag in ("br", "div", "p", "li", "tr"): self.lines.append("")
        elif dict(attrs).get("id") == self.t: self.depth = 1
    def handle_endtag(self, tag):
        if self.depth and tag not in ("br", "img", "hr", "input", "meta", "link"): self.depth -= 1
    def handle_data(self, d):
        if self.depth: self.lines[-1] += d

def wv_detail(ix):
    t = browser_html(f"{WV}?c=find&s=1&gbn=view&gp=1&ix={ix}")
    if "cd-info-list" not in t: return None
    info = {}
    for k, v in re.findall(r'<span class="tit">(.*?)</span>(.*?)</li>', t, re.S):
        info[txt(k)] = v
    p = _ById("viewContents"); p.feed(t)
    body = "\n".join(x for x in (re.sub(r"\s+", " ", l).strip() for l in p.lines) if x)
    reg = re.findall(r"20\d\d-\d\d-\d\d", txt(info.get("접수기간", "")))
    hp = re.search(r'href="(https?://[^"]+)"', info.get("홈페이지", ""))
    top = txt(info.get("1등 상금", ""))
    return {"target": txt(info.get("응모대상", "")), "regStart": reg[0] if reg else "", "regEnd": reg[-1] if reg else "",
            "homepage": html.unescape(hp[1]) if hp else "", "prizeRange": txt(info.get("총 상금", "")),
            "award": ("1등 " + top) if top else "", "_body": body}
WV = "https://www.wevity.com/"
WV_HOSTS = {"6": "정부·공공기관", "7": "공기업", "37": "협회·위원회"}

def collect_wv(max_pages=8):
    res = []
    for cidx, label in WV_HOSTS.items():
        for p in range(1, max_pages + 1):
            t = get(f"{WV}?c=find&s=1&gub=3&cidx={cidx}&gp={p}")
            i = t.find('<ul class="list">')
            if i < 0: break
            body = t[i:t.find("</ul>", i)]
            items = re.split(r"<li\b", body)[2:]
            live = 0
            for li in items:
                a = re.search(r'href="\?([^"]*ix=(\d+)[^"]*)"[^>]*>(.*?)</a>', li, re.S)
                if not a: continue
                title = txt(re.sub(r"<span class='stat.*?</span>", "", a[3]))
                day = txt((re.search(r'<div class="day">(.*?)</div>', li, re.S) or [None, ""])[1])
                dm = re.search(r"D-(\d+)", day)
                if "D-day" in day or "D-DAY" in day.upper(): n = 0
                elif dm: n = int(dm[1])
                else: continue  # 마감
                live += 1
                organ = txt((re.search(r'class="organ">(.*?)</div>', li, re.S) or [None, ""])[1])
                if not is_public(organ, label): continue
                cat = txt((re.search(r'class="sub-tit">(.*?)</div>', li, re.S) or [None, ""])[1]).replace("분야 :", "").strip()
                cats = [c.strip() for c in cat.split(",") if c.strip()]
                if cats and all(c in ("대외활동/서포터즈", "봉사활동", "취업/창업") for c in cats): continue  # 공모전이 아닌 모집 공고 제외
                if re.search(r"서포터즈|기자단|모집\s*$|봉사단", title): continue
                res.append({"id": "wv" + a[2], "src": "위비티", "url": WV + "?c=find&s=1&gbn=view&ix=" + a[2],
                            "title": title, "host": txt((re.search(r'class="organ">(.*?)</div>', li, re.S) or [None, ""])[1]),
                            "hostType": label, "category": cat.split(",")[0].strip(), "categories": cat,
                            "regStart": "", "regEnd": (TODAY + timedelta(days=n)).isoformat(),
                            "status": txt((re.search(r'class="dday[^"]*">(.*?)</span>', li, re.S) or [None, ""])[1]),
                            "prize": 0, "award": "", "homepage": "", "applyUrl": "", "target": "",
                            "feeStatus": "unknown", "aiRule": "확인 불가", "checked": False})
            print(f"wv cidx={cidx} page={p} live={live} total={len(res)}", file=sys.stderr)
            if live == 0: break
    out = []
    for it in res:
        d = wv_detail(it["id"][2:])
        if not d:
            out.append(it); continue
        body = d.pop("_body", "")
        for k, v in d.items():
            if v: it[k] = v
        fs = fee_status("", body); ab = ai_banned(body)
        if fs == "paid" or ab:
            EXCLUDED.append({"title": it["title"], "host": it["host"], "regEnd": it["regEnd"]})
            print(f"  제외(위비티): {it['title'][:40]} / {'참가비' if fs == 'paid' else 'AI 금지: ' + ab}", file=sys.stderr)
            continue
        it["prize"] = money(body) or money(d.get("award", ""))
        it["announce"] = announce_date("", body, it["regEnd"])
        it["feeStatus"] = fs or ("nomention" if body else "unknown")
        it["aiRule"] = "확인됨(금지 문구 없음)" if body else "확인 불가"
        it["checked"] = bool(body)
        out.append(it)
    print(f"wv details: {sum(1 for i in out if i.get('checked'))}/{len(out)} checked", file=sys.stderr)
    return out

def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "feed.json"
    items = []
    for fn in (collect_ck, collect_wv):          # 콘테스트코리아(상세 정보가 많음)를 먼저 담고 위비티는 빈칸만 채움
        try:
            for it in fn():
                if SKIP_RE.search(it["title"]): continue
                if any(same_contest(it, e) for e in EXCLUDED): continue
                old = next((o for o in items if same_contest(it, o)), None)
                if old:
                    for f, v in it.items():
                        if f in ("id", "src", "url", "feeStatus", "aiRule", "checked", "title"): continue
                        if v and not old.get(f): old[f] = v
                    if it["url"] != old["url"] and it["url"] not in old.setdefault("alsoAt", []): old["alsoAt"].append(it["url"])
                    print(f"  중복 묶음: {it['title'][:35]}  →  {old['title'][:35]}", file=sys.stderr)
                    continue
                items.append(it)
        except Exception as e:
            print("collector failed", fn.__name__, e, file=sys.stderr)
    items.sort(key=lambda x: x.get("regEnd") or "9999")
    json.dump({"collectedAt": datetime.now(KST).isoformat(timespec="minutes"), "count": len(items), "items": items},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    print(f"saved {len(items)} -> {out}", file=sys.stderr)

if __name__ == "__main__":
    main()
