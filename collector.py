"""사옥 신호 수집기

각 PC에서 실행합니다. 하는 일:
1) 이 PC의 Aside 기록(~/.aside/u/0/state.db)을 '읽기 전용'으로 열어
   텔레그램 주제방별 최근 활동(회장님 지시 시각, 봇 답장 시각·첫 줄)을 모읍니다.
2) signals/<그룹id>.json 으로 저장합니다. (MYBOX 동기화로 다른 PC와 공유)
3) signals 폴더의 모든 PC 신호를 합쳐서 data.js 를 다시 씁니다.

텔레그램으로 메시지를 보내거나 Aside 설정을 바꾸지 않습니다.

사용법:
  python collector.py            한 번 실행
  python collector.py --watch    20초마다 계속 실행 (창을 닫으면 멈춤)
"""
import json, os, re, sqlite3, sys, time, datetime, glob, socket

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(os.path.expanduser("~"), ".aside", "u", "0", "state.db")
SIG_DIR = os.path.join(HERE, "signals")
OUT_DIR = HERE  # data.js 를 쓰는 곳. 오피스 서버는 PC 안 폴더로 바꿔서 씀 (PC 두 대가 서로 덮어쓰지 않게)
WORKING_WINDOW = 3 * 3600      # 회장님 지시 후 답이 없으면 3시간까지 '작업 중'
RECENT_WINDOW = 12 * 3600      # 최근 12시간 답장만 상태에 반영
ASK_WORDS = ["승인", "골라", "고르", "선택해", "확인해 주", "확인 부탁", "할까요", "될까요", "어떠세요", "주세요"]


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def norm(s):
    return re.sub(r"\s+", "", s or "")


def clean_title(t):
    t = re.sub(r"\(텔레그램\)\s*$", "", t or "")
    t = re.sub(r"^[^\w가-힣]+", "", t)  # 앞쪽 이모지 제거
    t = re.sub(r"^텔레그램\s*[·\-:|]\s*", "", t)  # '텔레그램 · ' 머리말 제거
    return t.strip()


def same_topic(a, b):
    a, b = norm(clean_title(a)), norm(clean_title(b))
    return bool(a and b) and (a == b or a in b or b in a)


def first_line(text, n=70):
    for line in (text or "").splitlines():
        line = re.sub(r"[*`#>_]+", "", line).strip(" -•\t")
        if line:
            return line[:n] + ("…" if len(line) > n else "")
    return ""


def staff_for(title, rules):
    key = norm(title)
    for r in rules:
        if norm(r["match"]) in key:
            return r["staff"]
    return None


# ---------- 1) 이 PC 기록 읽기 ----------
def collect_local(groups):
    dbs = sorted(glob.glob(os.path.join(os.path.expanduser("~"), ".aside", "u", "*", "state.db")))
    if not dbs:
        print("이 PC에 Aside 기록이 없어요:", DB)
        return []
    mine = []
    for db in dbs:
        try:
            mine += collect_db(db, groups)
        except Exception as e:
            print("Aside 기록을 못 읽었어요:", db, e)
    return sorted(set(mine))


