"""사옥 로컬 서버

- 이 PC에서만 열립니다 (127.0.0.1). 다른 PC나 인터넷에서는 접속할 수 없습니다.
- http://localhost:8765/          오피스 화면
- http://localhost:8765/설정.html  설정 화면 (저장 버튼이 config.js, topics.json 을 다시 씀)

사용법: python server.py   (또는 오피스_열기.bat 더블클릭)
"""
import http.server, json, os, sys, socketserver, webbrowser, threading, urllib.parse, time

HERE = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
# ---- 복제본: 설정 파일 (설치 때 만들어짐) ----
def _clone_cfg():
    try:
        with open(os.path.join(HERE, "사옥설정.json"), encoding="utf-8-sig") as _f:
            return json.load(_f) or {}
    except Exception:
        return {}
CLONE_CFG = _clone_cfg()
sys.path.insert(0, HERE)
import collector

PORT = int(CLONE_CFG.get("port") or 8770)   # 복제본: 사옥설정.json
# SJ-058 (12-03 회장님 "이미지 뜨는 게 너무 늦어 … 실시간으로 바로바로 뜰 수 있게" → PC 포함 전 기기):
#  그림(png·webp·jpg)만 기기에 저장 허용(주소에 ?v= 있으면 1년, 없으면 하루) · 같은 이름 .webp 가 있으면 webp 로 보냄(모양·크기 같음)
#  화면(index.html)·API 는 지금처럼 no-store · 되돌리기: False
IMGFAST_ON = True
if IMGFAST_ON:
    import mimetypes as _sj058_mt
    _sj058_mt.add_type("image/webp", ".webp")
# SJ-059 (12-03 회장님 "4 5 6 바로 … 바로 적용", PC 포함 전 기기) — 하나씩 끌 수 있게 스위치 따로:
#  GZIP_ON  = ④ 글자 응답(화면·js·css·json·/api) 압축해서 보내기(브라우저가 gzip 받을 수 있을 때만, 그림은 안 함) · 되돌리기: False
#  HISTD_ON = ⑤ 채팅 기록: 화면이 전에 받은 기록 번호(rv)를 보내면 바뀐 뒤쪽(새 글)만 보냄, 모르는 번호면 전체 · 되돌리기: False
GZIP_ON = True
HISTD_ON = True
# SJ-061 (12-03 회장님 "붙여넣기도 진행"): 사진 보내기 성공·실패를 server.log 에도 남김(지금은 화면에만 뜸) · 되돌리기: False
PHOTOLOG_ON = True
FILE175_ON = True   # SJ-175: 대화창 파일 바로 받기 (/api/file) · 되돌리기 False
import gzip as _sj059_gz, collections as _sj059_col
_SJ059_GZC = {}   # 화면 파일 압축본 (경로, 수정시각, 크기) → 압축 바이트
_SJ059_HD = {}    # (방, 개수) → 최근 기록 4개 {rv: [글 json]}
_SJ059_LK = threading.Lock()


def _sj059_delta(gk, q, obj):
    """⑤ 새 글만: 화면이 가진 기록(rv) 뒤로 바뀐 부분만 — 결과 = 예전기록[s:s+n] + messages"""
    msgs = obj.get("messages") or []
    js = [json.dumps(m, ensure_ascii=False, sort_keys=True) for m in msgs]
    rv = hashlib.md5("\n".join(js).encode("utf-8")).hexdigest()[:16]
    base = (q.get("rv") or [""])[0]
    with _SJ059_LK:
        d = _SJ059_HD.setdefault(gk, _sj059_col.OrderedDict())
        prev = d.get(base) if base else None
        d[rv] = js
        d.move_to_end(rv)
        while len(d) > 4:
            d.popitem(last=False)
        if len(_SJ059_HD) > 400:
            _SJ059_HD.pop(next(iter(_SJ059_HD)))
    obj["rv"] = rv
    if prev is None:
        return obj
    if not js:
        s = 0
    else:
        try:
            s = prev.index(js[0])
        except ValueError:
            return obj   # 겹치는 데가 없으면 전체
    n = 0
    while s + n < len(prev) and n < len(js) and prev[s + n] == js[n]:
        n += 1
    obj["messages"] = msgs[n:]
    obj["d"] = [s, n]
    return obj
GROUPS ={"chair", "ops", "make", "sell"}