def collect_db(db, groups):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        """select cc.id, cc.title as gtitle, cc.transport_channel_id as chat, cc.transport_thread_id as thread,
                  cc.last_inbound_at, s.title as stitle
           from channel_conversations cc left join sessions s on s.id = cc.session_id
           where cc.kind = 'group'"""
    ).fetchall()
    by_group = {}

    def find_group(title):
        t = norm(title)
        if not t:
            return None
        for g in groups:  # 정확히 같은 이름 먼저
            if norm(g["name"]) == t or t in [norm(a) for a in g.get("aliases", [])]:
                return g
        for g in groups:  # 이름 일부가 겹치면 (예: 리더 ↔ 리더컴 자동화)
            if norm(g["name"]) in t or t in norm(g["name"]):
                return g
        return None

    for r in rows:
        g = find_group(r["gtitle"])
        if not g:
            continue  # 오피스 그룹이 아닌 대화방
        last = con.execute(
            """select desired_text, coalesce(delivered_at, created_at) as at from channel_outbox
               where conversation_id = ? and state = 'sent' order by created_at desc limit 1""", (r["id"],)
        ).fetchone()
        recent = con.execute(
            """select desired_text, coalesce(delivered_at, created_at) as at from channel_outbox
               where conversation_id = ? and state = 'sent' order by created_at desc limit 3""", (r["id"],)
        ).fetchall()
        chat = (r["chat"] or "").replace("telegram:", "")
        thread = (r["thread"] or "").split(":")[-1] if (r["thread"] or "").count(":") >= 2 else ""
        title = clean_title(r["stitle"]) if r["stitle"] else ("General" if thread in ("", "1") else f"주제 {thread}")
        link = ""
        if chat.startswith("-100"):
            link = f"https://t.me/c/{chat[4:]}/{thread}" if thread else f"https://t.me/c/{chat[4:]}"
        by_group.setdefault(g["id"], []).append({
            "title": title,
            "thread": thread,
            "link": link,
            "lastInbound": r["last_inbound_at"] or 0,
            "lastOut": (last["at"] if last else 0) or 0,
            "lastText": first_line(last["desired_text"]) if last else "",
            "ask": bool(last and any(w in (last["desired_text"] or "")[-300:] for w in ASK_WORDS)),
            "recent": [{"at": x["at"], "text": first_line(x["desired_text"])} for x in recent],
        })
    con.close()
    out = []
    os.makedirs(SIG_DIR, exist_ok=True)
    for gid, topics in by_group.items():
        g = next(x for x in groups if x["id"] == gid)
        sig = {"group": gid, "groupName": g["name"], "pc": g["pc"], "host": socket.gethostname(),
               "collectedAt": int(time.time()), "topics": topics}
        path = os.path.join(SIG_DIR, f"{gid}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sig, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        out.append(gid)
    return out


# ---------- 2) 모든 PC 신호 합치기 → data.js ----------
def hm(ts):
    if not ts:
        return ""
    d = datetime.datetime.fromtimestamp(ts)
    return d.strftime("%H:%M") if d.date() == datetime.date.today() else f"{d.month}/{d.day} {d:%H:%M}"


def build(groups, rules, overrides=None):
    overrides = overrides or {}
    now = int(time.time())
    sigs = {}
    for p in glob.glob(os.path.join(SIG_DIR, "*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                s = json.load(f)
            cur = sigs.get(s["group"])
            if not cur:
                sigs[s["group"]] = s
                continue
            # 같은 그룹 신호가 여러 개(Aside 기록 + 텔레그램 직접 읽기)면 주제방별로 더 최근 것을 씀
            merged = {norm(t["title"]): t for t in cur["topics"]}
            for t in s["topics"]:
                k = norm(t["title"])
                old = merged.get(k)
                if not old or max(t["lastOut"], t["lastInbound"]) > max(old["lastOut"], old["lastInbound"]):
                    if old and not t.get("link"):
                        t["link"] = old.get("link", "")
                    if old and t.get("textMissing") and old.get("lastText") and abs(old["lastOut"] - t["lastOut"]) <= 180:
                        t["lastText"], t["ask"], t["textMissing"] = old["lastText"], old.get("ask", False), False
                    merged[k] = t
                elif old.get("textMissing") and t.get("lastText") and abs(old["lastOut"] - t["lastOut"]) <= 180:
                    old["lastText"], old["ask"], old["textMissing"] = t["lastText"], t.get("ask", False), False
            cur["topics"] = list(merged.values())
            cur["collectedAt"] = max(cur["collectedAt"], s["collectedAt"])
        except Exception as e:
            print("신호 파일을 못 읽었어요:", p, e)

    topics, staff, feed, approvals, tasks = [], {}, [], [], []
    for g in groups:
        sig = sigs.get(g["id"])
        live_list = sig["topics"] if sig else []
        for t in live_list:
            t["title"] = clean_title(t["title"])
        live = {}
        extra = []
        for t in live_list:  # 목록의 방 이름과 맞추기 (예: '코칭후기 자동화' → '코칭후기')
            cat = next((n for n in g["topics"] if same_topic(n, t["title"])), None)
            key = norm(cat or t["title"])
            old = live.get(key)
            if not old or max(t["lastOut"], t["lastInbound"]) > max(old["lastOut"], old["lastInbound"]):
                live[key] = t
            if not cat and t["title"] not in extra:
                extra.append(t["title"])
        names = list(g["topics"]) + extra
        for name in names:
            okey = f"{g['name']}|{name}"
            sid = overrides[okey] if okey in overrides else staff_for(name, rules)  # 설정 화면에서 직접 고른 연결이 먼저
            t = live.get(norm(name))
            status, text, at = "idle", "", 0
            if t:
                li, lo = t["lastInbound"], t["lastOut"]
                if li > lo and now - li < WORKING_WINDOW:
                    status, text, at = "working", "회장님 지시 처리 중", li
                elif lo and now - lo < RECENT_WINDOW:
                    status = "waiting" if t["ask"] else "done"
                    text, at = (t["lastText"] or "새 답장이 왔어요 (텔레그램에서 확인)"), lo
                elif lo:  # 오래된 소식도 글자는 보여 줌 (상태는 '대기')
                    text, at = t["lastText"], lo
                for r in t.get("recent", []):
                    if r["at"] and r.get("text") and now - r["at"] < 24 * 3600 and sid:
                        feed.append({"at": r["at"], "time": hm(r["at"]), "room": sid.split(".")[0], "staff": sid,
                                     "group": g["name"], "topic": name, "type": "info", "text": r["text"], "link": t["link"]})
            topics.append({"group": g["id"], "groupName": g["name"], "pc": g["pc"], "title": name, "staff": sid,
                           "status": status, "text": text, "time": hm(at), "at": at,
                           "link": t["link"] if t else "", "live": bool(sig)})
            if not sid or status == "idle":
                continue
            prev = staff.get(sid)
            if not prev or at > prev["at"]:
                staff[sid] = {"status": status, "task": f"[{g['name']}·{name}] {text}", "at": at}
            room = sid.split(".")[0]
            if status == "waiting":
                approvals.append({"id": f"{g['id']}-{norm(name)}-{at}", "room": room, "staff": sid,
                                  "groupName": g["name"], "topic": name,
                                  "title": f"{g['name']} · {name}", "detail": text, "link": t["link"], "at": at})
            col = {"working": "doing", "waiting": "review", "done": "done"}[status]
            tasks.append({"id": f"{g['id']}-{norm(name)}", "room": room, "staff": sid, "title": name,
                          "group": g["name"], "col": col, "eta": "", "at": at})

    feed.sort(key=lambda x: x["at"])
    approvals.sort(key=lambda x: -x["at"])
    tasks.sort(key=lambda x: -x["at"])
    for k in staff:
        staff[k].pop("at", None)
    pcs = [{"group": g["name"], "pc": g["pc"], "connected": g["id"] in sigs,
            "collectedAt": hm(sigs[g["id"]]["collectedAt"]) if g["id"] in sigs else ""} for g in groups]
    state = {"sample": False, "updatedAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
             "pcs": pcs, "staff": staff, "topics": topics, "tasks": tasks, "feed": feed[-40:], "approvals": approvals}
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, "data.js")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("// 수집기가 자동으로 쓰는 파일입니다. 직접 고치지 마세요.\n")
        f.write("window.OFFICE_STATE = " + json.dumps(state, ensure_ascii=False, indent=1) + ";\n")
    os.replace(tmp, path)
    return state


def run_once():
    groups = load("groups.json")["groups"]
    topics = load("topics.json")
    mine = collect_local(groups)
    st = build(groups, topics["rules"], topics.get("overrides", {}))
    on = [p["group"] for p in st["pcs"] if p["connected"]]
    print(f"[{datetime.datetime.now():%H:%M:%S}] 이 PC 그룹: {', '.join(mine) or '없음'} · 연결된 그룹: {', '.join(on)} · 승인 대기 {len(st['approvals'])}건")


if __name__ == "__main__":
    if "--watch" in sys.argv:
        import subprocess
        while True:
            # 매번 새 프로세스로 실행 → MYBOX로 collector.py 가 바뀌어도 창을 다시 켤 필요 없음
            try:
                subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__)], cwd=HERE, timeout=120)
            except Exception as e:
                print("오류:", e)
            time.sleep(20)
    else:
        run_once()