# 이 PC 전용 데이터 폴더 (MYBOX 에 올라가지 않음 → 집 PC·사무실 PC 서버가 서로 덮어쓰지 않음)
LOCAL_DATA = os.path.join(os.path.expanduser("~"), ".saok_clone", "data")
os.makedirs(os.path.join(LOCAL_DATA, "signals"), exist_ok=True)
if sys.stdout is None or "--hidden" in sys.argv:  # 창 없이(pythonw) 실행되면 기록을 파일로
    _log = open(os.path.join(LOCAL_DATA, "server.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log
    print(f"\n===== 오피스 서버 시작 {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
collector.SIG_DIR = os.path.join(LOCAL_DATA, "signals")
collector.OUT_DIR = LOCAL_DATA

# ---------- 텔레그램 (회장님 계정, 이 PC에 로그인돼 있을 때만) ----------
import asyncio, time
TG = {"loop": None, "client": None, "ready": False, "error": "", "ents": {}}


def tg_groups():
    return collector.load("groups.json")["groups"]


async def tg_find_entity(group_name):
    if group_name in TG["ents"]:
        return TG["ents"][group_name]
    from telethon.tl.types import Channel
    target = None
    groups = tg_groups()
    g = next((x for x in groups if x["name"] == group_name), None)
    names = [group_name] + (g.get("aliases", []) if g else [])
    async for d in TG["client"].iter_dialogs():
        if isinstance(d.entity, Channel) and getattr(d.entity, "megagroup", False):
            if any(collector.norm(n) == collector.norm(d.name) for n in names):
                target = d.entity
                break
    if not target:
        async for d in TG["client"].iter_dialogs():
            if isinstance(d.entity, Channel) and getattr(d.entity, "megagroup", False):
                if any(collector.norm(n) in collector.norm(d.name) or collector.norm(d.name) in collector.norm(n) for n in names):
                    target = d.entity
                    break
    if not target:
        raise ValueError(f"텔레그램에서 '{group_name}' 그룹을 못 찾았어요")
    TG["ents"][group_name] = target
    return target


# ---------- 실시간 수신: 텔레그램이 새 메시지를 밀어주면 바로 메모리에 넣고, 화면은 기다렸다가 바로 받음 ----------
TOPIC_MAP = {}   # 그룹이름 → (시각, {주제방 id: 제목})
LIVE = {}        # (그룹이름, 주제방 id) → 최근 메시지 목록 (오래된 것 → 최신)
LIVE_MAX = 100
CHAT2GROUP = {}  # 텔레그램 chat id → 그룹이름
VER = {"n": 0, "changed": []}           # 바뀔 때마다 n 이 1씩 올라감
VER_COND = threading.Condition()
LIVE_STAT = {"events": 0}  # 실시간으로 받은 메시지 수 (상태 확인용)


def live_bump(group_name, title):
    with VER_COND:
        VER["n"] += 1
        VER["changed"] = (VER["changed"] + [[VER["n"], group_name, title]])[-200:]
        VER_COND.notify_all()


async def tg_topic_map(group_name, force=False):
    import tg_reader
    hit = TOPIC_MAP.get(group_name)
    if hit and not force and time.time() - hit[0] < 300:
        return hit[1]
    ent = await tg_find_entity(group_name)
    res = await tg_reader.get_topics(TG["client"], ent)
    m = {t.id: t.title for t in res.topics if getattr(t, "title", None)}
    TOPIC_MAP[group_name] = (time.time(), m)
    return m


async def tg_topic_id(group_name, topic):
    for force in (False, True):
        m = await tg_topic_map(group_name, force)
        tid = next((i for i, t in m.items() if collector.same_topic(t, topic)), None)
        if tid:
            return tid
    raise ValueError(f"'{group_name}' 그룹에서 '{topic}' 업무방을 못 찾았어요")


def msg_media(m):
    """사진·영상·파일 종류만 표시 (여기서는 내려받지 않음 → 대화 불러오기 속도 그대로)"""
    try:
        if m.photo:
            return "photo", ""
        if m.document:
            mime = getattr(m.document, "mime_type", "") or ""
            name = (m.file.name if m.file else "") or ""
            if mime.startswith("image/"):
                return "photo", name
            if mime.startswith("video/") or m.video or m.gif:
                return "video", name
            return "file", name
    except Exception:
        pass
    return "", ""


def msg_link(m):
    """텔레그램 앱에서 이 메시지를 바로 여는 링크"""
    cid = getattr(getattr(m, "peer_id", None), "channel_id", None)
    if not cid:
        return ""
    tid = msg_topic_id(m)
    return f"https://t.me/c/{cid}/{tid}/{m.id}" if tid and tid != 1 else f"https://t.me/c/{cid}/{m.id}"


def msg_dict(m, is_bot):
    import tg_reader
    kind, fname = msg_media(m)
    d = {"id": m.id, "who": "bot" if is_bot else ("me" if m.out else "other"),
         "text": tg_reader.msg_text(m) or ("[사진]" if kind == "photo" else "[영상]" if kind == "video" else "[파일]" if kind else ""),
         "at": int(m.date.timestamp())}
    if kind:
        d["media"], d["fname"], d["link"] = kind, fname, msg_link(m)
    return d


MEDIA_DIR = os.path.join(LOCAL_DATA, "media")
os.makedirs(MEDIA_DIR, exist_ok=True)
try:  # 7일 지난 사진은 정리
    for _f in os.listdir(MEDIA_DIR):
        _p = os.path.join(MEDIA_DIR, _f)
        if time.time() - os.path.getmtime(_p) > 7 * 86400:
            os.remove(_p)
except Exception:
    pass


async def tg_photo(group_name, mid):
    """누른 사진 하나만 그때 내려받음 (한 번 받은 건 이 PC에 보관해서 다음엔 바로)"""
    import hashlib as _h
    key = _h.md5(f"{group_name}|{mid}".encode()).hexdigest()
    for ext in (".jpg", ".png", ".webp", ".gif"):
        p = os.path.join(MEDIA_DIR, key + ext)
        if os.path.exists(p):
            return p
    ent = await tg_find_entity(group_name)
    msg = await TG["client"].get_messages(ent, ids=int(mid))
    if not msg or msg_media(msg)[0] != "photo":
        raise ValueError("사진을 찾지 못했어요")
    out = await TG["client"].download_media(msg, file=os.path.join(MEDIA_DIR, key))
    if not out:
        raise ValueError("사진을 받지 못했어요")
    return out


def msg_topic_id(m):
    r = getattr(m, "reply_to", None)
    if not r:
        return 1  # General
    if getattr(r, "forum_topic", False):
        return getattr(r, "reply_to_top_id", None) or r.reply_to_msg_id
    return getattr(r, "reply_to_top_id", None) or 1


async def tg_send(group_name, topic, text):
    ent = await tg_find_entity(group_name)
    tid = await tg_topic_id(group_name, topic)
    msg = await TG["client"].send_message(ent, text, reply_to=tid)
    live_add(group_name, tid, msg_dict(msg, False))  # 보낸 글은 바로 화면에
    return msg.id


async def tg_create_topic(group_name, title):
    """그룹에 새 주제방 만들기 (이미 있으면 그 방 번호를 돌려줌)"""
    import random
    from telethon import functions
    if not title or len(title) > 60:
        raise ValueError("방 이름을 1~60자로 적어 주세요")
    m = await tg_topic_map(group_name, True)
    old = next((i for i, t in m.items() if collector.same_topic(t, title)), None)
    if old:
        return old
    ent = await tg_find_entity(group_name)
    req = getattr(functions.channels, "CreateForumTopicRequest", None)
    if req:
        await TG["client"](req(channel=ent, title=title, random_id=random.getrandbits(63)))
    else:
        await TG["client"](functions.messages.CreateForumTopicRequest(peer=ent, title=title, random_id=random.getrandbits(63)))
    m = await tg_topic_map(group_name, True)
    return next((i for i, t in m.items() if collector.same_topic(t, title)), None)


def live_add(group_name, tid, d, edit=False):
    key = (group_name, tid)
    if key not in LIVE:
        return  # 아직 아무도 안 연 방은 처음 열 때 통째로 읽음
    lst = LIVE[key]
    i = next((k for k, x in enumerate(lst) if x["id"] == d["id"]), None)
    if i is not None:
        lst[i] = d
    elif not edit:
        lst.append(d)
        del lst[:-LIVE_MAX]
    else:
        return
    title = (TOPIC_MAP.get(group_name) or (0, {}))[1].get(tid, "")
    live_bump(group_name, title)


LIVE_AT = {}       # (그룹, 방) → 마지막으로 텔레그램에서 직접 읽은 시각
LIVE_BUSY = set()  # 지금 뒤에서 새로 읽는 중인 방
LIVE_REFRESH = 12  # 실시간 알림을 놓쳐도 이 초마다 한 번은 직접 확인 (화면은 기다리지 않음)


async def _live_fetch(group_name, tid):
    ent = await tg_find_entity(group_name)
    CHAT2GROUP[ent.id] = group_name
    msgs = await TG["client"].get_messages(ent, limit=LIVE_MAX, reply_to=tid)
    LIVE_AT[(group_name, tid)] = time.time()
    return [msg_dict(m, bool(getattr(m.sender, "bot", False))) for m in reversed(msgs)]


async def _live_refresh(group_name, tid):
    key = (group_name, tid)
    try:
        new = await _live_fetch(group_name, tid)
        old = LIVE.get(key) or []
        if [(x["id"], x["text"]) for x in new] != [(x["id"], x["text"]) for x in old[-len(new):]] or len(new) != len(old[-len(new):]):
            LIVE[key] = new
            title = (TOPIC_MAP.get(group_name) or (0, {}))[1].get(tid, "")
            live_bump(group_name, title)
    except Exception as e:
        print("방 새로 읽기 오류:", group_name, tid, e)
    finally:
        LIVE_BUSY.discard(key)


async def tg_history(group_name, topic, limit=40):
    """업무방 최근 대화 (오래된 것 → 최신 순). 한 번 읽은 방은 메모리에서 바로 주고,
    오래됐으면 뒤에서 텔레그램을 다시 읽어 바뀐 게 있으면 화면에 바로 알림"""
    tid = await tg_topic_id(group_name, topic)
    key = (group_name, tid)
    if key not in LIVE:
        LIVE[key] = await _live_fetch(group_name, tid)
    elif time.time() - LIVE_AT.get(key, 0) > LIVE_REFRESH and key not in LIVE_BUSY:
        LIVE_BUSY.add(key)
        asyncio.ensure_future(_live_refresh(group_name, tid))
    return LIVE[key][-limit:]


async def on_live(event, edit=False):
    try:
        m = event.message
        cid = getattr(event, "chat_id", None)
        gname = CHAT2GROUP.get(abs(cid) % 10**12 if cid else None) or CHAT2GROUP.get(getattr(getattr(m, "peer_id", None), "channel_id", None))
        if not gname:
            return
        tid = msg_topic_id(m)
        if (gname, tid) not in LIVE:
            return
        LIVE_STAT["events"] += 1
        snd = await event.get_sender()
        live_add(gname, tid, msg_dict(m, bool(getattr(snd, "bot", False))), edit)
    except Exception as e:
        print("실시간 수신 오류:", e)


async def tg_live_setup(client):
    from telethon import events
    for g in tg_groups():
        try:
            ent = await tg_find_entity(g["name"])
            CHAT2GROUP[ent.id] = g["name"]
        except Exception as e:
            print("실시간 그룹 연결 실패:", g.get("name"), e)
    client.add_event_handler(lambda e: on_live(e, False), events.NewMessage())
    client.add_event_handler(lambda e: on_live(e, True), events.MessageEdited())
    print("텔레그램 실시간 수신 켜짐:", ", ".join(CHAT2GROUP.values()))


def start_telegram():
    try:
        import tg_reader
        from telethon import TelegramClient
    except Exception as e:
        TG["error"] = f"telethon 없음: {e}"
        return
    conf = tg_reader.load_conf()
    if conf and not (tg_reader.valid_api_id(conf.get("api_id")) and tg_reader.valid_api_hash(conf.get("api_hash"))):
        TG["error"] = "api_id/api_hash 값이 올바르지 않아요 (텔레그램_로그인.bat 다시 실행)"
        return
    if not conf or not os.path.exists(tg_reader.SESSION + ".session"):
        TG["error"] = "텔레그램 로그인 전 (텔레그램_로그인.bat 실행 필요)"
        return
    loop = asyncio.new_event_loop()
    TG["loop"] = loop

    async def main():
        client = TelegramClient(tg_reader.SESSION, conf["api_id"], conf["api_hash"])
        await client.connect()
        if not await client.is_user_authorized():
            TG["error"] = "텔레그램 로그인이 풀렸어요 (텔레그램_로그인.bat 다시 실행)"
            return
        TG["client"], TG["ready"], TG["error"] = client, True, ""
        print("텔레그램 연결됨: 화면에서 바로 답할 수 있어요.")
        try:
            await tg_live_setup(client)
        except Exception as e:
            print("실시간 수신 설정 오류:", e)
        cache = {}
        while True:  # 60초마다 세 그룹을 직접 읽어서 화면 갱신
            try:
                topics = collector.load("topics.json")
                await tg_reader.read_once(client, tg_groups(), cache)
                collector.build(tg_groups(), topics["rules"], topics.get("overrides", {}))
            except Exception as e:
                print("텔레그램 읽기 오류:", e)
            await asyncio.sleep(60)

    def run():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(main())
    threading.Thread(target=run, daemon=True).start()


def tg_call(coro, timeout=40):
    if not TG["ready"]:
        raise ValueError(TG["error"] or "텔레그램이 아직 연결되지 않았어요")
    return asyncio.run_coroutine_threadsafe(coro, TG["loop"]).result(timeout)


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def check_config(cfg):
    rooms = cfg.get("rooms")
    if not isinstance(rooms, list) or not rooms:
        raise ValueError("방 목록이 비어 있어요")
    ids = set()
    for r in rooms:
        for k in ("id", "name", "floor", "group", "box", "staff"):
            if k not in r:
                raise ValueError(f"방에 {k} 값이 없어요")
        if r["group"] not in GROUPS:
            raise ValueError(f"알 수 없는 방 색 그룹: {r['group']}")
        if r["id"] in ids:
            raise ValueError(f"방 id가 겹쳐요: {r['id']}")
        ids.add(r["id"])
        sids = set()
        for s in r["staff"]:
            if not s.get("id") or not s.get("name"):
                raise ValueError(f"{r['name']} 방 직원에 이름이 없어요")
            if s["id"] in sids:
                raise ValueError(f"{r['name']} 방에 같은 직원 id가 있어요: {s['id']}")
            sids.add(s["id"])
            for k in ("x", "y"):
                s[k] = round(float(s.get(k, 50)), 1)
            img = str(s.get("img", ""))
            if img and not os.path.exists(os.path.join(HERE, "chars", img + ".png")):
                raise ValueError(f"캐릭터 파일이 없어요: {img}")


# ---------- 폰 접속: Tailscale(주인 기기끼리만) + PIN ----------
import ipaddress, hashlib, hmac, secrets, getpass
PRIV = os.path.join(os.path.expanduser("~"), ".saok_clone")
# 세 PC 이어받기: ~/.saok_clone/slack_proxy.json = {"chain": ["http://집:8765", "http://사무실:8765", "http://그룹:8765"]}
# - 순서상 앞에 있는 PC 중 살아 있는 첫 번째가 '주 사옥'(슬랙 실시간 연결). 나머지는 /api/… 를 주 사옥에서 받아 옴
# - 주 사옥이 1분(3번 연속) 응답이 없으면 다음 PC가 스스로 슬랙 연결을 이어받고, 앞 PC가 돌아오면 돌려줌
# - 예전 형식 {"url": "..."} 도 그대로 됨 (그 주소만 따라감, 이어받기 없음)
try:
    with open(os.path.join(PRIV, "slack_proxy.json"), encoding="utf-8-sig") as _f:
        PROXY = json.load(_f) or {}
except Exception:
    PROXY = {}
PROXY.setdefault("chain", [])
FAILOVER = {"me": None, "fails": 0, "role": "leader" if not (PROXY.get("url") or PROXY["chain"]) else "?"}
PIN_FILE = os.path.join(PRIV, "pin.json")
SESS_FILE = os.path.join(PRIV, "phone_sessions.json")
TS_NET = ipaddress.ip_network("100.64.0.0/10")  # Tailscale 주소 범위
LOCK = {"fails": 0, "until": 0}


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _hash_pin(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def set_pin():
    os.makedirs(PRIV, exist_ok=True)
    print("폰에서 오피스를 열 때 넣을 PIN을 정하세요 (숫자 6~12자리). 입력한 글자는 화면에 안 보여요.")
    while True:
        p1 = getpass.getpass("PIN: ").strip()
        if not (p1.isdigit() and 6 <= len(p1) <= 12):
            print("  → 숫자 6~12자리로 정해 주세요.")
            continue
        if getpass.getpass("PIN 한 번 더: ").strip() != p1:
            print("  → 두 번 넣은 PIN이 달라요. 다시 정해 주세요.")
            continue
        break
    salt = secrets.token_hex(16)
    with open(PIN_FILE, "w", encoding="utf-8") as f:
        json.dump({"salt": salt, "hash": _hash_pin(p1, salt)}, f)
    with open(SESS_FILE, "w", encoding="utf-8") as f:
        json.dump([], f)  # PIN을 바꾸면 기존 폰 로그인은 모두 풀림
    print("PIN을 저장했어요. 오피스_열기.bat 을 다시 켜면 폰에서 열 수 있어요.")


# ---------- 바꾸기 비밀번호: 보기는 그냥, 추가·삭제·보내기만 비밀번호 (한 번 넣으면 그 기기에서 1년 기억) ----------
# '설정'(설정.html·저장)을 쓸 수 있는 주인 기기 — 이 PC는 항상 허용, 나머지는 Tailscale 주소로 지정
OWNER_FILE = os.path.join(PRIV, "owner_devices.json")
OWNER_DEFAULT = {"devices": {"127.0.0.1": "이 PC"}}   # 복제본: 주인 = 설치한 PC
# ---------- 사업시스템 만들기 ([설정] 화면) ----------
# 설계는 MYBOX 공용 파일 business_system.json 하나 (집·사무실 사옥 같은 내용)
# 업무지시에 '⚙ 자동화 세팅'을 체크하면 → 담당 PC의 '채팅방 세팅' 슬랙방에 요청 → 그 PC Aside가 슬랙방 개설 · 봇 연결 · 업무설명으로 지침 연결
# → 연결되면 사옥 팀 화면(team_panels.json)의 같은 팀 · 칸에 그 방이 자동으로 붙음
BIZ_FILE = os.path.join(HERE, "business_system.json")
BIZ_PC_GROUP = {"집": "사옥", "사무실": "사옥", "그룹": "사옥"}   # 복제본: 한 PC · 한 그룹
BIZ_SETTING_ROOM = {k: ("사옥", "사옥 세팅") for k in ("집", "사무실", "그룹")}   # 복제본: 새 방 요청은 「사옥 세팅」 방으로
BIZ_TEAM_ID = {"아이템팀": "item", "제품팀": "product", "매장팀": "store", "마케팅팀": "marketing", "세일즈팀": "sales", "운영팀": "ops"}
BIZ_LOCK = threading.Lock()
import re
# 업무설명에 '기존 지침 그대로 써줘' 같은 말을 쓰면 → 그 방 Aside에게 지침을 받아 업무설명 칸에 채움
GUIDE_PULL_RE = re.compile(r"기존\s*지침.*(그대로|불러|가져|옮겨|써|넣어)")


def biz_pc(owner):
    o = str(owner or "")
    if "사무실" in o or "리더" in o:
        return "사무실"
    if "그룹" in o:
        return "그룹"
    return "집"   # 집 PC · 통합(집·사무실 중 주 PC) · 비어 있음


def business_save(data, from_page=False):
    """저장 + (화면에서 저장했으면) 이름 바뀐 방을 '적용 대기'로 모으고, 사옥 팀 화면을 설계대로 맞춤"""
    data["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
    pulls = []
    with BIZ_LOCK:
        if from_page:   # 슬랙방이 있는 업무의 업무명이 바뀌었으면 적용 대기 목록에 (실제 변경은 [사옥에 적용] 때만)
            old = _load(BIZ_FILE, {}) or {}
            pend = {x["id"]: x for x in (old.get("_renames") or []) if isinstance(x, dict) and x.get("id")}
            before = {r.get("id"): r for _, _, _, r in _biz_rooms(old) if r.get("id")}
            for _, _, _, r in _biz_rooms(data):
                o = before.get(r.get("id"))
                if not r.get("ch") or not o:
                    continue
                orig = pend[r["id"]]["old"] if r["id"] in pend else o.get("name", "")
                new = str(r.get("name", "")).strip()
                if new and new != orig:
                    pend[r["id"]] = {"id": r["id"], "ch": r["ch"], "old": orig, "new": new}
                else:
                    pend.pop(r["id"], None)
            data["_renames"] = list(pend.values())
            # 업무설명이 '기존 지침 그대로 써줘' → 지침 불러오기 (적용 대기에는 안 넣음)
            for _, _, _, r in _biz_rooms(data):
                o = before.get(r.get("id")) or {}
                for k in ("_pullAt", "_pulledAt", "_pullPrev"):   # 서버만 아는 값은 그대로 유지
                    if k in o:
                        r[k] = o[k]
                st = str(o.get("autoStatus", "") or "")
                if "지침" in st and ("불러" in st or "없음" in st):
                    r["autoStatus"] = st
                if not r.get("ch") or not GUIDE_PULL_RE.search(str(r.get("desc", "") or "")):
                    continue
                if not GUIDE_PULL_RE.search(str(o.get("desc", "") or "")) and time.time() - float(o.get("_pulledAt", 0) or 0) < 90:
                    r["desc"] = o.get("desc", "")   # 방금 불러온 지침을 화면의 옛 글자가 덮지 않게
                    r.pop("orig", None)
                    continue
                if "불러오는 중" in st and time.time() - float(o.get("_pullAt", 0) or 0) < 900:
                    continue
                r["autoStatus"] = "지침 불러오는 중 " + time.strftime("%H:%M")
                r["_pullAt"] = time.time()
                r["_pullPrev"] = "" if GUIDE_PULL_RE.search(str(o.get("desc", "") or "")) else str(o.get("desc", "") or "")
                pulls.append(r["id"])
            # 슬랙방이 있는 업무의 업무설명이 바뀌었으면 → 그 방 Aside 지침 '이 방의 역할'에 반영 대기 ([사옥에 적용] 때)
            dpend = {x["id"]: x for x in (old.get("_descs") or []) if isinstance(x, dict) and x.get("id")}
            for _, _, _, r in _biz_rooms(data):
                o = before.get(r.get("id"))
                if not r.get("ch") or not o:
                    continue
                orig = dpend[r["id"]]["old"] if r["id"] in dpend else str(o.get("desc", "") or "")
                new = str(r.get("desc", "") or "").strip()
                if GUIDE_PULL_RE.search(new) or "불러오는 중" in str(r.get("autoStatus", "")):
                    dpend.pop(r["id"], None)
                    continue
                if new != orig.strip():
                    dpend[r["id"]] = {"id": r["id"], "ch": r["ch"], "name": r.get("name", ""), "old": orig, "new": new}
                else:
                    dpend.pop(r["id"], None)
            data["_descs"] = list(dpend.values())
        write_atomic(BIZ_FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    for rid in pulls:
        threading.Thread(target=_guide_pull, args=(rid,), daemon=True).start()
    try:
        business_sync_panels(data)
    except Exception as e:
        print("사옥 팀 화면 맞추기 오류:", e)


def _guide_pull(rid):
    """그 방 Aside에게 지침을 그대로 받아서 업무설명 칸에 넣음 (지침 파일은 안 바꿈)"""
    import slack_bridge

    def finish(desc, status):
        with BIZ_LOCK:
            data = _load(BIZ_FILE, {}) or {}
            for _, _, _, r in _biz_rooms(data):
                if r.get("id") == rid:
                    r["desc"] = r.get("_pullPrev", "") if desc is None else desc
                    r["autoStatus"] = status + " " + time.strftime("%H:%M")
                    r["_pulledAt"] = time.time()
                    for k in ("orig", "_pullAt", "_pullPrev"):
                        r.pop(k, None)
            data["_descs"] = [x for x in data.get("_descs") or [] if x.get("id") != rid]
            write_atomic(BIZ_FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    try:
        data = _load(BIZ_FILE, {}) or {}
        r = next((r for _, _, _, r in _biz_rooms(data) if r.get("id") == rid), None)
        key = next((k for k, v in slack_bridge.rooms().items() if r and v.get("name") == r.get("ch")), None)
        if not key:
            return finish(None, "지침 못 불러옴(방 연결 없음)")
        g, tt = key.split("|", 1)
        ts = slack_bridge.send(g, tt, "[지침 불러오기 · 사업시스템] 회장님이 사옥 사업시스템의 이 방 '업무설명' 칸에 기존 지침을 그대로 옮겨 달라고 하셨어요.\n"
                               "① 이 방 지침 파일 내용을 고치거나 줄이지 말고, 다른 말 없이 아래 형식으로만 답해 주세요.\n<<<지침\n(지침 내용 그대로)\n지침>>>\n"
                               "② 이 방 지침 파일이 없으면 <<<지침\n없음\n지침>>> 로만 답해 주세요.\n③ 지침 파일은 바꾸지 말고, 다른 작업은 하지 마세요.")
        end = time.time() + 900
        while time.time() < end:
            a = slack_bridge.AST.get((g, tt))
            if not a or a.get("ts") != ts or a.get("phase") == "done":
                break
            time.sleep(3)
        a = slack_bridge.AST.get((g, tt)) or {}
        time.sleep(2)
        sr = slack_bridge.rooms()[key]
        msgs = slack_bridge._client(sr["ws"]).conversations_replies(channel=sr["channel"], ts=a.get("root") or ts, limit=200)["messages"]
        text = "\n".join(slack_bridge._dict(sr["ws"], m)["text"] for m in msgs if m.get("bot_id") and float(m["ts"]) > float(ts))
        m = re.search(r"<<<\s*지침\s*(.*?)\s*지침\s*>>>", text, re.S)
        body = (m.group(1) if m else "\n".join(x for x in text.splitlines() if "Worked for" not in x)).strip()
        if not body:
            return finish(None, "지침 못 불러옴(답 없음 · 다시 써 보세요)")
        if body == "없음":
            return finish(None, "지침 파일 없음")
        finish(body, "지침 불러옴")
    except Exception as e:
        print("지침 불러오기 오류:", e)
        finish(None, "지침 못 불러옴")


def business_sync_panels(data):
    """사업시스템 설계 → 사옥 팀 화면(team_panels.json): 세부팀 = 칸(순서 그대로), 업무지시 = 칸 안의 대화창(순서·이름 그대로)
    - 세일즈팀은 카카오 화면이 따로 있어서 그대로 둠, 운영 슬랙 방 4개·카카오 칸 방은 이미 다른 곳에 보여서 빼고 넣음
    - 사업시스템에 없는 칸 · 꾸밈 글자는 남기지 않음 (사업시스템과 똑같이)"""
    import slack_bridge
    tp_path = os.path.join(HERE, "team_panels.json")
    tp = _load(tp_path, {"teams": {}})
    srooms = slack_bridge.rooms()
    chan2key = {v.get("name"): k for k, v in srooms.items()}
    excl = set()
    for s in (_load(os.path.join(HERE, "kakao.json"), {}).get("slots") or []):
        r = slack_bridge.room(s.get("group", ""), s.get("topic", ""))
        if r:
            excl.add(r["name"])
    for t in ("시스템 운영관리", "시스템 요청", "오늘의 사업", "슬랙 채팅방 세팅"):
        r = slack_bridge.room("집자동화", t)
        if r:
            excl.add(r["name"])
    teams = tp.setdefault("teams", {})
    for d in data.get("depts", []):
        for t in d.get("teams", []):
            tid = BIZ_TEAM_ID.get(t.get("name", ""))
            if tid == "sales":
                try:
                    business_sync_kakao(t, chan2key)   # 세일즈 화면도 사업시스템 그대로 (2026-12-01 회장님: "사업시스템 그린대로 해")
                except Exception as e:
                    print("세일즈 화면 맞추기 오류:", e)
                continue
            if not tid:
                continue
            new = []   # 사업시스템과 똑같이 (2026-12-01 회장님 지시): 예전 꾸밈 글자 · 자동 표 칸은 남기지 않음
            for sb in t.get("subs", []):
                nm = str(sb.get("name", "")).strip()
                sec = {"title": nm, "desc": sb.get("desc", "")}
                if sb.get("join"):   # 사업시스템에서 2·3단으로 묶은 세부팀 → 사옥 팀 화면에서도 앞 칸과 한 줄에
                    sec["join"] = True
                cols = []
                for r in sb.get("rooms", []):
                    if r.get("ch"):
                        if r["ch"] in excl:
                            continue
                        key = chan2key.get(r["ch"])
                        if key:
                            g, tt = key.split("|", 1)
                            cols.append({"title": r.get("name") or tt, "sub": g, "room": {"group": g, "topic": tt}})
                    elif str(r.get("name", "")).strip():
                        cols.append({"title": r["name"], "sub": "슬랙방 없음 · [사옥에 적용] 때 만들어요"})
                if not cols and sb.get("rooms") and all(r.get("ch") in excl for r in sb["rooms"]):
                    continue   # 방이 모두 다른 곳(운영 슬랙 방 · 카카오 칸)에 이미 보이는 칸은 빈 칸으로 만들지 않음
                sec["cols"] = cols
                new.append(sec)
            teams[tid] = new
    tp["_from"] = "business"
    tp["_설명"] = "사옥 [설정] → 사업시스템 만들기에서 저장하면 저절로 맞춰지는 팀 화면. 여기를 직접 고치지 말고 사업시스템에서 고치세요."
    if tp != _load(tp_path, {}):
        write_atomic(tp_path, json.dumps(tp, ensure_ascii=False, indent=1) + "\n")
    try:
        business_sync_staff(data)   # 건물 그림 직원 이름표도 같이
    except Exception as e:
        print("직원 이름표 맞추기 오류:", e)


KAKAO_BIZ = ("1인기업", "강사학원", "퍼스널", "사업가")


def business_sync_kakao(team, chan2key):
    """사업시스템 세일즈팀 → 사옥 세일즈 화면(kakao.json): 세부팀 = 칸 묶음(순서 그대로), 업무지시 = 대화창(이름 그대로)
    - 예전 칸 id는 같은 방이면 그대로 써서 화면 상태 유지 · 사업시스템에 없는 칸은 남기지 않음"""
    kp = os.path.join(HERE, "kakao.json")
    cur = _load(kp, {})
    old = {(s.get("group"), s.get("topic")): s.get("id") for s in (cur.get("slots") or [])}
    slots, used = [], set()
    for sb in team.get("subs", []):
        typ = str(sb.get("name", "")).strip()
        if not typ:
            continue
        for r in sb.get("rooms", []):
            key = chan2key.get(r.get("ch") or "")
            if not key:
                continue
            g, tt = key.split("|", 1)
            nm = str(r.get("name") or tt).strip()
            biz = next((b for b in KAKAO_BIZ if nm.startswith(b)), nm)
            sid = old.get((g, tt)) or ("k-" + str(r.get("id") or len(slots)))
            if sid in used:
                sid = sid + "-" + str(len(slots))
            used.add(sid)
            slots.append({"id": sid, "type": typ, "biz": biz, "name": nm, "group": g, "topic": tt})
    if not slots:
        return
    cur["slots"] = slots
    cur["_설명"] = "사옥 세일즈 화면. 사업시스템 만들기 → 세일즈팀에서 저장하면 저절로 맞춰져요(세부팀 = 칸 묶음, 업무지시 = 대화창). 여기를 직접 고치지 마세요."
    if cur != _load(kp, {}):
        write_atomic(kp, json.dumps(cur, ensure_ascii=False, indent=1) + "\n")


def _staff_label(name):
    """건물 그림 이름표용 짧은 이름 (업무명 그대로가 너무 길면 줄임)"""
    n = str(name or "").replace(",", " ").strip()
    for suf in (" 영상제작", " 제작", " 자동화", " 만들기", " 올리기", " 자동 등록", " 연구소"):
        if n.endswith(suf) and len(n) > len(suf) + 1:
            n = n[: -len(suf)]
    return n if len(n) <= 8 else n[:8] + "…"


def business_sync_staff(data):
    """사업시스템 → 사옥 건물 그림 (2026-12-01 회장님 결정: 시안 C '세부팀 모둠')
    - 층(팀)마다 업무지시(채팅방) 1개 = 직원 1명, 세부팀끼리 모여 서고 모둠 위에 세부팀 이름표
    - 회장실은 그대로 · 사업시스템을 저장할 때마다 자동으로 다시 세움"""
    import re as _re
    p = os.path.join(HERE, "config.js")
    src = open(p, encoding="utf-8").read()
    m = _re.search(r"^(.*?window\.OFFICE_CONFIG\s*=\s*)(\{.*\})(\s*;?\s*)$", src, _re.S)
    if not m:
        return
    cfg = json.loads(m.group(2))
    rooms = {r["id"]: r for r in cfg.get("rooms", [])}
    groups = {}
    for d in data.get("depts", []):
        for t in d.get("teams", []):
            tid = BIZ_TEAM_ID.get(t.get("name", ""))
            if tid in rooms:
                groups[tid] = [(str(sb.get("name", "")).strip(), [r for r in sb.get("rooms", []) if str(r.get("name", "")).strip()]) for sb in t.get("subs", [])]
                groups[tid] = [g for g in groups[tid] if g[1]]
    if not groups:
        return
    chair_imgs = {x.get("img") for x in (rooms.get("chair") or {}).get("staff", [])}
    imgs = [f"c{i:02d}" for i in range(1, 27) if f"c{i:02d}" not in chair_imgs]
    k = 0
    for tid, gs in groups.items():
        r = rooms[tid]
        left, top, w, h = r["box"]
        y = next((x.get("y") for x in r.get("staff", []) if x.get("y")), round(top + h - 0.8, 1))
        if not gs:   # 업무지시가 하나도 없는 팀은 팀 이름 1명
            gs = [(r.get("name", ""), [{"id": tid, "name": r.get("name", "")}])]
        n = sum(len(rs) for _, rs in gs)
        gap = 0.9
        unit = (w - 4) / (n + gap * (len(gs) - 1))
        x = left + 2
        st, labs = [], []
        for g, rs in gs:
            gx0 = x
            for rm in rs:
                st.append({"id": str(rm.get("id") or f"s{len(st)}"), "name": _staff_label(rm.get("name")), "img": imgs[k % len(imgs)],
                           "x": round(x + unit / 2, 1), "y": y, "h": 12.5})
                k += 1
                x += unit
            labs.append({"t": g, "x": round((gx0 + x) / 2, 1), "y": round(y - 13.6, 1)})
            x += unit * gap
        r["staff"], r["glabels"] = st, labs
    new = m.group(1) + json.dumps(cfg, ensure_ascii=False, indent=1) + m.group(3)
    if new != src:
        write_atomic(p, new)


def _biz_rooms(data):
    for d in data.get("depts", []):
        for t in d.get("teams", []):
            for sb in t.get("subs", []):
                for r in sb.get("rooms", []):
                    yield d, t, sb, r


# ---------- 방배치 = 사업시스템과 같은 데이터 (2026-12-01 회장님 지시: "방배치도 사업시스템과 똑같이 바로 적용") ----------
def _plan_pc(owner):
    o = str(owner or "")
    if "통합" in o: return "통합"
    if "사무실" in o or "리더" in o: return "사무실"
    if "그룹" in o: return "그룹"
    return "집"


PLAN_PC2OWNER = {"집": "집", "사무실": "사무실", "그룹": "그룹자동화", "통합": "통합"}
PLAN_GRP2PC = {"집자동화": "집", "Aside 업무": "집", "리더": "사무실", "그룹 자동화": "그룹"}


def plan_from_business():
    """사업시스템 → 방배치 화면 모양 (부 › 팀 › 칸=세부팀 › 방=업무지시) + 아직 어느 업무에도 안 묶인 슬랙방"""
    import slack_bridge
    data = _load(BIZ_FILE, {}) or {}
    old = _load(os.path.join(HERE, "room_plan.json"), {}) or {}
    oldby = {}   # 예전 배치표의 예비 PC · 메모 (채널 이름 기준으로 이어받음)
    for t in old.get("teams", []):
        for s in t.get("sections", []):
            for r in s.get("rooms", []):
                if r.get("channel"): oldby[r["channel"]] = r
    for r in old.get("unplaced", []):
        if r.get("channel"): oldby.setdefault(r["channel"], r)
    used, depts, teams = set(), [], []
    for di, d in enumerate(data.get("depts", [])):
        tids = []
        for ti, t in enumerate(d.get("teams", [])):
            secs = []
            for si, sb in enumerate(t.get("subs", [])):
                rooms = []
                for r in sb.get("rooms", []):
                    ch = r.get("ch") or ""
                    if ch: used.add(ch)
                    o = oldby.get(ch, {})
                    rooms.append({"id": r.get("id"), "name": r.get("name", ""), "channel": ch or r.get("slackName") or "",
                                  "pc": _plan_pc(r.get("owner")), "backup": r.get("backup", o.get("backup", "")),
                                  "status": "없애기" if r.get("del") else ("있음" if ch else "새로 만들기"), "note": r.get("note", o.get("note", ""))})
                secs.append({"sid": f"{di}.{ti}.{si}", "title": sb.get("name", ""), "desc": sb.get("desc", ""), "rooms": rooms})
            tid = f"{di}.{ti}"
            teams.append({"id": tid, "name": t.get("name", ""), "sections": secs})
            tids.append(tid)
        depts.append({"cls": d.get("kind", ""), "name": d.get("name", ""), "desc": d.get("desc", ""), "tids": tids})
    unplaced = []
    for k, x in slack_bridge.rooms().items():
        if x.get("name") in used: continue
        g, tp = k.split("|", 1)
        o = oldby.get(x.get("name"), {})
        unplaced.append({"name": tp, "channel": x.get("name"), "pc": PLAN_GRP2PC.get(g, "집"), "backup": o.get("backup", ""), "status": "있음", "note": o.get("note", "")})
    return {"_from": "business", "updatedAt": data.get("updatedAt"), "depts": depts, "teams": teams, "unplaced": unplaced}


def plan_to_business(plan):
    """방배치에서 고친 것 → 사업시스템에 바로 저장 (이름 · 칸 옮기기 · 담당 PC · 예비 PC · 메모 · 칸 추가/이름/삭제 · 새 방)"""
    data = _load(BIZ_FILE, {}) or {}
    byid = {r.get("id"): r for _, _, _, r in _biz_rooms(data) if r.get("id")}
    subs = {f"{di}.{ti}.{si}": sb for di, d in enumerate(data.get("depts", [])) for ti, t in enumerate(d.get("teams", [])) for si, sb in enumerate(t.get("subs", []))}
    teams = {f"{di}.{ti}": t for di, d in enumerate(data.get("depts", [])) for ti, t in enumerate(d.get("teams", []))}
    for pt in plan.get("teams", []):
        t = teams.get(pt.get("id"))
        if t is None: continue
        new_subs = []
        for sec in pt.get("sections", []):
            sb = subs.get(sec.get("sid"))
            sb = dict(sb) if sb else {"id": "p" + secrets.token_hex(4), "name": "", "desc": "", "perAff": False, "rooms": []}
            sb["name"] = str(sec.get("title", sb.get("name", ""))).strip()
            rooms = []
            for pr in sec.get("rooms", []):
                r = byid.get(pr.get("id")) if pr.get("id") else None
                if r is None:
                    r = {"id": "p" + secrets.token_hex(4), "name": "", "desc": ""}
                    if pr.get("channel") and pr.get("status") == "있음":   # 배치 안 된 슬랙방을 칸에 넣음 → 그 방에 연결
                        r["ch"] = pr["channel"]
                r["name"] = str(pr.get("name") or r.get("name", "")).strip()
                r["owner"] = PLAN_PC2OWNER.get(pr.get("pc"), r.get("owner") or "집")
                for k in ("backup", "note"):
                    if pr.get(k): r[k] = pr[k]
                    else: r.pop(k, None)
                if pr.get("status") == "없애기": r["del"] = True
                else: r.pop("del", None)
                rooms.append(r)
            sb["rooms"] = rooms
            new_subs.append(sb)
        t["subs"] = new_subs
    business_save(data, from_page=True)
    return plan_from_business()


def business_reconcile():
    """요청한 업무 중 슬랙방이 생긴 것 → 업무에 채널을 채우고 '연결됨', 사옥 팀 화면 칸에 방을 붙임"""
    data = _load(BIZ_FILE, None)
    if not data:
        return None
    import slack_bridge
    changed, panels_changed = False, False
    tp_path = os.path.join(HERE, "team_panels.json")
    tp = _load(tp_path, {"teams": {}})
    for d, t, sb, r in _biz_rooms(data):
        if r.get("ch") or "요청" not in str(r.get("autoStatus", "")):   # 체크박스 없어짐(12-01) → 요청한 새 방이면 연결
            continue
        pc = biz_pc(r.get("owner"))
        g = BIZ_PC_GROUP[pc]
        rm = slack_bridge.room(g, r.get("name", ""))
        if not rm:
            continue
        r["ch"], r["autoStatus"] = rm["name"], "연결됨 " + time.strftime("%m-%d %H:%M")
        r.pop("slackName", None)
        changed = True
        tid = BIZ_TEAM_ID.get(t.get("name", ""))
        secs = (tp.get("teams") or {}).get(tid) if tid else None
        if secs is not None:
            sec = next((s for s in secs if str(s.get("title", "")).split(" ")[0] == str(sb.get("name", "")).split(" ")[0]), None)
            if not sec:
                sec = {"title": sb.get("name", ""), "desc": sb.get("desc", ""), "cols": []}
                secs.append(sec)
            cols = sec.get("cols") if isinstance(sec.get("cols"), list) else []
            if not any((c.get("room") or {}).get("topic") == r["name"] for c in cols if isinstance(c, dict)):
                cols.append({"title": r["name"], "sub": g, "room": {"group": g, "topic": r["name"]}})
                sec["cols"] = cols
                panels_changed = True
    if panels_changed:
        write_atomic(tp_path, json.dumps(tp, ensure_ascii=False, indent=1) + "\n")
    if changed:
        business_save(data)
    return data


def business_apply(only_id=None):
    """슬랙방이 아직 없는 업무(새 방, 체크 없어도) → 담당 PC '채팅방 세팅' 방에 개설·연결 요청"""
    import slack_bridge
    data = _load(BIZ_FILE, None)
    if not data:
        raise ValueError("저장된 사업시스템이 없어요")
    sent, errors = [], []
    # 0) 슬랙방 하나에 업무지시가 둘 이상 묶여 있으면 그 방은 건너뜀 (2026-12-01 사고: 한쪽 이름 · 설명이 다른 쪽 방을 덮어씀)
    from collections import Counter
    dup = {c for c, n in Counter(r.get("ch") for _, _, _, r in _biz_rooms(data) if r.get("ch")).items() if n > 1}
    for c in sorted(dup):
        nm = [r.get("name") for _, _, _, r in _biz_rooms(data) if r.get("ch") == c]
        errors.append(f"#{c} 슬랙방에 업무지시 {len(nm)}개({', '.join(nm)})가 같이 묶여 있어서 건너뛰었어요 — 하나만 이 방으로 두고 나머지는 새 방으로 해 주세요")
    # 1) 업무명이 바뀐 기존 방 → 슬랙 채널 이름 · 사옥 표시 · Aside 채팅 이름 · 지침 기록까지 바꿈
    for rn in list(data.get("_renames") or []):
        if only_id and rn.get("id") != only_id:
            continue
        if rn.get("ch") in dup:
            continue
        sr = slack_bridge.load_rooms()
        key = next((k for k, v in sr["rooms"].items() if v.get("name") == rn.get("ch")), None)
        if not key:
            errors.append(f"'{rn.get('old')}' 방을 사옥 연결에서 못 찾았어요")
            continue
        ent = sr["rooms"][key]
        g, tt = key.split("|", 1)
        newch = slack_bridge.plain_name(rn["new"])   # 업무명 그대로 (앞에 아무것도 안 붙임)
        if newch != ent["name"] and any(v.get("name") == newch for v in sr["rooms"].values()):
            errors.append(f"'{rn['new']}' 이름의 슬랙방이 이미 있어서 업무명을 조금 다르게 해 주세요")
            continue
        if newch and newch != ent["name"]:
            try:
                slack_bridge._client(ent["ws"]).conversations_rename(channel=ent["channel"], name=newch)
                ent["name"] = newch
            except Exception as e:
                errors.append(f"슬랙 채널 이름은 그대로 둠({rn['old']}): {str(e)[:80]}")
        ent["title"] = rn["new"]
        with slack_bridge.ROOMS_LOCK:   # 최신 목록에 이 방 이름만 반영
            cur = slack_bridge.load_rooms()
            cur["rooms"][key] = ent
            slack_bridge.save_rooms(cur)
        for _, _, _, r in _biz_rooms(data):
            if r.get("id") == rn["id"]:
                r["ch"], r["autoStatus"] = ent["name"], "이름 바꿈 " + time.strftime("%m-%d %H:%M")
                r.pop("orig", None)   # 적용됐으니 지금 이름이 새 '원래 방'
        try:
            slack_bridge.send(g, tt, f"[이름 변경 · 사업시스템] 이 방 업무명이 '{rn['old']}' → '{rn['new']}'(으)로 바뀌었어요.\n"
                              f"① 이 방 Aside 채팅 이름을 '{rn['new']}'(으)로 바꿔 주세요 (업무명 그대로 · 앞뒤에 아무것도 붙이지 않기)\n"
                              f"② 이 방 지침 파일 안과 MEMORY · AGENTS 기록의 방 이름 · 채널 이름을 '{rn['new']}' / #{ent['name']}(으)로 고쳐 주세요 (지침 파일 이름은 그대로 둬도 돼요)\n"
                              f"③ 끝나면 한 줄로 보고해 주세요. 다른 작업은 하지 마세요.")
            sent.append(f"이름 변경 '{rn['old']}' → '{rn['new']}' (#{ent['name']}, Aside에 반영 요청)")
        except Exception as e:
            errors.append(f"Aside에 이름 변경을 못 알렸어요({rn['new']}): {e}")
        data["_renames"] = [x for x in data.get("_renames") or [] if x.get("id") != rn["id"]]
    # 1-2) 업무설명이 바뀐 기존 방 → 그 방 Aside에게 지침 '이 방의 역할'을 새 업무설명으로 넣거나 고치게 함 (기존 상세 지침은 그대로)
    sr_all = slack_bridge.rooms()
    for dc in list(data.get("_descs") or []):
        if only_id and dc.get("id") != only_id:
            continue
        cur = next((r for _, _, _, r in _biz_rooms(data) if r.get("id") == dc["id"]), None)
        if (cur or {}).get("ch", dc.get("ch")) in dup:
            continue
        key = next((k for k, v in sr_all.items() if v.get("name") == (cur or {}).get("ch", dc.get("ch"))), None)
        if not key:
            errors.append(f"'{dc.get('name')}' 방을 사옥 연결에서 못 찾았어요")
            continue
        g, tt = key.split("|", 1)
        new = dc.get("new") or "(업무설명 비움)"
        try:
            slack_bridge.send(g, tt, f"[업무설명 변경 · 사업시스템] 회장님이 이 방의 업무설명(역할)을 바꿨어요.\n"
                              f"새 업무설명: {new}\n"
                              f"① 이 방 지침 파일 맨 위에 '이 방의 역할' 칸을 위 업무설명 그대로 넣거나 고쳐 주세요 (칸이 없으면 새로 만들기)\n"
                              f"② 그 아래 기존 상세 지침(노션 기준 · 절차 등)은 지우거나 바꾸지 말고 그대로 두세요. 새 역할과 부딪히는 부분이 있으면 고치지 말고 회장님께 여쭤보기\n"
                              f"③ 앞으로 이 방 일은 새 역할 기준으로 하기 · 끝나면 바뀐 '이 방의 역할'을 한 줄로 보고. 다른 작업은 하지 마세요.")
            sent.append(f"업무설명 변경 '{dc.get('name')}' → 그 방 Aside 지침에 반영 요청")
            if cur:
                cur["autoStatus"] = "설명 반영 요청 " + time.strftime("%m-%d %H:%M")
                cur.pop("orig", None)
        except Exception as e:
            errors.append(f"'{dc.get('name')}' 업무설명을 Aside에 못 알렸어요: {e}")
            continue
        data["_descs"] = [x for x in data.get("_descs") or [] if x.get("id") != dc["id"]]
    # 2) ⚙ 자동화 세팅 — 슬랙방이 아직 없는 업무 → 담당 PC '채팅방 세팅' 방에 개설 · 연결 요청
    for d, t, sb, r in _biz_rooms(data):
        if only_id and r.get("id") != only_id:
            continue
        # 체크 없이도: 슬랙방이 없는 업무 = 새 방 → 자동 세팅 (기존 방은 위 1) · 1-2)에서 바뀐 것만 반영)
        if r.get("ch") or "요청" in str(r.get("autoStatus", "")) or "연결" in str(r.get("autoStatus", "")):
            continue
        name = str(r.get("name", "")).strip()
        if not name:
            continue   # 업무명을 아직 안 적은 빈 줄은 건너뜀
        pc = biz_pc(r.get("owner"))
        sg, stp = BIZ_SETTING_ROOM[pc]
        affs = [a.get("name") for a in data.get("affiliates", [])] if sb.get("perAff") else [None]
        taken = {x.get("name") for x in slack_bridge.rooms().values()}
        for aff in affs:
            title = f"{name} {aff}" if aff else name
            chn = slack_bridge.plain_name(title)
            if chn in taken:   # 슬랙은 같은 이름 채널을 둘 못 만듦 → 이 경우만 세부팀 이름을 붙임
                chn = slack_bridge.plain_name(f"{title} {sb.get('name', '')}")
                r["slackName"] = chn
            text = (f"/new [자동화 세팅 · 사업시스템] '{title}' 방 만들어줘\n"
                    f"소속: {d.get('name','')} › {t.get('name','')} › {sb.get('name','')}" + (f" (계열사 {aff})" if aff else "") + "\n"
                    f"업무설명(이 방 지침으로 넣기): {r.get('desc') or '(업무설명 없음 — 회장님께 확인)'}\n"
                    f"담당: {r.get('owner') or pc + ' PC'}\n"
                    f"할 일: ① 슬랙방 개설(그룹 {BIZ_PC_GROUP[pc]}, 방 이름 '{title}' — 슬랙 채널 이름은 #{chn}{' — 같은 이름 채널이 이미 있어서 세부팀 이름을 붙임, 방 만들기는 title만 보내면 사옥이 알아서 이 이름으로 만듦' if chn != slack_bridge.plain_name(title) else ' (업무명 그대로)'}) ② Aside 새 채팅 이름도 업무명 그대로 '{title}' (앞뒤에 💬·(슬랙) 같은 것 붙이지 않기) ③ 위 업무설명으로 방 지침 파일 만들어 연결 ④ 연결 확인 후 결과를 이 스레드에 보고")
            try:
                slack_bridge.send(sg, stp, text)
                sent.append(f"{title} → {pc} PC 채팅방 세팅 방")
            except Exception as e:
                errors.append(f"{title}: {e}")
        if sent and sent[-1].startswith(name):
            r["autoStatus"] = "요청됨 " + time.strftime("%m-%d %H:%M")
    business_save(data)
    return sent, errors


EDIT_PIN_FILE = os.path.join(PRIV, "edit_pin.json")
EDIT_SESS_FILE = os.path.join(PRIV, "edit_sessions.json")
EDIT_LOCK = {"fails": 0, "until": 0}
# 비밀번호는 업무판 '운영 중' 칸이 바뀔 때만 (아래 /api/work 에서 확인). 보내기·카카오·계획·오늘 할 것은 그냥 됨


def set_edit_pin():
    os.makedirs(PRIV, exist_ok=True)
    print("오피스에서 추가·삭제·보내기를 할 때 넣을 비밀번호를 정하세요 (4자리 이상, 글자·숫자 모두 가능).")
    print("입력하는 글자가 화면에 그대로 보여요. 옆에 다른 사람이 없을 때 넣어 주세요.")
    while True:
        p1 = input("비밀번호: ").strip()
        if len(p1) < 4:
            print("  → 4자리 이상으로 정해 주세요.")
            continue
        ok = input(f"  '{p1}' 로 정할까요? (맞으면 y, 다시 정하려면 n): ").strip().lower()
        if ok not in ("y", "yes", "ㅛ", "네", "응"):
            continue
        break
    print("\n" * 40)  # 정한 비밀번호가 창에 남지 않게 밀어냄
    salt = secrets.token_hex(16)
    with open(EDIT_PIN_FILE, "w", encoding="utf-8") as f:
        json.dump({"salt": salt, "hash": _hash_pin(p1, salt)}, f)
    with open(EDIT_SESS_FILE, "w", encoding="utf-8") as f:
        json.dump([], f)  # 비밀번호를 바꾸면 모든 기기에서 다시 넣어야 함
    print("저장했어요. 오피스 서버를 다시 켜면 적용돼요 (다시_세팅.bat).")


# ---------- 기기별 화면 설정 (글씨 크기 등) : 집·사무실 서버가 마이박스의 같은 파일을 씀 ----------
SETTINGS_FILE = os.path.join(HERE, "device_settings.json")
SETTINGS_LOCK = threading.Lock()
import socket
PC_NAME = socket.gethostname()


# ---------- SJ-046 (12-03 회장님 "글쓴이 구별"): 사옥에서 보낸 글마다 보낸 기기 → 회장님/대표 기록 (화면 표시 전용 · 나가는 글 내용은 그대로) ----------
SENDBY_ON = True
SENDBY_FILE = os.path.join(HERE, "sent_by.json")         # 보낸 글 id → 글쓴이 (집·사무실 사옥이 같은 파일을 씀)
SENDBY_RULES = os.path.join(HERE, "글쓴이_기기.json")     # 기기 → 글쓴이 규칙 (고치면 바로 적용)
SENDBY_LOCK = threading.Lock()
SENDBY_DEFAULT = {"기본": "대표", "모델": {}, "주소": {}, "PC": {}}   # 복제본: 글쓴이 기본값 = 대표


def sendby_rules():
    if not os.path.exists(SENDBY_RULES):
        try:
            write_atomic(SENDBY_RULES, json.dumps(SENDBY_DEFAULT, ensure_ascii=False, indent=1) + "\n")
        except Exception:
            pass
    r = _load(SENDBY_RULES, SENDBY_DEFAULT)
    return r if isinstance(r, dict) else SENDBY_DEFAULT


def sendby_label(ip, pc, model, ua):
    """보낸 기기 → (글쓴이, 기기 설명). 모델명 → Tailscale 주소 → PC 이름 → 기본(대표)"""
    r = sendby_rules()
    mods = r.get("모델") or {}
    cand = [m for m in (str(model or "").strip(), *re.findall(r"\b(SM-[A-Z0-9]+)", str(ua or ""))) if m]
    for m in cand:
        for pre, who in mods.items():
            if m.upper().startswith(str(pre).upper()):
                return who, "모델 " + m
    if pc:
        who = (r.get("PC") or {}).get(pc)
        if who:
            return who, "PC " + pc
    if ip:
        who = (r.get("주소") or {}).get(ip)
        if who:
            return who, "주소 " + ip
    return r.get("기본") or "대표", "모름 " + (ip or pc or "") + (" " + cand[0] if cand else "")


def sendby_save(mid, who, how):
    if mid is None or str(mid) in ("", "test"):
        return
    with SENDBY_LOCK:
        cur = _load(SENDBY_FILE, {})
        if not isinstance(cur, dict):
            cur = {}
        cur[str(mid)] = {"who": who, "how": how, "at": int(time.time())}
        if len(cur) > 5000:   # 오래된 것부터 정리
            for k in sorted(cur, key=lambda k: cur[k].get("at", 0))[:len(cur) - 5000]:
                cur.pop(k, None)
        write_atomic(SENDBY_FILE, json.dumps(cur, ensure_ascii=False) + "\n")


# ===== SJ-137 (12-06 회장님 「받아 두고 추가된 것만」): /api/sent-by?since=숫자 → 그 뒤 새로 생긴 줄만 + now. since 없으면 원래대로 통째. 되돌리기: SENTBY137_ON = False
SENTBY137_ON = True


# ---------- 12-02 회장님: 채팅방 단축 버튼(톱니바퀴로 만들기·삭제·편집) — 모든 기기 공통 ----------
ROOMCMDS_FILE = os.path.join(HERE, "room_cmds.json")


def roomcmds_save(rid, cmds):
    rid = str(rid or "").strip()
    if not rid or len(rid) > 80:
        raise ValueError("방 이름이 맞지 않아요")
    clean = None
    if cmds is not None:
        if not isinstance(cmds, list) or len(cmds) > 20:
            raise ValueError("버튼은 20개까지예요")
        clean = []
        for c in cmds:
            if not isinstance(c, (list, tuple)) or len(c) < 2:
                raise ValueError("버튼 형식이 맞지 않아요")
            lab, txt = str(c[0]).strip()[:20], str(c[1]).strip()[:500]
            if lab and txt:
                clean.append([lab, txt])
    with SETTINGS_LOCK:
        cur = _load(ROOMCMDS_FILE, {}) or {}
        if clean is None:
            cur.pop(rid, None)   # 원래대로
        else:
            cur[rid] = clean
        write_atomic(ROOMCMDS_FILE, json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
        return cur


def settings_all():
    return _load(SETTINGS_FILE, {}) or {}


def settings_save(dev, vals):
    with SETTINGS_LOCK:
        cur = settings_all()
        d = cur.get(dev) or {}
        for k, v in vals.items():
            if isinstance(k, str) and len(k) <= 40 and isinstance(v, (str, int, float, bool)) and len(str(v)) <= 2000:
                d[k] = v
        d["_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        cur[dev] = d
        write_atomic(SETTINGS_FILE, json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
        return d


# SJ-069 (12-03 회장님 "설정 톱니바퀴에 세부메뉴 내가 직접 바꿀 수 있는 거 … 모든 폰 1, 2에 적용"): 세부메뉴 설정 (모든 폰 공통)
#   메뉴·세부 탭·방 버튼의 숨기기(h)·짧은 이름(n)·순서(o) — 화면(⚙ 창)이 /api/menucfg 로 읽고 저장 · 되돌리기: MENUCFG_ON = False
MENUCFG_ON = True
MENUCFG_FILE = os.path.join(HERE, "menu_cfg.json")
MENUCFG_LOCK = threading.Lock()


def menucfg_get():
    d = _load(MENUCFG_FILE, {}) or {}
    return {"cfg": d.get("cfg") if isinstance(d.get("cfg"), dict) else {}, "rev": int(d.get("rev") or 0), "at": d.get("at") or ""}


def menucfg_clean(cfg):
    if not isinstance(cfg, dict) or len(cfg) > 300:
        raise ValueError("설정 형식이 맞지 않아요")
    out = {}
    for sc, v in cfg.items():
        if not isinstance(sc, str) or not (sc == "top" or sc.startswith("sub:") or sc.startswith("room:")) or len(sc) > 80 or not isinstance(v, dict):
            continue
        h = [str(k)[:80] for k in (v.get("h") or []) if isinstance(k, (str, int))][:60]
        o = [str(k)[:80] for k in (v.get("o") or []) if isinstance(k, (str, int))][:60]
        n = {str(k)[:80]: str(t).strip()[:20] for k, t in (v.get("n") or {}).items() if isinstance(t, (str, int)) and str(t).strip()} if isinstance(v.get("n"), dict) else {}
        if len(n) > 60:
            n = dict(list(n.items())[:60])
        if h or o or n:
            out[sc] = {"h": h, "o": o, "n": n}
    return out


def menucfg_save(cfg):
    clean = menucfg_clean(cfg)
    with MENUCFG_LOCK:
        cur = menucfg_get()
        d = {"cfg": clean, "rev": cur["rev"] + 1, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        write_atomic(MENUCFG_FILE, json.dumps(d, ensure_ascii=False, indent=1) + "\n")
        return d


def edit_pin_ok(pin):
    conf = _load(EDIT_PIN_FILE, None)
    return bool(conf) and hmac.compare_digest(_hash_pin(pin, conf["salt"]), conf["hash"])


def pin_ok(pin):
    conf = _load(PIN_FILE, None)
    return bool(conf) and hmac.compare_digest(_hash_pin(pin, conf["salt"]), conf["hash"])


def sess_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


SLACK_SETUP_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>슬랙 연결</title><style>body{font-family:sans-serif;max-width:520px;margin:24px auto;padding:0 16px;background:#F6F3EE;color:#2B2622}
h2{margin:0 0 6px}p{color:#6B625A;font-size:15px;line-height:1.6}label{display:block;font-weight:700;margin:16px 0 6px}
select,input{width:100%;box-sizing:border-box;font-size:16px;padding:12px;border:1px solid #CFC6BA;border-radius:10px;background:#fff}
button{margin-top:20px;width:100%;padding:14px;font-size:17px;font-weight:700;border:0;border-radius:12px;background:#2B2622;color:#fff}
#r{margin-top:14px;font-weight:700}</style></head><body>
<h2>사옥 ↔ 슬랙 연결</h2>
<p>슬랙 앱 페이지(api.slack.com/apps → 사옥)에서 복사한 토큰 두 개를 붙여 넣으세요. 토큰은 이 PC에만 저장되고 화면에 다시 보이지 않아요.</p>
<label>워크스페이스</label><select id="ws"><option value="열정그룹">우리 슬랙</option></select>
<label>User OAuth Token (xoxp-…) · Install App 메뉴</label><input id="u" type="password" autocomplete="off">
<label>앱 연결 토큰 (xapp-…) · Basic Information › App-Level Tokens › office-socket</label><input id="a" type="password" autocomplete="off">
<button onclick="go()">연결하기</button><div id="r"></div>
<script>async function go(){const r=document.getElementById('r');r.textContent='확인 중…';
try{const res=await fetch('/api/slack-setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ws:ws.value,user_token:u.value,app_token:a.value})});
const j=await res.json();if(j.ok){r.textContent='✅ '+(j.team||'');u.value='';a.value='';}else r.textContent='❌ '+j.error;}catch(e){r.textContent='❌ '+e;}}</script>
<p>한 칸만 붙여 넣고 [연결하기]를 눌러도 저장돼요. 나머지 한 칸은 나중에 따로 넣으면 돼요.</p></body></html>"""

LOGIN_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>사옥</title><style>body{margin:0;font-family:"Malgun Gothic",system-ui,sans-serif;background:#f6f4f0;display:flex;min-height:100vh;align-items:center;justify-content:center}
form{background:#fff;border:1px solid #e6e1d8;border-radius:16px;padding:28px 24px;width:min(340px,90vw);text-align:center}
h1{font-size:20px;margin:0 0 6px}p{color:#7a746a;font-size:13px;margin:0 0 18px}
input{font-size:22px;letter-spacing:6px;text-align:center;width:100%;box-sizing:border-box;padding:10px;border:1px solid #e6e1d8;border-radius:10px}
button{margin-top:14px;width:100%;font-size:16px;padding:11px;border:0;border-radius:10px;background:#2c2a26;color:#fff}.e{color:#b23b2b;font-size:13px;margin-top:10px}</style></head>
<body><form method="post" action="/login"><h1>사옥</h1><p>PIN을 넣어 주세요</p>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus required>
<button>열기</button>__ERR__</form></body></html>"""


# ===== SJ-129 (12-06 회장님 「운영 - 세일즈 현황 세부메뉴만들어」 · 「카톡방 4개 방에서 현황 정보 받아서 현황 게시판에 잘 기록해」 · 카톡자동화 세팅 방 전달)
#   세일즈 현황 = 읽기만: 슬랙 카톡방 4개(1인기업·퍼스널·강사·사업가)에 각 PC가 올리는 「📊 현황 | …」 한 줄 + 이 PC 세일즈 현황판(8781 /api/summary)
#   4팀은 따로 기록: sales_status_log.json → 팀마다 날짜별 마지막 줄(30일) · 10분마다 + 화면이 물을 때 새로 읽음 (슬랙 연결 맡은 PC만 기록)
#   카톡·슬랙에 아무것도 안 보냄 · 되돌리기: SALES129_ON = False (주소 꺼짐, 다른 기능 그대로)
SALES129_ON = False   # 복제본: 카톡 전용 끔
SALES129_FILE = os.path.join(HERE, "sales_status_log.json")
SALES129_ROOMS = [("1인기업", "리더", "1인기업 카톡 채널 자동화"), ("퍼스널", "집자동화", "퍼스널 카톡"), ("강사", "집자동화", "강사학원 카톡"), ("사업가", "집자동화", "사업가 카톡")]
SALES129_SUMMARY = "http://127.0.0.1:8781/api/summary"
SALES129_LOCK = threading.Lock()
SALES129_KEYS = [("모드", "모드"), ("명단", "명단"), ("세일즈", "세일즈"), ("보냄", "보냄"), ("지속", "지속"), ("답장필요", "답장필요")]


def sales129_parse(text):
    """「📊 현황 | 2026-12-06 14:00 | 1인기업 | 모드 B(추천 B) | 명단 14 | 세일즈 1·2·3·4·5 | 보냄 41 · 실패 0 | 지속 5/20 (대상 70) | 답장필요 28」 → 칸별 값"""
    t = str(text or "").strip()
    if not t.startswith("📊 현황"):
        return None
    ps = [p.strip() for p in t.split("|")]
    o = {"시각": ps[1] if len(ps) > 1 else "", "팀": ps[2] if len(ps) > 2 else ""}
    for p in ps[3:]:
        for k, pre in SALES129_KEYS:
            if p.replace(" ", "").startswith(pre) and k not in o:
                o[k] = p[len(pre):].strip() if p.startswith(pre) else p
                break
    o["원문"] = t[:400]
    return o


def sales129_collect(save=True):
    import slack_bridge
    from datetime import datetime
    now = time.time()
    teams = {}
    for team, g, tp in SALES129_ROOMS:
        cur = {"팀": team, "방": tp, "연결": False, "최근": None, "늦음": True}
        try:
            if slack_bridge.has_room(g, tp):
                cur["연결"] = True
                msgs = slack_bridge.history(g, tp, 100) or []
                today = time.strftime("%Y-%m-%d")   # SJ-132: 오늘 온 「📊 현황」 줄 전부(보고 점·모드 바뀜 표시용)
                cur["오늘"] = []
                for m in reversed(msgs):
                    p = sales129_parse(m.get("text") if isinstance(m, dict) else "")
                    if p:
                        p["받은때"] = m.get("at")
                        if cur["최근"] is None:
                            cur["최근"] = p
                        if str(p.get("시각") or "").startswith(today):
                            cur["오늘"].append({k: p.get(k) for k in ("시각", "모드", "보냄", "답장필요")})
                cur["오늘"].sort(key=lambda x: str(x.get("시각") or ""))
        except Exception as e:
            cur["오류"] = str(e)[:200]
        if cur["최근"]:
            try:
                at = datetime.strptime(cur["최근"]["시각"][:16], "%Y-%m-%d %H:%M").timestamp()
                cur["늦음"] = now - at > 6 * 3600   # 6시간 넘게 새 줄 없음 = 보고 늦음
            except Exception:
                pass
        teams[team] = cur
    pc = None
    try:
        import urllib.request
        with urllib.request.urlopen(SALES129_SUMMARY, timeout=3) as r:
            pc = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        pc = {"ok": False, "error": "현황판(8781)에 연결 안 됨: " + str(e)[:120]}
    with SALES129_LOCK:
        log = _load(SALES129_FILE, {}) or {}
        tl = log.setdefault("teams", {})
        changed = False
        for team, cur in teams.items():
            p = cur.get("최근")
            if not p:
                continue
            day = (p.get("시각") or "")[:10] or time.strftime("%Y-%m-%d")
            box = tl.setdefault(team, {})
            if box.get(day, {}).get("원문") != p.get("원문"):
                box[day] = {k: v for k, v in p.items()}
                changed = True
            for d in sorted(box)[:-30]:   # 30일까지만
                del box[d]
                changed = True
        if save and changed:
            try:
                slack_lead = slack_bridge.is_leader()
            except Exception:
                slack_lead = False
            if slack_lead:   # 슬랙 연결 맡은 PC 한 곳만 파일에 씀 (집·사무실 PC 가 같은 파일을 덮지 않게)
                log["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
                tmp = SALES129_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(log, f, ensure_ascii=False, indent=1)
                os.replace(tmp, SALES129_FILE)
    hist = {team: [dict(v, 날짜=d) for d, v in sorted((tl.get(team) or {}).items())[-7:]] for team in teams}
    return {"ok": True, "now": now, "teams": [teams[t] for t, _, _ in SALES129_ROOMS], "pc": pc, "기록7일": hist}


def _sales129_loop():
    time.sleep(90)
    while SALES129_ON:
        try:
            sales129_collect(save=True)
        except Exception as e:
            print("SJ-129 세일즈 현황 기록 오류:", e)
        time.sleep(600)


if SALES129_ON:
    threading.Thread(target=_sales129_loop, daemon=True).start()


# ===== SJ-079 (12-04 회장님 "운영 채팅방에 그림 그거 넣으라고"): 운영 › 운영 「시스템 운영관리」 방 그림 버튼
#   그림 = 어사이드\카톡 세일즈 이미지\<연구소 폴더>\파일 (읽기만) · 작은 그림(썸네일)은 이 PC 전용 폴더에 만들어 둠
#   올리기 = 이 내부 슬랙 방(시스템 운영관리) 한 곳에만 파일 올리기 · 카톡채널·고객 카톡 보내기와 연결 없음 · Aside 부르지 않음
#   되돌리기: IMGBTN79_ON = False (주소 4개가 다 꺼짐, 다른 기능 그대로)
IMGBTN79_ON = True
IMGBTN79_DIR = os.path.normpath(os.path.join(HERE, "..", "카톡 세일즈 이미지"))
IMGBTN79_THUMBS = os.path.join(LOCAL_DATA, "imgbtn79_thumbs")
IMGBTN79_FILE = os.path.join(HERE, "imgbtn79.json")
IMGBTN79_ROOMS = {("집자동화", "시스템 운영관리")}   # 그림을 올릴 수 있는 방 = 이 한 곳
# SJ-083 (12-04 회장님 "카톡패널에 모두 적용해" → "고객에게 실제로 보내게 해" · 그룹 PC 「진행해」): 세일즈 › 카톡채널 4방에도 그림 버튼
#   ➤ = 그 채널 슬랙 방에 그림 1장 + Aside 지시를 올림 → 방 Aside 가 지금 카드 고객에게 카카오비즈니스 사진으로 실제 발송(기존 사진 보내기 절차 그대로)
#   한 번 = 그 방 1곳 · 1장 · 카드 고객 이름이 다르면 Aside 가 안 보냄 · 같은 그림 20초 안 다시 누름 거절 · 카톡방(kt-*)은 봇 연결 후
#   끄기: IMGBTN83_SEND_ON = False (채널 발송만 끔, 운영관리 방 그림 버튼은 그대로)
IMGBTN83_SEND_ON = False   # 복제본
IMGBTN83_CH = {("그룹 자동화", "1인기업 카톡채널 Ver.회장"): "1인기업창업연구소", ("집자동화", "강사학원 카톡채널"): "학원창업운영연구소",
               ("집자동화", "퍼스널 카톡채널"): "퍼스널브랜딩연구소", ("집자동화", "사업가 카톡채널"): "사업가성공연구소"}
IMGBTN83_LAST = {}
IMGBTN79_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4"}
IMGBTN79_MAX = 30_000_000


def imgbtn79_path(f, n):
    f, n = str(f or ""), str(n or "")
    if not f or not n or any(x in f + n for x in ("/", "\\", "..", ":")) or os.path.splitext(n)[1].lower() not in IMGBTN79_EXT:
        raise ValueError("그림 이름이 맞지 않아요")
    p = os.path.join(IMGBTN79_DIR, f, n)
    if not os.path.isfile(p):
        raise ValueError("그림 파일이 없어요")
    return p


def imgbtn79_list():
    out = []
    if os.path.isdir(IMGBTN79_DIR):
        for f in sorted(os.listdir(IMGBTN79_DIR)):
            d = os.path.join(IMGBTN79_DIR, f)
            if not os.path.isdir(d):
                continue
            files = [{"n": n, "s": os.path.getsize(os.path.join(d, n))} for n in sorted(os.listdir(d))
                     if os.path.splitext(n)[1].lower() in IMGBTN79_EXT and os.path.isfile(os.path.join(d, n))]
            out.append({"f": f, "files": files})
    return out


def imgbtn79_thumb(f, n):
    p = imgbtn79_path(f, n)
    if p.lower().endswith(".mp4"):
        return None
    st = os.stat(p)
    import hashlib
    key = hashlib.sha1(f"{f}/{n}/{st.st_size}/{int(st.st_mtime)}".encode("utf-8")).hexdigest()[:20]
    t = os.path.join(IMGBTN79_THUMBS, key + ".jpg")
    if not os.path.isfile(t):
        from PIL import Image
        os.makedirs(IMGBTN79_THUMBS, exist_ok=True)
        with Image.open(p) as im:   # gif = 첫 장면만 (원본 15MB 를 폰으로 안 보냄)
            im.seek(0)
            im = im.convert("RGB")
            im.thumbnail((240, 240))
            tmp = t + ".tmp"
            im.save(tmp, "JPEG", quality=72)
            os.replace(tmp, t)
    with open(t, "rb") as fh:
        return fh.read()


def imgbtn79_save(room, items):
    room = str(room or "").strip()
    if tuple(room.split("|", 1)) not in IMGBTN79_ROOMS and tuple(room.split("|", 1)) not in IMGBTN83_CH:   # SJ-083 채널 4방
        raise ValueError("그림 버튼은 시스템 운영관리 방·카톡채널 4방에만 둘 수 있어요")
    if not isinstance(items, list) or len(items) > 40:
        raise ValueError("그림 버튼은 40개까지예요")
    clean = []
    for x in items:
        x = x if isinstance(x, dict) else {}
        imgbtn79_path(x.get("f"), x.get("n"))
        lab = str(x.get("l") or "").strip()[:20] or os.path.splitext(str(x.get("n")))[0]
        clean.append({"f": str(x["f"]), "n": str(x["n"]), "l": lab})
    with SETTINGS_LOCK:
        cur = _load(IMGBTN79_FILE, {}) or {}
        if clean:
            cur[room] = clean
        else:
            cur.pop(room, None)
        write_atomic(IMGBTN79_FILE, json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
    return cur


def imgbtn79_send(group, topic, f, n, who=None):
    if (str(group), str(topic)) in IMGBTN83_CH:   # SJ-083 카톡채널: Aside 가 지금 카드 고객에게 보냄
        if not IMGBTN83_SEND_ON:
            raise ValueError("카톡채널 그림 보내기가 꺼져 있어요")
        who = " ".join(str(who or "").split())[:30]
        if not who:
            raise ValueError("지금 카드 고객을 못 찾았어요")
        p = imgbtn79_path(f, n)
        if os.path.getsize(p) > IMGBTN79_MAX:
            raise ValueError("파일이 너무 커요(30MB까지)")
        k = (str(group), str(topic), str(f), str(n))
        if time.time() - IMGBTN83_LAST.get(k, 0) < 20:
            raise ValueError("방금 같은 그림을 보냈어요 (20초 뒤 다시)")
        IMGBTN83_LAST[k] = time.time()
        import slack_bridge
        if not slack_bridge.has_room(str(group), str(topic)):
            raise ValueError("슬랙 방 연결이 안 돼 있어요")
        with open(p, "rb") as fh:
            b = fh.read()
        text = (f"@Aside [그림 버튼] 지금 카드 고객({who} 대표님)에게 이 사진 1장만 카카오비즈니스 채팅방 사진(첨부)으로 보내 주세요. "
                f"지금 카드 고객이 {who} 대표님이 아니면 보내지 말고 물어봐 주세요. 보내기 전 마지막 말 확인 · 나간 방이면 보내지 말고 알림 · 보낸 뒤 대화 끝 확인 캡처.")
        mid = slack_bridge.send(str(group), str(topic), text, [(n, b)])
        print(f"[그림 버튼 채널] {group} · {topic}: {who} ← {f}/{n} {len(b)//1024}KB")
        return mid
    if (str(group), str(topic)) not in IMGBTN79_ROOMS:
        raise ValueError("그림은 시스템 운영관리 방에만 올릴 수 있어요")
    p = imgbtn79_path(f, n)
    if os.path.getsize(p) > IMGBTN79_MAX:
        raise ValueError("파일이 너무 커요(30MB까지)")
    import slack_bridge
    if not slack_bridge.has_room(str(group), str(topic)):
        raise ValueError("슬랙 방 연결이 안 돼 있어요")
    with open(p, "rb") as fh:
        b = fh.read()
    r = slack_bridge.room(str(group), str(topic))
    cl = slack_bridge._client(r["ws"])
    cl.files_upload_v2(channel=r["channel"], file_uploads=[{"content": b, "filename": n, "title": n}])
    print(f"[그림 버튼 올림] {group} · {topic}: {f}/{n} {len(b)//1024}KB")
    return True
# ===== SJ-079 끝 =====


# ===== SJ-088 (12-04 회장님 "하부 폴더는 다 보이게 해줘야지 … 그 폴더 안에 있는 폴더들, 그림들 다 선택할 수 있게"): 그림 버튼 폴더를 하부 폴더까지
#   카톡 세일즈 이미지 아래 폴더를 맨 아래까지 전부 읽음 → 폴더 이름 = '연구소/하부폴더' (예전 저장값 f='연구소' 그대로 됨)
#   경로 지킴: 각 칸에 '..'·'\'·':'·빈 칸 금지 + 실제 위치가 카톡 세일즈 이미지 폴더 안인지 한 번 더 확인 · 그림 이름엔 '/' 금지
#   되돌리기: IMGBTN88_SUB_ON = False (원래 함수 그대로 씀)
IMGBTN88_SUB_ON = True
if IMGBTN88_SUB_ON:
    _imgbtn79_path0, _imgbtn79_list0 = imgbtn79_path, imgbtn79_list

    def imgbtn79_path(f, n):
        f, n = str(f or ""), str(n or "")
        segs = f.split("/")
        bad = (not f or not n or any((not s) or s.strip() in (".", "..") or "\\" in s or ":" in s for s in segs)
               or any(x in n for x in ("/", "\\", "..", ":")) or os.path.splitext(n)[1].lower() not in IMGBTN79_EXT)
        if bad:
            raise ValueError("그림 이름이 맞지 않아요")
        root = os.path.realpath(IMGBTN79_DIR)
        p = os.path.realpath(os.path.join(root, *segs, n))
        if not p.startswith(root + os.sep):
            raise ValueError("그림 이름이 맞지 않아요")
        if not os.path.isfile(p):
            raise ValueError("그림 파일이 없어요")
        return p

    def imgbtn79_list():
        out = []
        root = IMGBTN79_DIR
        if not os.path.isdir(root):
            return out
        for d, dirs, names in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            if os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(root)):
                continue   # 맨 위 폴더엔 그림 없음(목록.json 만) — 연구소 폴더부터
            rel = os.path.relpath(d, root).replace("\\", "/")
            files = [{"n": n, "s": os.path.getsize(os.path.join(d, n))} for n in sorted(names)
                     if os.path.splitext(n)[1].lower() in IMGBTN79_EXT and "/" not in n]
            out.append({"f": rel, "files": files})
        out.sort(key=lambda x: x["f"].split("/"))
        return out
# ===== SJ-088 끝 =====


# ===== SJ-089 (12-04 회장님 "하부 메뉴만 선택할 수 있게 되는 거 아니지? 그 카톡 세일즈 이미지 폴더. 있는 것도 있는데"): 맨 위 폴더 그림도
#   맨 위 「카톡 세일즈 이미지」 바로 안에 그림이 있으면 폴더 줄 맨 앞에 「카톡 세일즈」(f='.')로 보이고 고를 수 있음 (그림이 없으면 안 보임)
#   연구소 바로 안 그림·하부 폴더 그림은 SJ-088 그대로 (폴더마다 그 폴더 바로 안 그림)
#   되돌리기: IMGBTN89_TOP_ON = False
IMGBTN89_TOP_ON = True
if IMGBTN89_TOP_ON:
    _imgbtn79_path88, _imgbtn79_list88 = imgbtn79_path, imgbtn79_list

    def imgbtn79_path(f, n):
        if str(f or "") != ".":
            return _imgbtn79_path88(f, n)
        n = str(n or "")
        if not n or any(x in n for x in ("/", "\\", "..", ":")) or os.path.splitext(n)[1].lower() not in IMGBTN79_EXT:
            raise ValueError("그림 이름이 맞지 않아요")
        root = os.path.realpath(IMGBTN79_DIR)
        p = os.path.realpath(os.path.join(root, n))
        if os.path.dirname(p) != root:
            raise ValueError("그림 이름이 맞지 않아요")
        if not os.path.isfile(p):
            raise ValueError("그림 파일이 없어요")
        return p

    def imgbtn79_list():
        out = _imgbtn79_list88()
        root = IMGBTN79_DIR
        if os.path.isdir(root):
            top = [{"n": n, "s": os.path.getsize(os.path.join(root, n))} for n in sorted(os.listdir(root))
                   if os.path.splitext(n)[1].lower() in IMGBTN79_EXT and os.path.isfile(os.path.join(root, n))]
            if top:
                out.insert(0, {"f": ".", "files": top})
        return out
# ===== SJ-089 끝 =====

# ===== SJ-116 (12-05 회장님 「세즈 카톡 4방도 그림 버튼 추가해」 → 「ㄱ」): 세일즈 › 카톡 4방(kt-*)에도 그림 버튼
#   그림 버튼 저장(방마다)은 지금 바로 됨 · 고객에게 보내기(➤)는 IMGBTN116_SEND_ON 이 켜져야 함
#   카톡 4방은 카톡 PC 전용 방(그룹 Aside 가 일하지 않음 · 사옥이 그룹 봇을 부르지 않음) → 카톡 PC 봇 연결 뒤 회장님 확인 받고 켬
#   되돌리기: IMGBTN116_ON = False (카톡 4방 그림 버튼 저장·보내기 둘 다 꺼짐, 다른 방 그대로)
IMGBTN116_ON = True
IMGBTN116_SEND_ON = False
IMGBTN116_KT = {("리더", "1인기업 카톡 채널 자동화"): "1인기업창업연구소", ("집자동화", "강사학원 카톡"): "학원창업운영연구소",
                ("집자동화", "퍼스널 카톡"): "퍼스널브랜딩연구소", ("집자동화", "사업가 카톡"): "사업가성공연구소"}
if IMGBTN116_ON:
    _imgbtn79_save89, _imgbtn79_send89 = imgbtn79_save, imgbtn79_send

    def imgbtn79_save(room, items):
        room = str(room or "").strip()
        if tuple(room.split("|", 1)) not in IMGBTN116_KT:
            return _imgbtn79_save89(room, items)
        if not isinstance(items, list) or len(items) > 40:
            raise ValueError("그림 버튼은 40개까지예요")
        clean = []
        for x in items:
            x = x if isinstance(x, dict) else {}
            imgbtn79_path(x.get("f"), x.get("n"))
            lab = str(x.get("l") or "").strip()[:20] or os.path.splitext(str(x.get("n")))[0]
            clean.append({"f": str(x["f"]), "n": str(x["n"]), "l": lab})
        with SETTINGS_LOCK:
            cur = _load(IMGBTN79_FILE, {}) or {}
            if clean:
                cur[room] = clean
            else:
                cur.pop(room, None)
            write_atomic(IMGBTN79_FILE, json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
        return cur

    def imgbtn79_send(group, topic, f, n, who=None):
        if (str(group), str(topic)) not in IMGBTN116_KT:
            return _imgbtn79_send89(group, topic, f, n, who)
        if not IMGBTN116_SEND_ON:
            raise ValueError("카톡방 보내기는 카톡 PC 봇 연결 뒤에 켜져요")
        raise ValueError("카톡방 보내기 절차가 아직 없어요")   # 켤 때 카톡 PC 쪽 보내기 절차를 여기에 넣는다
# ===== SJ-116 끝 =====


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".webmanifest": "application/manifest+json", ".js": "text/javascript"}   # 12-01 앱 설치용

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def kind(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return None
        if ip.is_loopback:
            # 12-01 폰 앱: Tailscale https(tailscale serve)로 들어온 폰은 이 PC 안에서 온 것처럼 보임 → 원래 기기 주소로 판단(PIN 그대로)
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if not fwd and not self.headers.get("Tailscale-User-Login"):
                return "local"
            try:
                ip = ipaddress.ip_address(fwd)
            except ValueError:
                return "phone" if self.headers.get("Tailscale-User-Login") else None
            if ip.is_loopback:
                return "local"
        if ip.version == 4 and ip in TS_NET:
            return "phone"
        return None

    def cookie_ok(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "po_s" and v and sess_hash(v) in _load(SESS_FILE, []):
                return True
        return False

    def device_key(self):
        """이 요청을 보낸 기기: 이 PC에서 직접 열면 PC 이름, Tailscale 기기는 그 기기 주소"""
        k = self.kind()
        if k == "local":
            return "pc:" + PC_NAME
        return "ts:" + self.client_address[0]

    def owner_ok(self):
        """주인 기기인가 (설정 화면·설정 저장)"""
        if self.kind() == "local" and not os.path.exists(os.path.join(PRIV, "shared_pc")):   # 여러 사람이 같이 쓰는 PC(그룹)는 이 파일을 둬서 '이 PC 안에서 열면 회장님' 예외를 끔
            return True
        if not os.path.exists(OWNER_FILE):
            os.makedirs(PRIV, exist_ok=True)
            write_atomic(OWNER_FILE, json.dumps(OWNER_DEFAULT, ensure_ascii=False, indent=1) + "\n")
        return self.client_address[0] in (_load(OWNER_FILE, OWNER_DEFAULT).get("devices") or {})

    def edit_ok(self):
        if not os.path.exists(EDIT_PIN_FILE):
            return True  # 비밀번호를 정하지 않았으면 예전처럼 누구나
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "po_e" and v and sess_hash(v) in _load(EDIT_SESS_FILE, []):
                return True
        return False

    def do_edit_login(self):
        if time.time() < EDIT_LOCK["until"]:
            return self.reply(429, {"ok": False, "error": "여러 번 틀려서 10분 동안 잠겼어요"})
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
            pin = str(json.loads(self.rfile.read(min(n, 1000)).decode("utf-8")).get("pin", "")).strip()
        except Exception:
            pin = ""
        if pin and edit_pin_ok(pin):
            EDIT_LOCK["fails"] = 0
            tok = secrets.token_urlsafe(32)
            sess = _load(EDIT_SESS_FILE, [])[-30:] + [sess_hash(tok)]
            with open(EDIT_SESS_FILE, "w", encoding="utf-8") as f:
                json.dump(sess, f)
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Set-Cookie", f"po_e={tok}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict")
            self.end_headers()
            return self.wfile.write(body)
        EDIT_LOCK["fails"] += 1
        time.sleep(1)
        if EDIT_LOCK["fails"] >= 5:
            EDIT_LOCK["fails"], EDIT_LOCK["until"] = 0, time.time() + 600
        return self.reply(401, {"ok": False, "error": "비밀번호가 맞지 않아요"})

    def html(self, code, body, extra=None):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def gate(self):
        """이 PC는 통과, Tailscale 기기는 PIN 로그인 필요, 그 밖은 차단"""
        k = self.kind()
        if k == "local":
            return True
        if k is None:
            self.html(403, "<h3>이 PC와 Tailscale로 연결된 기기에서만 열 수 있어요.</h3>")
            return False
        if not os.path.exists(PIN_FILE):
            return True  # PIN 을 정하지 않았으면 Tailscale 기기(회장님 계정 기기)는 바로 통과
        if self.cookie_ok():
            return True
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/api/"):
            self.reply(401, {"ok": False, "error": "PIN 로그인이 필요해요"})
        elif not os.path.exists(PIN_FILE):
            self.html(403, "<h3>아직 PIN이 없어요. 오피스 PC에서 PIN_설정.bat 을 먼저 실행해 주세요.</h3>")
        else:
            self.html(200, LOGIN_HTML.replace("__ERR__", ""))
        return False

    def do_login(self):
        if self.kind() != "phone":
            return self.html(403, "<h3>잘못된 접근이에요.</h3>")
        if time.time() < LOCK["until"]:
            return self.html(429, LOGIN_HTML.replace("__ERR__", '<div class="e">여러 번 틀려서 10분 동안 잠겼어요.</div>'))
        n = int(self.headers.get("Content-Length", "0") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(min(n, 1000)).decode("utf-8"))
        pin = (form.get("pin") or [""])[0].strip()
        if pin_ok(pin):
            LOCK["fails"] = 0
            tok = secrets.token_urlsafe(32)
            sess = _load(SESS_FILE, [])[-20:] + [sess_hash(tok)]
            with open(SESS_FILE, "w", encoding="utf-8") as f:
                json.dump(sess, f)
            return self.html(303, "", {"Location": "/", "Set-Cookie": f"po_s={tok}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict"})
        LOCK["fails"] += 1
        time.sleep(1)
        if LOCK["fails"] >= 5:
            LOCK["fails"], LOCK["until"] = 0, time.time() + 600
        return self.html(200, LOGIN_HTML.replace("__ERR__", '<div class="e">PIN이 맞지 않아요.</div>'))

    def send_response(self, code, message=None):
        self._sj058_code = code
        super().send_response(code, message)

    def translate_path(self, path):
        p = super().translate_path(path)
        if IMGFAST_ON and p.lower().endswith(".png") and "image/webp" in (self.headers.get("Accept") or ""):
            try:   # SJ-058: 같은 자리 .webp 가 png 보다 새것일 때만 (png 를 새로 바꾸면 png 그대로)
                w = p[:-4] + ".webp"
                if os.path.isfile(w) and os.path.getmtime(w) >= os.path.getmtime(p):
                    return w
            except OSError:
                pass
        return p

    def end_headers(self):
        cc = "no-store"
        if IMGFAST_ON and self.command in ("GET", "HEAD") and getattr(self, "_sj058_code", 0) in (200, 304):
            u = urllib.parse.urlparse(self.path)
            if not u.path.startswith("/api/") and os.path.splitext(u.path)[1].lower() in (".png", ".webp", ".jpg", ".jpeg"):
                cc = "public, max-age=31536000, immutable" if "v=" in u.query else "public, max-age=86400"
                self.send_header("Vary", "Accept")
        self.send_header("Cache-Control", cc)
        super().end_headers()

    def log_message(self, fmt, *args):
        pass  # 조용히

    def _sj059_gz_ok(self, n):
        return GZIP_ON and n >= 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _sj059_out(self, code, ctype, b, gzb=None):
        """④ 압축해서 보내기 (gzb = 미리 압축해 둔 것)"""
        gz = self._sj059_gz_ok(len(b))
        if gz:
            b = gzb if gzb is not None else _sj059_gz.compress(b, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        try:
            self.wfile.write(b)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass

    def _sj059_static(self):
        """④ 화면 파일(html·js·css·json·csv) 압축본 보내기 — 못 하면 None (원래 방식으로)"""
        try:
            u = urllib.parse.urlparse(self.path)
            p = self.translate_path(self.path)
            if os.path.isdir(p):
                if not u.path.endswith("/"):
                    return None
                p = os.path.join(p, "index.html")
            if os.path.splitext(p)[1].lower() not in (".html", ".htm", ".js", ".css", ".json", ".csv", ".txt", ".svg", ".md") or not os.path.isfile(p):
                return None
            st = os.stat(p)
            if not self._sj059_gz_ok(st.st_size):
                return None
            k = (p, st.st_mtime_ns, st.st_size)
            gzb = _SJ059_GZC.get(k)
            if gzb is None:
                with open(p, "rb") as f:
                    raw = f.read()
                if len(raw) != st.st_size:
                    return None
                gzb = _sj059_gz.compress(raw, 6)
                for old in [x for x in _SJ059_GZC if x[0] == p]:
                    _SJ059_GZC.pop(old, None)
                _SJ059_GZC[k] = gzb
            self._sj059_out(200, self.guess_type(p), b"x" * 1024, gzb)
            return True
        except Exception:
            return None

    def reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        if GZIP_ON:
            return self._sj059_out(code, "application/json; charset=utf-8", body)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            pass  # 화면을 닫거나 새로고침한 경우 (기다리던 요청이 끊김) — 문제 아님

    def proxy_api(self, body=None):
        """사무실 PC처럼 슬랙 연결이 없는 사옥: 대화·보내기·상태(/api/…)를 집 사옥에서 받아 옴
        (슬랙 실시간 연결은 집 사옥 한 곳만 — 두 곳이 붙으면 새 메시지가 나뉘어 빠짐)"""
        import urllib.request
        url = PROXY["url"].rstrip("/") + self.path
        hdr = {k: v for k, v in (("Content-Type", self.headers.get("Content-Type")), ("Cookie", self.headers.get("Cookie"))) if v}
        try:
            req = urllib.request.Request(url, data=body, headers=hdr, method="POST" if body is not None else "GET")
            with urllib.request.urlopen(req, timeout=40) as r:
                b, code, ctype = r.read(), r.status, r.headers.get("Content-Type", "application/json; charset=utf-8")
        except urllib.error.HTTPError as e:
            b, code, ctype = e.read(), e.code, e.headers.get("Content-Type", "application/json; charset=utf-8")
        except Exception as e:
            return self.reply(502, {"ok": False, "error": f"집 사옥에 연결이 안 돼요 (집 PC가 꺼졌거나 Tailscale 끊김): {e}"})
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not self.gate():
            return
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/ping":  # 다른 PC 사옥이 살아 있는지 확인 (이어받기용, 항상 이 PC가 답함)
            import slack_bridge
            return self.reply(200, {"ok": True, "role": FAILOVER["role"], "slack": bool(slack_bridge.is_leader() and any(v.get("ready") for v in slack_bridge.status().values()))})
        if PROXY.get("url") and u.path.startswith("/api/") and u.path not in ("/api/settings",):
            return self.proxy_api()
        if TT136_ON and u.path == "/api/tt136":  # SJ-136: 일정 탭 누를 때 타임트리 바뀐 것만
            try:
                return self.reply(200, tt136_get(u.query))
            except Exception as e:
                return self.reply(500, {"ok": False, "error": str(e)})
        if SENTBY137_ON and u.path == "/api/sent-by" and "since=" in (u.query or ""):  # SJ-137: 받아 둔 뒤 새로 생긴 줄만 (since = 지난번 답의 now)
            try:
                since = int((urllib.parse.parse_qs(u.query).get("since") or ["0"])[0] or 0)
                cur = _load(SENDBY_FILE, {}) if SENDBY_ON else {}
                return self.reply(200, {"ok": True, "now": int(time.time()), "by": {k: v.get("who") for k, v in (cur or {}).items() if isinstance(v, dict) and int(v.get("at") or 0) >= since}})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/sent-by":  # SJ-046: 보낸 글 id → 글쓴이 (화면 표시용)
            try:
                cur = _load(SENDBY_FILE, {}) if SENDBY_ON else {}
                return self.reply(200, {"ok": True, "by": {k: v.get("who") for k, v in (cur or {}).items() if isinstance(v, dict)}})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/room-plan-view":  # 방배치 화면 = 사업시스템 데이터로 만든 배치표 (보기는 누구나)
            try:
                return self.reply(200, {"ok": True, "plan": plan_from_business()})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/business-system":  # 사업시스템 설계 읽기 (세팅 끝난 업무는 슬랙방·팀 화면 연결을 채워서 돌려줌)
            if not self.owner_ok():
                return self.reply(403, {"ok": False, "error": "주인 기기에서만 열 수 있어요"})
            try:
                return self.reply(200, {"ok": True, "data": business_reconcile()})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if urllib.parse.unquote(u.path) in ("/설정.html", "/사업시스템.html") and not self.owner_ok():
            return self.html(403, "<h3>설정은 주인 기기에서만 열 수 있어요.</h3><p><a href='/'>사옥으로 돌아가기</a></p>")
        if u.path == "/data.js":  # 화면 데이터는 이 PC 전용 폴더에서
            p = os.path.join(LOCAL_DATA, "data.js")
            if not os.path.exists(p):
                p = os.path.join(HERE, "data.js")
            with open(p, "rb") as f:
                b = f.read()
            if GZIP_ON:   # SJ-059 ④ 압축
                return self._sj059_out(200, "text/javascript; charset=utf-8", b)
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if u.path == "/api/status":
            try:
                import slack_bridge
                sl = slack_bridge.status()
            except Exception:
                sl = {}
            return self.reply(200, {"telegram": TG["ready"], "error": TG["error"], "slack": sl, "editOk": self.edit_ok(), "owner": self.owner_ok(), "live": LIVE_STAT["events"], "rooms": len(LIVE), "v": VER["n"]})
        if u.path == "/slack-setup":  # 슬랙 토큰 붙여넣기 화면 (회장님이 직접 붙여넣음)
            return self.html(200, SLACK_SETUP_HTML)
        if IMGBTN79_ON and u.path == "/api/imgbtn79":  # SJ-079 그림 버튼 설정 (+ list=1 이면 폴더 그림 목록)
            try:
                q = urllib.parse.parse_qs(u.query)
                o = {"ok": True, "rooms": _load(IMGBTN79_FILE, {}) or {}}
                if (q.get("list") or [""])[0]:
                    o["folders"] = imgbtn79_list()
                return self.reply(200, o)
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if IMGBTN79_ON and u.path == "/api/imgbtn79-thumb":  # SJ-079 작은 그림 (원본 아님)
            try:
                q = urllib.parse.parse_qs(u.query)
                b = imgbtn79_thumb((q.get("f") or [""])[0], (q.get("n") or [""])[0])
                if b is None:
                    return self.reply(404, {"ok": False, "error": "영상은 작은 그림이 없어요"})
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/history":
            try:
                q = urllib.parse.parse_qs(u.query)
                limit = max(5, min(int((q.get("limit") or ["40"])[0]), 100))
                import slack_bridge
                if slack_bridge.has_room(q["group"][0], q["topic"][0]):
                    msgs = slack_bridge.history(q["group"][0], q["topic"][0], limit)
                    o = {"ok": True, "messages": msgs, "v": VER["n"], "slack": True, "aside": slack_bridge.aside_state(q["group"][0], q["topic"][0]), "now": time.time()}
                    if HISTD_ON:   # SJ-059 ⑤ 새 글만
                        o = _sj059_delta((q["group"][0], q["topic"][0], limit), q, o)
                    return self.reply(200, o)
                msgs = tg_call(tg_history(q["group"][0], q["topic"][0], limit))
                o = {"ok": True, "messages": msgs, "v": VER["n"]}
                if HISTD_ON:   # SJ-059 ⑤ 새 글만
                    o = _sj059_delta(("tg", q["group"][0], q["topic"][0], limit), q, o)
                return self.reply(200, o)
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if SALES141_ON and SALES129_ON and u.path == "/api/sales-status" and "h=" in (u.query or ""):  # SJ-141: 바뀐 것만
            try:
                return self.reply(200, sales141((urllib.parse.parse_qs(u.query).get("h") or [""])[0]))
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if SALES129_ON and u.path == "/api/sales-status":  # SJ-129 세일즈 현황 (읽기만: 카톡방 4개 「📊 현황」 줄 + 8781 현황판)
            try:
                return self.reply(200, sales129_collect(save=True))
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/file" and FILE175_ON:  # SJ-175(12-11 회장님): 대화창 파일을 지금 보고 있는 기기(PC·폰·탭)에 바로 저장
            try:
                q = urllib.parse.parse_qs(u.query)
                import slack_bridge
                b, name, ct = slack_bridge.file_get(q["id"][0], int((q.get("i") or ["0"])[0]), q["group"][0], (q.get("topic") or [""])[0])
                self.send_response(200)
                self.send_header("Content-Type", ct or "application/octet-stream")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Content-Disposition", "attachment; filename=\"file\"; filename*=UTF-8''" + urllib.parse.quote(name))
                self.end_headers()
                return self.wfile.write(b)
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/media":  # 대화창에서 '사진 보기'를 누른 사진 하나
            try:
                q = urllib.parse.parse_qs(u.query)
                if "." in q["id"][0]:  # SJ-002(12-01): 슬랙 글(ts) 사진 → 슬랙에서 받아 이 PC에 보관
                    import slack_bridge, hashlib as _h
                    sid, si = q["id"][0], int((q.get("i") or ["0"])[0])
                    key = _h.md5(f"slack|{sid}|{si}".encode()).hexdigest()
                    p = next((os.path.join(MEDIA_DIR, key + e) for e in (".jpg", ".png", ".webp", ".gif") if os.path.exists(os.path.join(MEDIA_DIR, key + e))), None)
                    if not p:
                        b, ct = slack_bridge.photo(sid, si, q["group"][0], (q.get("topic") or [""])[0])
                        p = os.path.join(MEDIA_DIR, key + {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(ct, ".jpg"))
                        with open(p, "wb") as f:
                            f.write(b)
                else:
                    p = tg_call(tg_photo(q["group"][0], int(q["id"][0])), timeout=60)
                ext = os.path.splitext(p)[1].lower()
                ctype = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/jpeg")
                with open(p, "rb") as f:
                    b = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if u.path == "/api/video":  # 12-01 회장님: 채팅방 영상 — 화질 낮춰 용량 줄여서(ffmpeg 있으면) 채팅 안에서 재생
            try:
                q = urllib.parse.parse_qs(u.query)
                import slack_bridge, hashlib as _h, shutil as _sh, subprocess
                sid = q["id"][0]
                key = _h.md5(f"slackvid|{sid}".encode()).hexdigest()
                p = os.path.join(MEDIA_DIR, key + ".mp4")
                if not os.path.exists(p):
                    os.makedirs(MEDIA_DIR, exist_ok=True)
                    raw = os.path.join(MEDIA_DIR, key + ".orig")
                    slack_bridge.video_download(sid, raw, q["group"][0], (q.get("topic") or [""])[0])
                    ff = _sh.which("ffmpeg")
                    if not ff:
                        try:
                            import imageio_ffmpeg
                            ff = imageio_ffmpeg.get_ffmpeg_exe()
                        except Exception:
                            ff = None
                    done = False
                    if ff:   # 360p · 낮은 화질 · 작은 소리 → 휴대폰에서도 빨리 보이게
                        tmp = p + ".tmp.mp4"
                        r = subprocess.run([ff, "-y", "-i", raw, "-vf", "scale=-2:360","-r", "24", "-c:v", "libx264", "-preset", "veryfast", "-crf", "34",
                                            "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-movflags", "+faststart", tmp],
                                           capture_output=True, timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        if r.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
                            os.replace(tmp, p); done = True
                    if not done:
                        os.replace(raw, p)   # 줄이는 도구(ffmpeg)가 없으면 원본 그대로
                    elif os.path.exists(raw):
                        os.remove(raw)
                size = os.path.getsize(p)
                rng = self.headers.get("Range") or ""
                start, end = 0, size - 1
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m and (m.group(1) or m.group(2)):
                    if m.group(1):
                        start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
                    else:
                        start = max(0, size - int(m.group(2)))
                    end = min(end, size - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                with open(p, "rb") as f:
                    f.seek(start); left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(262144, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk); left -= len(chunk)
                return
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if MENUCFG_ON and u.path == "/api/menucfg":  # SJ-069 세부메뉴 설정 (모든 폰 공통)
            return self.reply(200, dict(ok=True, **menucfg_get()))
        if u.path == "/api/roomcmds":  # 12-02: 채팅방 단축 버튼 (모든 기기 공통)
            return self.reply(200, {"ok": True, "cmds": _load(ROOMCMDS_FILE, {}) or {}})
        if u.path == "/api/settings":  # 이 기기의 저장된 화면 설정
            dev = self.device_key()
            return self.reply(200, {"ok": True, "device": dev, "settings": settings_all().get(dev) or {}})
        if FILE140_ON and u.path == "/api/wait":  # SJ-140: 원래 /api/wait 과 같고 + files(파일별 바뀐 시각)
            q = urllib.parse.parse_qs(u.query)
            since = int((q.get("v") or ["0"])[0] or 0)
            with VER_COND:
                if VER["n"] <= since:
                    VER_COND.wait(25)
                n = VER["n"]
                ch = [[g, t] for (k, g, t) in VER["changed"] if k > since]
            return self.reply(200, {"ok": True, "v": n, "changed": ch, "files": dict(FILE140)})
        if u.path == "/api/wait":  # 새 메시지가 올 때까지 기다렸다가 바로 알려줌 (최대 25초)
            q = urllib.parse.parse_qs(u.query)
            since = int((q.get("v") or ["0"])[0] or 0)
            with VER_COND:
                if VER["n"] <= since:
                    VER_COND.wait(25)
                n = VER["n"]
                ch = [[g, t] for (k, g, t) in VER["changed"] if k > since]
            return self.reply(200, {"ok": True, "v": n, "changed": ch})
        if GZIP_ON and self._sj059_static():   # SJ-059 ④ 화면 파일 압축
            return
        return super().do_GET()

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/login":
            return self.do_login()
        if not self.gate():
            return
        origin = self.headers.get("Origin")
        if origin not in (None, f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}", f"http://{self.headers.get('Host', '')}", f"https://{self.headers.get('Host', '')}"):   # 12-01: 폰 앱(https, tailscale serve)도 같은 사옥 화면
            return self.reply(403, {"ok": False, "error": "오피스 화면에서만 할 수 있어요"})
        if PROXY.get("url") and path.startswith("/api/") and path not in ("/api/settings", "/api/slack-setup"):   # 토큰 저장은 이 PC에
            n = int(self.headers.get("Content-Length", "0") or 0)
            return self.proxy_api(self.rfile.read(n) if n else b"")
        if path == "/api/edit-login":
            return self.do_edit_login()
        if path == "/api/settings":  # 이 기기의 화면 설정 저장 (바뀐 값만 보내면 합쳐서 저장)
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 20_000)).decode("utf-8"))
                vals = d.get("settings")
                if not isinstance(vals, dict):
                    raise ValueError("설정 형식이 맞지 않아요")
                return self.reply(200, {"ok": True, "device": self.device_key(), "settings": settings_save(self.device_key(), vals)})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if MENUCFG_ON and path == "/api/menucfg":  # SJ-069 세부메뉴 설정 저장 {cfg}
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 100_000)).decode("utf-8"))
                return self.reply(200, dict(ok=True, **menucfg_save(d.get("cfg"))))
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if IMGBTN79_ON and path in ("/api/imgbtn79", "/api/imgbtn79-send"):  # SJ-079 그림 버튼 저장 {room, items} · 올리기 {group, topic, f, n}
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 30_000)).decode("utf-8"))
                if path == "/api/imgbtn79":
                    if not self.edit_ok():
                        return self.reply(401, {"ok": False, "needPin": True, "error": "버튼을 바꾸려면 비밀번호가 필요해요"})
                    return self.reply(200, {"ok": True, "rooms": imgbtn79_save(d.get("room"), d.get("items"))})
                imgbtn79_send(d.get("group"), d.get("topic"), d.get("f"), d.get("n"), d.get("who"))
                return self.reply(200, {"ok": True})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/roomcmds":  # 12-02: 채팅방 단축 버튼 저장 {id, cmds:[[이름, 보낼 문구], ...] 또는 null=원래대로}
            if not self.edit_ok():
                return self.reply(401, {"ok": False, "needPin": True, "error": "버튼을 바꾸려면 비밀번호가 필요해요"})
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 30_000)).decode("utf-8"))
                return self.reply(200, {"ok": True, "cmds": roomcmds_save(d.get("id"), d.get("cmds"))})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/kakao":  # 카카오 8칸 업무방 연결 저장
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 100_000)).decode("utf-8"))
                slots = d.get("slots")
                if not isinstance(slots, list) or not all(isinstance(s, dict) and s.get("id") for s in slots):
                    raise ValueError("카카오 칸 형식이 맞지 않아요")
                cur = _load(os.path.join(HERE, "kakao.json"), {})
                cur["slots"] = [{k: str(s.get(k, "")) for k in ("id", "type", "biz", "name", "group", "topic") if k in s or k != "name"} for s in slots]
                write_atomic(os.path.join(HERE, "kakao.json"), json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
                return self.reply(200, {"ok": True})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/work":  # 팀별 업무판 저장
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 500_000)).decode("utf-8"))
                rooms = d.get("rooms")
                if not isinstance(rooms, dict):
                    raise ValueError("업무판 형식이 맞지 않아요")
                for rid, cols in rooms.items():
                    for col in ("ongoing", "todo", "today"):
                        items = cols.get(col, [])
                        if not isinstance(items, list) or any(not isinstance(i, dict) or not str(i.get("text", "")).strip() for i in items):
                            raise ValueError(f"{rid} 방의 {col} 목록이 맞지 않아요")
                cur = _load(os.path.join(HERE, "team_work.json"), {})
                # '운영 중' 칸이 바뀔 때만 비밀번호 (계획·오늘 할 것은 그냥)
                old = cur.get("rooms") or {}
                ongo = lambda rs, r: [str(i.get("text", "")) for i in ((rs.get(r) or {}).get("ongoing") or [])]
                if any(ongo(old, r) != ongo(rooms, r) for r in set(old) | set(rooms)) and not self.edit_ok():
                    return self.reply(401, {"ok": False, "needPin": True, "error": "'운영 중'을 바꾸려면 비밀번호가 필요해요"})
                cur["rooms"] = rooms
                cur["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
                write_atomic(os.path.join(HERE, "team_work.json"), json.dumps(cur, ensure_ascii=False, indent=1) + "\n")
                return self.reply(200, {"ok": True})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/send":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(n).decode("utf-8"))
                text = str(d.get("text", "")).strip()
                # SJ-004(12-01): 사옥 대화창 사진 보내기 — images=[{name, data(base64 dataURL)}], 한 번에 4장까지
                import base64, re as _re
                imgs = d.get("images") or []
                if not isinstance(imgs, list) or len(imgs) > 4:
                    raise ValueError("사진은 한 번에 4장까지 보낼 수 있어요")
                images = []
                for i, x in enumerate(imgs):
                    b = base64.b64decode(str((x or {}).get("data", "")).split(",")[-1])
                    if not b or len(b) > 10_000_000:
                        raise ValueError("사진이 너무 커요(10MB까지)")
                    images.append((_re.sub(r'[\\/:*?"<>|]', "_", str((x or {}).get("name") or f"사진{i+1}.jpg"))[:80], b))
                if (not text and not images) or len(text) > 2000:
                    raise ValueError("보낼 내용을 1~2000자로 적어 주세요")
                import slack_bridge
                if images and not slack_bridge.has_room(str(d["group"]), str(d["topic"])):
                    raise ValueError("사진은 슬랙 방에만 보낼 수 있어요")
                if slack_bridge.has_room(str(d["group"]), str(d["topic"])):
                    mid = slack_bridge.send(str(d["group"]), str(d["topic"]), text, images or None)
                else:
                    mid = tg_call(tg_send(str(d["group"]), str(d["topic"]), text))
                print(f"[보냄] {d['group']} · {d['topic']}: {text[:40]}")
                if PHOTOLOG_ON and images:   # SJ-061
                    print(f"[사진 보냄] {d['group']} · {d['topic']}: {len(images)}장 {sum(len(x[1]) for x in images)//1024}KB")
                if SENDBY_ON:   # SJ-046: 보낸 기기 기록 (화면 글쓴이 표시용, 실패해도 보내기엔 영향 없음)
                    try:
                        k = self.kind()
                        ip = self.client_address[0]
                        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
                        if k != "local" and fwd and ipaddress.ip_address(ip).is_loopback:
                            ip = fwd
                        who, how = sendby_label(None if k == "local" else ip, PC_NAME if k == "local" else None, d.get("_dm"), self.headers.get("User-Agent"))
                        sendby_save(mid, who, how)
                    except Exception as e:
                        print("[글쓴이 기록 실패]", e)
                return self.reply(200, {"ok": True, "messageId": mid})
            except Exception as e:
                if PHOTOLOG_ON:   # SJ-061: 사진 보내기 실패를 기록에도
                    try:
                        if (d.get("images") if isinstance(locals().get("d"), dict) else None):
                            print(f"[사진 못 보냄] {d.get('group')} · {d.get('topic')}: {len(d.get('images') or [])}장 · {str(e)[:200]}")
                    except Exception:
                        pass
                if "missing_scope" in str(e) and "files:write" in str(e):  # SJ-004: 슬랙 앱에 사진 올리기 권한이 아직 없음
                    return self.reply(400, {"ok": False, "error": "슬랙 앱에 사진 올리기 권한(files:write)이 아직 없어요. 슬랙 앱 설정에서 권한을 더하고 다시 설치해 주세요"})
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/slack-setup":  # 회장님이 붙여넣은 슬랙 토큰 저장 (이 PC 전용 폴더에만)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 5_000)).decode("utf-8"))
                import slack_bridge
                team = slack_bridge.save_tokens(d.get("ws"), str(d.get("user_token", "")).strip(), str(d.get("app_token", "")).strip())
                return self.reply(200, {"ok": True, "team": team})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path in ("/api/business-system", "/api/business-apply"):  # 사업시스템 저장 / 자동화 세팅 요청 — 주인 기기만
            if not self.owner_ok():
                return self.reply(403, {"ok": False, "error": "주인 기기에서만 할 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 3_000_000)).decode("utf-8") or "{}")
                if path == "/api/business-system":
                    data = d.get("data")
                    if not isinstance(data, dict) or not isinstance(data.get("depts"), list):
                        raise ValueError("사업시스템 형식이 맞지 않아요")
                    business_save(data, from_page=True)
                    return self.reply(200, {"ok": True, "renames": len(data.get("_renames") or []), "descs": len(data.get("_descs") or [])})
                sent, errors = business_apply(d.get("id"))
                return self.reply(200, {"ok": True, "sent": sent, "errors": errors})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/room-plan-view":  # 방배치에서 고친 것 → 사업시스템에 바로 저장 — 주인 기기만
            if not self.owner_ok():
                return self.reply(403, {"ok": False, "error": "배치표는 주인 기기에서만 고칠 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 2_000_000)).decode("utf-8"))
                if not isinstance(d.get("teams"), list):
                    raise ValueError("배치표 형식이 맞지 않아요")
                return self.reply(200, {"ok": True, "plan": plan_to_business(d)})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/room-plan":  # 팀별 채팅방 배치표 저장 (방배치.html) — 주인 기기만
            if not self.owner_ok():
                return self.reply(403, {"ok": False, "error": "배치표는 주인 기기에서만 고칠 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 2_000_000)).decode("utf-8"))
                if not isinstance(d.get("teams"), list) or not isinstance(d.get("unplaced"), list):
                    raise ValueError("배치표 형식이 맞지 않아요")
                for t in d["teams"]:
                    for s in t.get("sections") or []:
                        if not isinstance(s.get("rooms"), list):
                            raise ValueError(f"{t.get('name')} 팀의 칸 형식이 맞지 않아요")
                d["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
                write_atomic(os.path.join(HERE, "room_plan.json"), json.dumps(d, ensure_ascii=False, indent=1) + "\n")
                return self.reply(200, {"ok": True, "updatedAt": d["updatedAt"]})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/slack-room-create":  # 새 업무방을 슬랙 채널로 만들기 ('채팅방 세팅' 방에서 Aside가 부름) — 이 PC + 주인 기기(사무실·그룹 PC Aside도)
            if not self.owner_ok():
                return self.reply(403, {"ok": False, "error": "주인 PC에서만 만들 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 10_000)).decode("utf-8"))
                import slack_bridge
                nm = d.get("name")
                if not nm:   # 사업시스템에서 정해 둔 채널 이름(같은 이름 채널이 이미 있을 때)이 있으면 그걸로
                    tt = re.sub(r"\s+", " ", str(d.get("title", ""))).strip()
                    nm = next((r.get("slackName") for _, _, _, r in _biz_rooms(_load(BIZ_FILE, {}) or {}) if r.get("name") == tt and not r.get("ch") and r.get("slackName")), None)
                info = slack_bridge.new_room(d.get("group") or "집자동화", d.get("title", ""), d.get("ws") or "열정그룹", name=nm)
                print(f"[새 방] {info['group']} · {info['topic']} → #{info['name']}")
                return self.reply(200, {"ok": True, **info})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path == "/api/topic-create":  # 새 업무방(주제방) 만들기 — 이 PC에서만
            if self.kind() != "local":
                return self.reply(403, {"ok": False, "error": "이 PC에서만 만들 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                d = json.loads(self.rfile.read(min(n, 10_000)).decode("utf-8"))
                tid = tg_call(tg_create_topic(str(d["group"]), str(d["title"]).strip()))
                return self.reply(200, {"ok": True, "topicId": tid})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        if path != "/api/save":
            return self.reply(404, {"ok": False, "error": "없는 주소"})
        if not self.owner_ok():
            return self.reply(403, {"ok": False, "error": "설정은 주인 기기에서만 바꿀 수 있어요"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            cfg = data["config"]
            check_config(cfg)
            write_atomic(os.path.join(HERE, "config.js"),
                         "// 사옥 설정 (방·직원·캐릭터·자리). 설정 화면(설정.html)에서 저장하면 자동으로 다시 써집니다.\n"
                         "window.OFFICE_CONFIG = " + json.dumps(cfg, ensure_ascii=False, indent=1) + ";\n")
            if isinstance(data.get("overrides"), dict):
                tp = collector.load("topics.json")
                tp["overrides"] = {str(k): (v if v else None) for k, v in data["overrides"].items()}
                write_atomic(os.path.join(HERE, "topics.json"), json.dumps(tp, ensure_ascii=False, indent=2) + "\n")
            groups = collector.load("groups.json")["groups"]
            topics = collector.load("topics.json")
            collector.build(groups, topics["rules"], topics.get("overrides", {}))
            self.reply(200, {"ok": True})
        except Exception as e:
            self.reply(400, {"ok": False, "error": str(e)})


# SJ-070 (12-03 회장님 "공개해. 다른 사람이 볼 수 있도록." · 그룹 창에서 「전부 열기」 확인): 공개 스위치
#   공개 깃발 파일(~/.saok_clone/public_open.flag)이 있을 때만 테일넷 밖(Funnel) 접속도 문지기 통과 — 서버 다시 켜지 않고 바로 바뀜
#   「공개해」 = tailscale funnel --bg 8765 + 깃발 만들기 / 「공개 꺼」 = tailscale funnel --https=443 off + 깃발 지우기 (사옥\테일스케일_주소.md)
#   이 PC·테일넷 기기는 깃발과 상관없이 그대로 · 바깥 접속은 server.log 에 [공개 접속] 으로 남김 · 되돌리기: PUBLIC_ON = False
PUBLIC_ON = False   # 복제본: 공개 주소(funnel) 안 씀 · 테일넷 기기만
PUBLIC_FLAG = os.path.join(PRIV, "public_open.flag")
_PUBLIC_SEEN = {}
if PUBLIC_ON:
    _sj070_gate0 = Handler.gate

    def _sj070_gate(self):
        try:
            if os.path.exists(PUBLIC_FLAG) and self.kind() is None and self.command in ("GET", "HEAD"):   # 12-03 회장님 "읽기 전용으로만 공개해 / 쓰고 보내는건 막아놔" → 바깥은 보기만, 저장·보내기(POST 등)는 지금처럼 막힘
                fwd = (self.headers.get("X-Forwarded-For") or self.client_address[0] or "").split(",")[0].strip()
                path = urllib.parse.urlparse(self.path).path
                if path.startswith("/slack-setup"):   # 슬랙 토큰 화면은 바깥에 안 보임
                    return _sj070_gate0(self)
                if not re.search(r"\.(png|webp|jpg|jpeg|gif|svg|ico|css|js|woff2?)$", path, re.I) and path not in ("/api/wait", "/api/history", "/api/ping"):
                    k = (fwd, self.command, path)
                    if time.time() - _PUBLIC_SEEN.get(k, 0) > 60:   # 같은 접속은 1분에 한 줄만
                        _PUBLIC_SEEN[k] = time.time()
                        print(f"[공개 접속] {time.strftime('%H:%M:%S')} {fwd} {self.command} {path}")
                return True
        except Exception:
            pass
        return _sj070_gate0(self)

    Handler.gate = _sj070_gate


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # 윈도우에서 같은 주소에 서버가 두 번 켜지는 것을 막음


# SJ-067 (12-03 https 주소에서 캐릭터 그림 502): 연결 대기열 5 → 256
#   https(HTTP/2)·Funnel 은 브라우저가 그림 수십 개를 한꺼번에 요청 → 테일스케일이 동시에 연결을 열어 대기열 5가 넘치면 거절(502)
#   되돌리기: QUEUE_ON = False
QUEUE_ON = True
if QUEUE_ON:
    Server.request_queue_size = 256


# SJ-073 (12-04 회장님 "비밀번호 가능한 거 하나, 주소 열어. 창 닫으면 끝."): 비밀번호를 넣으면 다 할 수 있는 공개 주소 (:10000)
#   https://<이 PC>.ts.net:10000 (tailscale funnel --bg --https=10000 http://127.0.0.1:8767) → 이 PC 안쪽 전용 문(127.0.0.1:8767)으로만 들어옴
#   이 문으로 온 접속은 모두 「비밀번호 모드」: 처음엔 비밀번호 화면 → 맞으면 창 닫으면 끝나는 쿠키(po_pub) → 테일넷 폰처럼 보기·보내기·저장 다 됨
#   공개 깃발(public_open.flag)이 없으면 닫힘 · 비밀번호가 아직 없으면 아무도 못 들어감 · 5번 틀리면 그 주소 10분 막힘 · 슬랙 토큰 화면은 계속 403
#   비밀번호는 주인 기기(owner_devices)에서 /public-pass 로 직접 정함 (해시로 ~/.saok_clone/public_pass.json) · 되돌리기: PASSPORT_ON = False
PASSPORT_ON = False   # 복제본
PASS_PORT = 8767
PASS_FILE = os.path.join(PRIV, "public_pass.json")
PASS_SESS = {}            # 쿠키 해시 → [만든 시각, 마지막 시각, 주소] (서버 메모리에만 · 서버가 다시 켜지면 다시 로그인)
PASS_FAIL = {}            # 주소 → [틀린 횟수, 막힌 끝 시각]
PASS_MAXAGE = 12 * 3600   # 창을 안 닫아도 12시간 지나면 다시 비밀번호
PASS_LOCK = threading.Lock()
PASS_SEEN = {}


def pass_hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()


def pass_ok(pw):
    d = _load(PASS_FILE, None)
    if not isinstance(d, dict) or not d.get("hash") or not pw:
        return False
    return hmac.compare_digest(pass_hash(pw, d["salt"]), d["hash"])


def pass_set(pw):
    salt = secrets.token_hex(16)
    os.makedirs(PRIV, exist_ok=True)
    write_atomic(PASS_FILE, json.dumps({"salt": salt, "hash": pass_hash(pw, salt), "at": time.strftime("%Y-%m-%d %H:%M")}) + "\n")
    with PASS_LOCK:
        PASS_SESS.clear()   # 비밀번호를 바꾸면 들어와 있던 사람도 다시 비밀번호


def pass_log(ip, what):
    print(f"[비번 주소] {time.strftime('%H:%M:%S')} {ip} {what}")


PASS_PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>사옥</title><style>body{margin:0;font-family:"Malgun Gothic",system-ui,sans-serif;background:#f6f4f0;display:flex;min-height:100vh;align-items:center;justify-content:center}
form{background:#fff;border:1px solid #e6e1d8;border-radius:16px;padding:28px 24px;width:min(340px,90vw);text-align:center;box-sizing:border-box}
h1{font-size:20px;margin:0 0 6px}p{color:#7a746a;font-size:13px;margin:0 0 18px;line-height:1.6}
input{font-size:18px;text-align:center;width:100%;box-sizing:border-box;padding:11px;border:1px solid #e6e1d8;border-radius:10px}
button{margin-top:14px;width:100%;font-size:16px;padding:11px;border:0;border-radius:10px;background:#2c2a26;color:#fff}.e{color:#b23b2b;font-size:13px;margin-top:10px}</style></head>
<body><form method="post" action="/pass-login"><h1>사옥</h1><p>__MSG__</p>__INPUT__</form></body></html>"""
PASS_INPUT = '<input name="pw" type="password" autocomplete="current-password" autofocus required><button>들어가기</button>__ERR__'

PASS_SET_PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>공개 주소 비밀번호</title><style>body{font-family:"Malgun Gothic",system-ui,sans-serif;max-width:460px;margin:24px auto;padding:0 16px;background:#F6F3EE;color:#2B2622}
h2{margin:0 0 6px}p{color:#6B625A;font-size:14px;line-height:1.6}label{display:block;font-weight:700;margin:14px 0 6px}
input{width:100%;box-sizing:border-box;font-size:16px;padding:12px;border:1px solid #CFC6BA;border-radius:10px;background:#fff}
button{margin-top:18px;width:100%;padding:14px;font-size:17px;font-weight:700;border:0;border-radius:12px;background:#2B2622;color:#fff}
#r{margin-top:14px;font-weight:700}.c{background:#fff;color:#b23b2b;border:1px solid #e2c9c2;font-size:14px;padding:10px}</style></head><body>
<h2>공개 주소(:10000) 비밀번호</h2>
<p>바깥에서 <b>https://__HOST__:10000</b> 으로 들어올 때 넣는 비밀번호예요. 이 비밀번호를 아는 사람은 사옥에서 보기·보내기·저장을 다 할 수 있어요.<br>지금: <b>__STATE__</b></p>
<div id="cw" __CURHIDE__><label>지금 비밀번호</label><input id="cur" type="password" autocomplete="current-password"></div>
<label>새 비밀번호 (8자 이상)</label><input id="n1" type="password" autocomplete="new-password">
<label>새 비밀번호 한 번 더</label><input id="n2" type="password" autocomplete="new-password">
<button onclick="go(0)">저장</button><button class="c" onclick="go(1)" __CURHIDE__>비밀번호 지우기 (아무도 못 들어감)</button><div id="r"></div>
<script>async function go(clear){const r=document.getElementById('r');
if(!clear&&n1.value.length<8){r.textContent='❌ 8자 이상으로 넣어 주세요';return;}if(!clear&&n1.value!==n2.value){r.textContent='❌ 두 칸이 달라요';return;}
r.textContent='저장 중…';try{const res=await fetch('/api/public-pass',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({cur:cur.value,pw:clear?'':n1.value,clear:!!clear})});
const j=await res.json();if(j.ok){r.textContent='✅ '+j.msg;cur.value=n1.value=n2.value='';}else r.textContent='❌ '+j.error;}catch(e){r.textContent='❌ '+e;}}</script></body></html>"""

if PASSPORT_ON:
    _sj073_get0, _sj073_post0 = Handler.do_GET, Handler.do_POST

    def _sj073_setpage_ok(self):
        if not self.gate():
            return False
        if self.kind() not in ("local", "phone") or not self.owner_ok():   # 바깥(443 공개·10000)에서는 안 열림 · 주인 기기만
            self.html(403, "<h3>비밀번호 설정은 주인 기기(테일넷)에서만 열 수 있어요.</h3>")
            return False
        return True

    def _sj073_get(self):
        if urllib.parse.urlparse(self.path).path == "/public-pass":
            if not _sj073_setpage_ok(self):
                return
            has = os.path.exists(PASS_FILE)
            host = (self.headers.get("Host") or "").split(":")[0] or "이 PC"
            return self.html(200, PASS_SET_PAGE.replace("__HOST__", host).replace("__STATE__", "정해져 있음" if has else "아직 없음 (비밀번호 주소는 잠겨 있어요)").replace("__CURHIDE__", "" if has else "hidden"))
        return _sj073_get0(self)

    def _sj073_post(self):
        if urllib.parse.urlparse(self.path).path == "/api/public-pass":
            if not _sj073_setpage_ok(self):
                return
            origin = self.headers.get("Origin")
            if origin not in (None, f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}", f"http://{self.headers.get('Host', '')}", f"https://{self.headers.get('Host', '')}"):
                return self.reply(403, {"ok": False, "error": "오피스 화면에서만 할 수 있어요"})
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                d = json.loads(self.rfile.read(min(n, 2000)).decode("utf-8"))
                cur, pw = str(d.get("cur") or ""), str(d.get("pw") or "")
                if os.path.exists(PASS_FILE) and not pass_ok(cur):
                    time.sleep(1)
                    return self.reply(401, {"ok": False, "error": "지금 비밀번호가 맞지 않아요"})
                if d.get("clear"):
                    os.remove(PASS_FILE)
                    with PASS_LOCK:
                        PASS_SESS.clear()
                    pass_log(self.client_address[0], "비밀번호 지움")
                    return self.reply(200, {"ok": True, "msg": "지웠어요. 이제 비밀번호 주소는 아무도 못 들어가요."})
                if len(pw) < 8 or len(pw) > 200:
                    return self.reply(400, {"ok": False, "error": "8자 이상으로 넣어 주세요"})
                pass_set(pw)
                pass_log(self.client_address[0], "비밀번호 새로 정함")
                return self.reply(200, {"ok": True, "msg": "저장했어요. 들어와 있던 사람도 새 비밀번호로 다시 들어와야 해요."})
            except Exception as e:
                return self.reply(400, {"ok": False, "error": str(e)})
        return _sj073_post0(self)

    Handler.do_GET, Handler.do_POST = _sj073_get, _sj073_post

    class PassHandler(Handler):
        """:10000 (127.0.0.1:8767) 으로 들어온 접속 — 비밀번호 모드"""

        def _ip(self):
            return (self.headers.get("X-Forwarded-For") or self.client_address[0] or "").split(",")[0].strip()

        def _sess(self):
            raw = self.headers.get("Cookie", "")
            for part in raw.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "po_pub" and v:
                    h, now = sess_hash(v), time.time()
                    with PASS_LOCK:
                        s = PASS_SESS.get(h)
                        if s and now - s[0] < PASS_MAXAGE:
                            s[1] = now
                            return True
                        PASS_SESS.pop(h, None)
            return False

        def kind(self):
            return "phone" if self._sess() else None   # 비밀번호로 들어온 사람 = 테일넷 폰과 똑같이 (이 PC(local) 대접은 절대 안 함)

        def owner_ok(self):
            return False   # 설정·사업시스템 화면(주인 기기 전용)은 그대로 막힘

        def device_key(self):
            return "pub:" + self._ip()

        def _page(self, code, msg, inp=True, err=""):
            return self.html(code, PASS_PAGE.replace("__MSG__", msg).replace("__INPUT__", PASS_INPUT.replace("__ERR__", err) if inp else ""),
                             {"Cache-Control": "no-store"})

        def gate(self):
            path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            ip = self._ip()
            if path.startswith("/slack-setup") or path in ("/api/slack-setup", "/public-pass", "/api/public-pass", "/login"):
                pass_log(ip, f"막음 {self.command} {path}")
                self.html(403, "<h3>여기서는 열 수 없어요.</h3>")
                return False
            if not os.path.exists(PUBLIC_FLAG):
                self._page(403, "지금은 공개가 꺼져 있어요.", False)
                return False
            if not os.path.exists(PASS_FILE):
                self._page(403, "비밀번호가 아직 정해지지 않아 잠겨 있어요.", False)
                return False
            if self._sess():
                if not re.search(r"\.(png|webp|jpg|jpeg|gif|svg|ico|css|js|woff2?)$", path, re.I) and path not in ("/api/wait", "/api/history", "/api/ping"):
                    k = (ip, self.command, path)
                    if time.time() - PASS_SEEN.get(k, 0) > 60:
                        PASS_SEEN[k] = time.time()
                        pass_log(ip, f"{self.command} {path}")
                return True
            if path.startswith("/api/"):
                self.reply(401, {"ok": False, "error": "비밀번호를 넣고 들어와 주세요"})
            else:
                pass_log(ip, f"비밀번호 화면 {path}")
                self._page(200, "비밀번호를 넣어 주세요")
            return False

        def do_login(self):
            return self.html(403, "<h3>여기서는 열 수 없어요.</h3>")

        def do_HEAD(self):
            if not self.gate():
                return
            return Handler.do_HEAD(self)

        def do_POST(self):
            if len(PASS_FAIL) > 2000:
                with PASS_LOCK:
                    PASS_FAIL.clear()
            if urllib.parse.urlparse(self.path).path == "/pass-login":
                return self._login()
            return Handler.do_POST(self)

        def _login(self):
            ip = self._ip()
            if not os.path.exists(PUBLIC_FLAG):
                return self._page(403, "지금은 공개가 꺼져 있어요.", False)
            if not os.path.exists(PASS_FILE):
                return self._page(403, "비밀번호가 아직 정해지지 않아 잠겨 있어요.", False)
            with PASS_LOCK:
                f = PASS_FAIL.setdefault(ip, [0, 0])
                locked = time.time() < f[1]
            if locked:
                pass_log(ip, "막힌 주소에서 다시 시도")
                return self._page(429, "여러 번 틀려서 10분 동안 막혔어요.", False)
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                pw = (urllib.parse.parse_qs(self.rfile.read(min(n, 1000)).decode("utf-8")).get("pw") or [""])[0]
            except Exception:
                pw = ""
            if pass_ok(pw):
                tok = secrets.token_urlsafe(32)
                with PASS_LOCK:
                    PASS_FAIL.pop(ip, None)
                    if len(PASS_SESS) > 200:
                        for h in sorted(PASS_SESS, key=lambda h: PASS_SESS[h][1])[:100]:
                            PASS_SESS.pop(h, None)
                    PASS_SESS[sess_hash(tok)] = [time.time(), time.time(), ip]
                pass_log(ip, "로그인 성공")
                return self.html(303, "", {"Location": "/", "Cache-Control": "no-store",
                                           "Set-Cookie": f"po_pub={tok}; Path=/; HttpOnly; Secure; SameSite=Strict"})   # Max-Age 없음 = 창 닫으면 끝
            time.sleep(1)
            with PASS_LOCK:
                f = PASS_FAIL.setdefault(ip, [0, 0])
                f[0] += 1
                if f[0] >= 5:
                    f[0], f[1] = 0, time.time() + 600
                left = 5 - f[0] if f[1] < time.time() else 0
            pass_log(ip, "로그인 실패" + (" → 10분 막음" if left == 0 else ""))
            if left == 0:
                return self._page(429, "여러 번 틀려서 10분 동안 막혔어요.", False)
            return self._page(200, "비밀번호를 넣어 주세요", True, f'<div class="e">비밀번호가 맞지 않아요. ({left}번 남음)</div>')

    def start_pass_server():
        def _run():
            for _ in range(60):   # 다시 켜질 때 앞 서버가 문을 놓을 때까지 기다림
                try:
                    ps = Server(("127.0.0.1", PASS_PORT), PassHandler)
                    break
                except OSError:
                    time.sleep(1)
            else:
                print("비밀번호 주소 문(127.0.0.1:%d)을 못 열었어요" % PASS_PORT)
                return
            print(f"비밀번호 주소 문: http://127.0.0.1:{PASS_PORT}/ (공개 :10000 → 여기)")
            ps.serve_forever()
        threading.Thread(target=_run, daemon=True).start()

    if __name__ == "__main__" and not any(a in sys.argv for a in ("--set-pin", "--set-edit-pin")):
        start_pass_server()


NOWIN7_ON = True  # SJ-047: 서버가 켜질 때 부르는 tailscale 명령을 창 없이 실행 (끄려면 False)


def tailscale_ip():
    import subprocess
    for exe in ("tailscale", r"C:\Program Files\Tailscale\tailscale.exe"):
        try:
            out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5,
                                 creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if NOWIN7_ON else 0)).stdout.strip()  # SJ-047 창 안 뜨게
            if out:
                return out.splitlines()[0]
        except Exception:
            pass
    return ""


# ===== SJ-140 · SJ-141 시작 (12-06 회장님 「전체 받아 놓고 … 바뀐 것만」 · 「사옥 상태는 바뀌었을 때만」 · 「현황판 … 답장이랑 누구한테 보냈다 이런 것들만 바뀔 거야」)
#   SJ-140 (FILE140_ON): 사옥 상태·설정 파일 8개의 바뀐 시각을 1초마다 봄 → 바뀌면 새 글 알림 길(/api/wait)을 깨우고, /api/wait 답에 files(파일별 바뀐 시각)를 붙여 줌
#           화면은 바뀐 파일만 다시 받음 (10분 확인 같은 주기 받기 없음)
#   SJ-141 (SALES141_ON): /api/sales-status?h=지난번값 → 서버가 새로 모아 비교해 같으면 same, 다르면 바뀐 팀·칸만(patch) 보냄 · h 없으면 원래대로 통째
#   되돌리기: FILE140_ON = False · SALES141_ON = False (원래대로)
FILE140_ON = True
SALES141_ON = False   # 복제본
FILE140_NAMES = ["data.js", "kakao.json", "team_work.json", "team_systems.json", "coach_todo.json", "room_cmds.json", "menu_cfg.json", "imgbtn79.json"]
FILE140 = {}


def _file140_scan():
    out = {}
    for n in FILE140_NAMES:
        try:
            out[n] = str(os.stat(os.path.join(HERE, n)).st_mtime_ns)
        except Exception:
            out[n] = "0"
    return out


def _file140_loop():
    FILE140.update(_file140_scan())
    while True:
        time.sleep(1)
        try:
            cur = _file140_scan()
            if cur != FILE140:
                FILE140.clear()
                FILE140.update(cur)
                with VER_COND:
                    VER["n"] += 1
                    VER_COND.notify_all()
        except Exception as e:
            print("SJ-140 파일 바뀜 확인 오류:", e)


if FILE140_ON:
    threading.Thread(target=_file140_loop, daemon=True).start()

SALES141_SNAP = {}


def _sales141_h(o):
    import hashlib
    x = {k: v for k, v in (o or {}).items() if k != "now"}
    return hashlib.md5(json.dumps(x, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def sales141(qh):
    full = sales129_collect(save=True)
    h = _sales141_h(full)
    SALES141_SNAP[h] = full
    while len(SALES141_SNAP) > 12:
        SALES141_SNAP.pop(next(iter(SALES141_SNAP)))
    if qh == h:
        return {"ok": True, "same": 1, "h": h, "now": full.get("now")}
    old = SALES141_SNAP.get(qh)
    if not old or not isinstance(old.get("teams"), list) or len(old.get("teams")) != len(full.get("teams") or []):
        return dict(full, h=h)
    tm = {str(i): t for i, t in enumerate(full.get("teams") or []) if old["teams"][i] != t}
    st = {k: v for k, v in full.items() if k not in ("teams", "now") and old.get(k) != v}
    return {"ok": True, "h": h, "now": full.get("now"), "patch": {"teams": tm, "set": st}}
# ===== SJ-140 · SJ-141 끝


# ===== SJ-136 시작 (12-06 회장님 「타임트리는 일정 누를 때만 바뀐 것 가져오고, 일정 받기 누르면 전체 받는 거」) (스위치 TT136_ON)
#   /api/tt136?rv=화면이_받아둔_번호 → 서버가 자동 프로그램(사옥\타임트리받기.mjs, ego 브라우저 로그인 창 안에서 읽기만)으로 「바뀐 것만」 받아 합쳐 둠
#   여러 기기가 같이 눌러도 한 번만 받음(받는 중이면 그 결과를 같이 씀) · 10초 안에 다시 누르면 받아 둔 것만 줌
#   받은 것 = 추가·수정된 일정 · 지운 일정(지운 시각 표시) · 새 댓글·사진 → 화면이 받아 둔 일정에 덧붙이기·고치기·지우기
#   로그인이 풀리면 login=false → 화면 일정 머리에 「타임트리 다시 로그인 필요」 · 비밀번호는 다루지 않음
#   「일정 받기」(전체 받기)는 원래대로 · 되돌리기: TT136_ON = False
TT136_ON = False   # 복제본: 타임트리는 나중에
TT136_GAP = 10
TT136_PROG = os.path.join(HERE, "타임트리받기.mjs")
TT136_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or HERE, "saok_cache")
TT136_FILE = os.path.join(TT136_DIR, "tt136.json")
TT136_OUT = os.path.join(TT136_DIR, "tt136_out.json")
TT136 = {"lock": threading.Lock(), "busy": None, "st": None}


def _tt136_state():
    if TT136["st"] is None:
        st = _load(TT136_FILE, {}) if os.path.exists(TT136_FILE) else {}
        if not isinstance(st, dict):
            st = {}
        st.setdefault("rv", 0)
        st.setdefault("items", {})
        TT136["st"] = st
    return TT136["st"]


def _tt136_run():
    """자동 프로그램 한 번 돌리기 (읽기만)"""
    import shutil
    import subprocess
    import urllib.parse
    st = _tt136_state()
    ego = shutil.which("ego-browser") or os.path.join(os.path.expanduser("~"), ".local", "share", "ego", "active_version_dir", "ego-browser.exe")
    inp = {"space": st.get("space"), "since": st.get("since"), "actAt": st.get("actAt"), "out": TT136_OUT.replace("\\", "/")}
    url = "file:///" + urllib.parse.quote(TT136_PROG.replace("\\", "/"), safe="/:")
    code = "globalThis.TT136_IN=" + json.dumps(inp) + ";await import('" + url + "')"
    os.makedirs(TT136_DIR, exist_ok=True)
    try:
        os.remove(TT136_OUT)
    except Exception:
        pass
    t0 = time.time()
    try:
        subprocess.run([ego, "nodejs", "-e", code], capture_output=True, timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with open(TT136_OUT, encoding="utf-8") as f:
            o = json.load(f)
    except Exception as e:
        o = {"ok": False, "err": str(e)[:200]}
    st["at"] = time.time()
    st["sec"] = round(st["at"] - t0, 2)
    if o.get("space"):
        st["space"] = o["space"]
    if o.get("login") is not None:
        st["login"] = bool(o["login"])
    st["err"] = "" if o.get("ok") else (o.get("err") or "못 받음")
    if o.get("ok") and o.get("login"):
        items = st["items"]
        n = 0
        for x in o.get("ev") or []:
            eid = (x.get("e") or {}).get("id") or x.get("id")
            if not eid:
                continue
            old = items.get(eid) or {}
            if old.get("u") == x.get("u") and bool(old.get("del")) == bool(x.get("del")):
                continue
            st["rv"] += 1
            it = {"rv": st["rv"], "u": x.get("u") or 0}
            if x.get("del"):
                it["del"] = 1
            else:
                it["e"] = x["e"]
                if "cm" in old:
                    it["cm"] = old["cm"]
            items[eid] = it
            n += 1
        for c in o.get("cm") or []:
            eid = c.get("id")
            old = items.get(eid) or {}
            if "cm" in old and old["cm"] == c.get("last"):
                continue
            st["rv"] += 1
            it = dict(old)
            it.update({"rv": st["rv"], "cm": c.get("last"), "cu": c.get("u") or 0})
            it.setdefault("u", 0)
            items[eid] = it
            n += 1
        if o.get("since"):
            st["since"] = o["since"]
        if o.get("actAt"):
            st["actAt"] = o["actAt"]
        if o.get("labels"):
            st["labels"] = o["labels"]
        if len(items) > 800:   # 오래된 것부터 정리 (화면은 「일정 받기」 전체 받기로 다시 맞춰짐)
            for k in sorted(items, key=lambda k: items[k].get("rv", 0))[:len(items) - 800]:
                items.pop(k, None)
        st["last_n"] = n
    try:
        tmp = TT136_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, TT136_FILE)
    except Exception as e:
        print("SJ-136 저장 오류:", e)


def tt136_get(q):
    qs = urllib.parse.parse_qs(q or "")
    try:
        rv = int((qs.get("rv") or ["0"])[0] or 0)
    except Exception:
        rv = 0
    st = _tt136_state()
    ev = None
    with TT136["lock"]:
        if TT136["busy"] is not None:
            ev = TT136["busy"]   # 다른 기기가 받는 중 → 그 결과를 같이 씀
            mine = False
        elif time.time() - (st.get("at") or 0) >= TT136_GAP:
            ev = TT136["busy"] = threading.Event()
            mine = True
        else:
            mine = False
    if ev is not None and mine:
        try:
            _tt136_run()
        finally:
            with TT136["lock"]:
                TT136["busy"] = None
            ev.set()
    elif ev is not None:
        ev.wait(45)
    items = st.get("items") or {}
    if rv > st.get("rv", 0):
        rv = 0   # 서버 기록이 새로 시작됨 → 처음부터
    ch = {k: v for k, v in items.items() if v.get("rv", 0) > rv}
    return {"ok": True, "rv": st.get("rv", 0), "full": rv == 0, "items": ch, "login": st.get("login"), "at": st.get("at"),
            "sec": st.get("sec"), "err": st.get("err") or "", "labels": st.get("labels") if rv == 0 else None}
# ===== SJ-136 끝


# ===== SJ-143 시작 (12-06 회장님 「세일즈 현황 있잖아. 1분에 한 번 말고, 세일즈 하는 그 카카오 방 상황을 로그로 받을 수 있잖아 … 실시간 반영하면 되는 거 아니야?」) (스위치 SALES143_ON)
#   이 PC 카톡 자동화 기록 파일(카카오\로그기록 오늘 파일 · 지속세일즈\data · 지속세일즈\config.json · 그룹명단\가져온날.json)이 바뀌는 순간을 1초마다 폴더 목록으로만 봄(파일을 열지 않음)
#   → 바뀌면 SJ-140 「바뀜 알림」(files 의 sales143)으로 화면에 알림 → 화면이 그때만 현황을 받음
#   현황의 이 PC 칸(pc)은 8781 대신 그 기록 파일을 직접 읽어 만듦(읽기만 · 다른 프로그램이 쓰거나 바꾸는 것을 막지 않게 「모두 허용」으로 열고 바로 닫음 · 8781 이 켜져 있어도 같은 값)
#   카톡·카톡 자동화 프로그램은 실행·설정·보내기 하지 않음 · 되돌리기: SALES143_ON = False
SALES143_ON = False   # 복제본
SALES143 = {"mt": 0}
SALES143_ROOT = os.path.join(os.path.dirname(HERE), "컴퓨터 자동화 시스템", "1인기업 자동화_v2_어사이드")


def _read143(path):
    """다른 프로그램이 쓰는 중이어도 막지 않게 읽기(공유: 읽기·쓰기·지우기 모두 허용)"""
    if os.name != "nt":
        with open(path, "rb") as f:
            return f.read()
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = k.CreateFileW(path, 0x80000000, 0x7, None, 3, 0x80, None)
    if h in (None, wintypes.HANDLE(-1).value) or h == ctypes.c_void_p(-1).value:
        raise FileNotFoundError(path)
    try:
        out = bytearray()
        buf = ctypes.create_string_buffer(65536)
        n = wintypes.DWORD()
        while True:
            if not k.ReadFile(h, buf, 65536, ctypes.byref(n), None) or n.value == 0:
                break
            out += buf.raw[:n.value]
        return bytes(out)
    finally:
        k.CloseHandle(h)


def _json143(path, d=None):
    try:
        return json.loads(_read143(path).decode("utf-8-sig"))
    except Exception:
        return d


def _sig143():
    """기록 파일들의 이름·크기·바뀐 시각 (폴더 목록만 봄)"""
    t = time.localtime()
    day = "%d년 %02d월 %02d일" % (t.tm_year, t.tm_mon, t.tm_mday)
    parts = []
    mt = 0
    for sub, keep in (("카카오\\로그기록", lambda n: n.startswith(day)), ("지속세일즈\\data", lambda n: n.endswith(".json")),
                      ("지속세일즈", lambda n: n == "config.json"), ("그룹명단", lambda n: n == "가져온날.json")):
        try:
            with os.scandir(os.path.join(SALES143_ROOT, sub)) as it:
                for e in it:
                    if e.is_file() and keep(e.name):
                        st = e.stat()
                        parts.append("%s/%s:%d:%d" % (sub, e.name, st.st_size, st.st_mtime_ns))
                        mt = max(mt, st.st_mtime)
        except Exception:
            pass
    SALES143["mt"] = mt
    import hashlib
    return hashlib.md5("|".join(sorted(parts)).encode("utf-8")).hexdigest()[:12]


def sales143_pc():
    """이 PC 현황 숫자 = 현황보고.py 와 같은 계산을 기록 파일 읽기만으로"""
    from datetime import date
    R, JS = SALES143_ROOT, os.path.join(SALES143_ROOT, "지속세일즈")
    t = date.today().isoformat()
    info = _json143(os.path.join(R, "PC정보.json"), {}) or {}
    om = _json143(os.path.join(JS, "data", "오늘모드.json"), {}) or {}
    om = om if om.get("date") == t else {}
    pick = _json143(os.path.join(JS, "data", "발송모드.json"), {}) or {}
    rec = _json143(os.path.join(JS, "data", "기록.json"), {}) or {}
    day = (rec.get("days") or {}).get(t, {}) or {}
    cfg = _json143(os.path.join(JS, "config.json"), {}) or {}
    tg = _json143(os.path.join(JS, "data", "대상_%s.json" % date.today().strftime("%Y%m%d")), {}) or {}
    grec = (_json143(os.path.join(R, "그룹명단", "가져온날.json"), {}) or {}).get(t) or {}
    ok = fail = 0
    tt = time.localtime()
    pre = "%d년 %02d월 %02d일" % (tt.tm_year, tt.tm_mon, tt.tm_mday)
    d = os.path.join(R, "카카오", "로그기록")
    try:
        for n in sorted(os.listdir(d)):
            if n.startswith(pre) and n.endswith(".txt"):
                for l in _read143(os.path.join(d, n)).decode("utf-8", "replace").splitlines():
                    if "발송 완료" in l or ("✅" in l and "완료" in l):
                        ok += 1
                    if "실패" in l or "❌" in l:
                        fail += 1
    except Exception:
        pass
    return {"ok": True, "live": True, "pc": info.get("슬랙방"), "today": t,
            "발송모드": pick.get("mode") if pick.get("date") == t else None, "추천": om.get("추천") or om.get("mode"),
            "명단_오늘": {"count": grec.get("count", 0)}, "보냄_카톡": ok, "실패_카톡": fail,
            "지속_보냄": day.get("sent", 0), "지속_한도": om.get("지속_한도", cfg.get("하루_최대", 20)),
            "지속_대상": len(tg.get("대상", [])), "답장_필요": len(tg.get("답장", [])), "신규": None, "바뀐때": SALES143["mt"] or None}


_sales129_collect_orig143 = sales129_collect


def sales129_collect(save=True):
    r = _sales129_collect_orig143(save)
    if SALES143_ON:
        try:
            if os.path.isdir(SALES143_ROOT):
                r["pc"] = sales143_pc()
        except Exception as e:
            print("SJ-143 이 PC 현황 읽기 오류:", e)
    return r


_file140_scan_orig143 = _file140_scan


def _file140_scan():
    out = _file140_scan_orig143()
    if SALES143_ON:
        out["sales143"] = _sig143()
    return out
# ===== SJ-143 끝



# ===== SJ-154 시작 (12-07 회장님 「자체해서 테스트해서 성공하면 우리 운영에 일정이 있는 거 자체로 연결할 거야」 · PC 주소에서도 리더 타임) (스위치 CAL154_ON)
#   이 PC(127.0.0.1:8765)로 연 사옥에서 /cal/… 요청을 리더 타임(127.0.0.1:8790)으로 그대로 넘겨줌 → 사옥 일정 탭(SJ-LT)이 PC에서도 리더 타임 자료를 씀
#   이 PC(local)만 넘겨줌 · 폰·공개 주소는 테일스케일이 /cal 을 바로 리더 타임으로 보내므로 여기 안 옴 · 리더 타임이 꺼져 있으면 502 한 줄
#   PC에서는 http://127.0.0.1:8765/cal/ 에 한 번 입장(이름·입장 코드)해야 함(주소가 달라 쿠키 따로) · 되돌리기: CAL154_ON = False
CAL154_ON = False   # 복제본: 리더 타임 일정 앱 없음
CAL154_URL = "http://127.0.0.1:8790"
_sj154_get0, _sj154_post0 = Handler.do_GET, Handler.do_POST


def _sj154_proxy(self):
    import urllib.request as _ur, urllib.error as _ue
    n = int(self.headers.get("Content-Length", "0") or 0)
    body = self.rfile.read(min(n, 60 * 1024 * 1024)) if n else None
    req = _ur.Request(CAL154_URL + self.path, data=body, method=self.command)
    for k in ("Content-Type", "Cookie", "X-Token", "Accept", "User-Agent"):
        if self.headers.get(k):
            req.add_header(k, self.headers.get(k))
    try:
        r = _ur.urlopen(req, timeout=60)
        code, hdrs, data = r.status, r.headers, r.read()
    except _ue.HTTPError as e:
        code, hdrs, data = e.code, e.headers, e.read()
    except Exception as e:
        return self.reply(502, {"ok": False, "error": "리더 타임이 꺼져 있어요: " + str(e)[:80]})
    self.send_response(code)
    for k in ("Content-Type", "Set-Cookie", "Cache-Control", "Service-Worker-Allowed", "Location"):
        for v in (hdrs.get_all(k) or []):
            self.send_header(k, v)
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)


def _sj154_is(self):
    p = urllib.parse.urlparse(self.path).path
    return CAL154_ON and (p == "/cal" or p.startswith("/cal/")) and self.kind() == "local"


def _sj154_get(self):
    if _sj154_is(self):
        return _sj154_proxy(self)
    return _sj154_get0(self)


def _sj154_post(self):
    if _sj154_is(self):
        return _sj154_proxy(self)
    return _sj154_post0(self)


def _sj154_other(self):   # 리더 타임 고치기·지우기(PUT·DELETE) · 사옥 자체엔 이 둘이 없어서 /cal 만 받음
    if _sj154_is(self):
        return _sj154_proxy(self)
    self.send_error(405)


if CAL154_ON:
    Handler.do_GET, Handler.do_POST = _sj154_get, _sj154_post
    Handler.do_PUT = Handler.do_DELETE = _sj154_other
# ===== SJ-154 끝


# ===== SJ-155 시작 (12-07 그룹 창 점검 · 공개 주소 보기 전용(SJ-070)에서 사옥 화면이 안 쓰는 파일은 바깥에 안 보이게) (스위치 PUBHIDE155_ON)
#   지금: 공개 깃발이 있으면 바깥(테일넷 밖) GET 은 모두 통과 → server.py·slack_bridge.py·사옥_수정요청.json·백업\·점검결과\ 까지 로그인 없이 열림 (12-07 확인)
#   바꾼 뒤: 바깥 GET 중 아래만 404 · 사옥 화면이 쓰는 index.html·data.js·json·그림·/api/… 는 그대로 (이 PC·테일넷 기기·비밀번호 주소(:10000)는 상관없음)
#     막는 것: .py .pyc .md .bat .cmd .ps1 .log .txt .bak .tmp .mjs .orig 파일 · 백업\ 점검결과\ 시험\ __pycache__\ 폴더 · 사옥_수정요청.json · 점(.)으로 시작하는 것
#   coach_todo.json·business_system.json 은 사옥 화면(코칭 할 일·사업 시스템 칸)이 직접 읽음 → 막으면 바깥 화면의 그 칸이 빔 → PUBHIDE155_BIZ 로 따로 (기본 끔)
#   되돌리기: PUBHIDE155_ON = False
PUBHIDE155_ON = True
PUBHIDE155_BIZ = False   # True 면 coach_todo.json·business_system.json 도 바깥에서 막음 (바깥 화면 그 칸 빔)
_sj155_gate0 = Handler.gate
_SJ155_EXT = re.compile(r"\.(py|pyc|md|bat|cmd|ps1|log|txt|bak|tmp|mjs|orig)$", re.I)
_SJ155_DIRS = ("/백업/", "/점검결과/", "/시험/", "/__pycache__/")


def _sj155_gate(self):
    try:
        if PUBHIDE155_ON and self.command in ("GET", "HEAD") and self.kind() is None and os.path.exists(PUBLIC_FLAG):
            p = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            name = p.rsplit("/", 1)[-1]
            bad = bool(_SJ155_EXT.search(p)) or any(p.startswith(d) for d in _SJ155_DIRS) or name == "사옥_수정요청.json" or "/." in p
            if PUBHIDE155_BIZ and name in ("coach_todo.json", "business_system.json"):
                bad = True
            if bad:
                print(f"[공개 막음 SJ-155] {time.strftime('%H:%M:%S')} {p}")
                self.send_error(404)
                return False
    except Exception as e:
        print("SJ-155 오류:", e)
    return _sj155_gate0(self)


if PUBHIDE155_ON:
    Handler.gate = _sj155_gate
# ===== SJ-155 끝


# ===== SJ-164 시작 (12-07 회장님 「ㄱ」 = 그룹 창 추천안 1 · 공개 주소에서 카톡 방 글(고객 이름)이 로그인 없이 읽힘) (스위치 HISTGATE164_ON)
#   지금: 공개 깃발이 있으면 바깥(테일넷 밖) GET 은 모두 통과(SJ-070) → /api/history(방 글)·/kakao.json(방 이름·번호)이 누구에게나 열림
#   바꾼 뒤: 바깥 GET 중 이 두 길만 = TIME리더 입장 표(쿠키 caltok 이 리더TIME 입장 목록 sessions.json 에 있을 때)만 통과, 없으면 401
#     · 입장 목록은 읽기만 (%LOCALAPPDATA%\자체일정앱\sessions.json · 30초마다 다시 읽음)
#     · 이 PC·테일넷 폰(PIN)·비밀번호 문(:10000, 따로 문지기)은 그대로 · 사옥 화면의 다른 자료·그림은 그대로
#   되돌리기: HISTGATE164_ON = False
HISTGATE164_ON = False   # 복제본: 리더 타임 입장 확인 없음
_SJ164_PATHS = ("/api/history", "/kakao.json")
_SJ164_SESS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "자체일정앱", "sessions.json")
_SJ164_CACHE = {"t": 0.0, "m": 0.0, "keys": set()}
_sj164_gate0 = Handler.gate


def _sj164_toks():
    try:
        now = time.time()
        if now - _SJ164_CACHE["t"] > 30:
            _SJ164_CACHE["t"] = now
            m = os.path.getmtime(_SJ164_SESS)
            if m != _SJ164_CACHE["m"]:
                d = _load(_SJ164_SESS, {})
                _SJ164_CACHE["keys"] = set(d.keys()) if isinstance(d, dict) else set()
                _SJ164_CACHE["m"] = m
    except Exception as e:
        print("SJ-164 입장 목록 못 읽음:", e)
    return _SJ164_CACHE["keys"]


def _sj164_gate(self):
    try:
        if HISTGATE164_ON and self.command in ("GET", "HEAD") and self.kind() is None:
            p = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            if p in _SJ164_PATHS:
                tok = None
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == "caltok" and v:
                        tok = v
                if not (tok and tok in _sj164_toks()):
                    print(f"[공개 막음 SJ-164] {time.strftime('%H:%M:%S')} {p}")
                    self.reply(401, {"ok": False, "error": "TIME리더에 입장한 사람만 볼 수 있어요"})
                    return False
    except Exception as e:
        print("SJ-164 오류:", e)
    return _sj164_gate0(self)


if HISTGATE164_ON:
    Handler.gate = _sj164_gate
# ===== SJ-164 끝



# ===== 복제본 허가 (켜고 끄기 · 깃허브 허락 파일) =====
try:
    import 허가 as _LIC
except Exception:
    _LIC = None
_BLOCK_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>사옥</title>
<style>body{margin:0;font-family:"Malgun Gothic",system-ui,sans-serif;background:#2b2f36;color:#f6f4f0;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center}
.b{max-width:420px;padding:28px}h1{font-size:22px;margin:0 0 10px}p{color:#c9cdd3;line-height:1.7}</style></head>
<body><div class="b"><h1>사옥 사용이 멈췄어요</h1><p>관리자에게 문의해 주세요.<br>다시 사용하려면 인터넷에 연결된 상태에서 사용 허가가 필요해요.</p><p style="margin-top:18px;color:#8b9099;font-size:13px">이 기기 번호<br><b style="color:#f6f4f0;font-size:16px;letter-spacing:1px">__DID__</b><br>이 번호를 관리자에게 알려 주세요.</p></div></body></html>"""
_lic_gate0 = Handler.gate


def _lic_gate(self):
    try:
        if _LIC is not None and self.path.split("?",1)[0] == "/api/lic":
            import json as _j
            self.html(200, _j.dumps(_LIC.info(), ensure_ascii=False))
            return False
    except Exception:
        pass
    try:
        if _LIC is not None and not _LIC.ok():
            self.html(403, _BLOCK_HTML.replace("__DID__", getattr(_LIC, "DID", "")))
            return False
    except Exception:
        pass
    return _lic_gate0(self)


Handler.gate = _lic_gate
# ===== 복제본 허가 끝 =====


if __name__ == "__main__":
    if "--set-pin" in sys.argv:
        set_pin()
        sys.exit(0)
    if "--set-edit-pin" in sys.argv:
        set_edit_pin()
        sys.exit(0)
    # 0.0.0.0 에서 열지만, 이 PC와 Tailscale 기기 말고는 gate() 에서 모두 차단
    srv = Server(("0.0.0.0", PORT), Handler)
    ts = tailscale_ip()
    if ts:
        print(f"폰(Tailscale): http://{ts}:{PORT}/  " + ("(PIN 필요)" if os.path.exists(PIN_FILE) else "(PIN 없음 · Tailscale 기기는 바로 열림)"))
    # 복제본: 텔레그램 안 씀
    try:  # 슬랙 연결 (토큰이 저장된 PC에서만 켜짐). 이어받기 순서가 있으면 앞 PC가 살아 있을 때는 따라가기만
        import slack_bridge
        if PROXY["chain"] and not PROXY.get("fixed"):
            import urllib.request
            FAILOVER["me"] = next((i for i, c in enumerate(PROXY["chain"]) if ts and ts in c), None)

            def _alive(url):
                try:
                    with urllib.request.urlopen(url.rstrip("/") + "/api/ping", timeout=4) as r:
                        return json.load(r).get("ok")
                except Exception:
                    return False

            def _decide(first=False):
                me = FAILOVER["me"]
                ahead = PROXY["chain"][:me] if me is not None else PROXY["chain"]
                up = next((c for c in ahead if _alive(c)), None)
                if up:
                    FAILOVER["fails"] = 0
                    if FAILOVER["role"] != "follower":
                        print("주 사옥:", up, "→ 이 PC는 따라감")
                    FAILOVER["role"], PROXY["url"] = "follower", up
                    slack_bridge.become_follower()
                elif me is None:
                    PROXY["url"] = PROXY["chain"][0]  # 순서에 없는 PC: 첫 PC만 따라감
                else:
                    FAILOVER["fails"] += 1
                    if first or FAILOVER["fails"] >= 3:  # 앞 PC가 1분 동안 응답 없음 → 이어받기
                        if FAILOVER["role"] != "leader":
                            print("앞 PC 사옥이 응답하지 않아 이 PC가 슬랙 연결을 이어받음")
                        FAILOVER["role"], PROXY["url"] = "leader", None
                        slack_bridge.become_leader()

            def _loop():
                while True:
                    time.sleep(20)
                    try:
                        _decide()
                    except Exception as e:
                        print("이어받기 확인 오류:", e)
            slack_bridge.start(LIVE, live_bump, leader=False)
            _decide(first=True)
            threading.Thread(target=_loop, daemon=True).start()
        else:
            FAILOVER["role"] = "follower" if PROXY.get("url") else "leader"
            slack_bridge.start(LIVE, live_bump, leader=not PROXY.get("url"))
    except Exception as e:
        print("슬랙 연결 시작 오류:", e)
    print(f"사옥: http://localhost:{PORT}/   설정: http://localhost:{PORT}/설정.html")
    print("이 창을 닫으면 오피스 화면이 꺼집니다.")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}/")).start()

    # 자동 다시 켜기: 사옥 코드(.py)가 바뀌면(집·사무실 어디서 고쳐도 MYBOX로 같이 바뀜) 문법이 맞을 때만 스스로 다시 켬
    # → 집 사옥·사무실 사옥이 항상 같은 최신 코드로 돌아감 (화면 index.html은 새로고침만 하면 됨)
    WATCH = [os.path.join(HERE, n) for n in ("사옥서버.py", "slack_bridge.py", "collector.py")]
    RESTART = {"go": False}

    def _mt():
        return {p: (os.path.getmtime(p) if os.path.exists(p) else 0) for p in WATCH}

    def _watch():
        import ast
        base = _mt()
        while True:
            time.sleep(4)
            cur = _mt()
            if cur == base:
                continue
            time.sleep(3)  # MYBOX가 파일을 다 받을 때까지 잠깐 기다림
            if _mt() != cur:
                continue
            try:
                for p in WATCH:
                    if os.path.exists(p):
                        with open(p, encoding="utf-8") as f:
                            ast.parse(f.read())
            except Exception as e:
                print("코드가 바뀌었지만 문법 오류라 다시 켜지 않음:", e)
                base = cur
                continue
            print("사옥 코드가 바뀌어 다시 켭니다")
            RESTART["go"] = True
            srv.shutdown()
            return
    threading.Thread(target=_watch, daemon=True).start()
    srv.serve_forever()
    if RESTART["go"]:
        import subprocess
        srv.server_close()
        args = [sys.executable] + sys.argv + ([] if "--no-browser" in sys.argv else ["--no-browser"])
        subprocess.Popen(args, cwd=HERE, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
        os._exit(0)
