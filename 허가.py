# 허가.py — 복제본 켜고 끄기 (깃허브 허락 파일) · 회장님이 끄면 멈춤, 켜면 다시. 1시간마다 확인
# 허락 주소(allowUrl)가 없으면(원본·시험) 늘 켜짐. 되돌리기: 사옥설정.json 에서 allowUrl 빼기
import json, os, sys, time, threading, hashlib, urllib.request, platform, uuid

HERE = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))


def _cfg():
    try:
        with open(os.path.join(HERE, "사옥설정.json"), encoding="utf-8-sig") as f:
            return json.load(f) or {}
    except Exception:
        return {}


CFG = _cfg()
# exe(frozen)로 돌 때는 끄기 주소를 프로그램 안에 숨겨 넣어 늘 걸리게 한다. 원본·시험(.py)은 비움.
_BAKED_URL = "https://gist.githubusercontent.com/70onemanwork-sketch/3c49b83787baf2c4b660191960086016/raw/%ED%97%88%EB%9D%BD.json" if getattr(sys, "frozen", False) else ""
URL = (CFG.get("allowUrl") or _BAKED_URL).strip()
GRACE = float(CFG.get("graceDays", 1)) * 86400   # 인터넷 끊겨도 봐주는 시간 (기본 하루)
PRIV = os.path.join(os.path.expanduser("~"), ".saok_clone")
STATE = os.path.join(PRIV, "허가상태.json")


def device_id():
    return hashlib.sha256(f"{uuid.getnode()}|{platform.node()}".encode()).hexdigest()[:16]


DID = device_id()
_mem = {"state": None, "last_ok": 0.0, "checked": 0.0}


def _load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            d = json.load(f)
        _mem["state"] = d.get("state")
        _mem["last_ok"] = float(d.get("last_ok") or 0)
    except Exception:
        pass


def _save_state():
    try:
        os.makedirs(PRIV, exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"state": _mem["state"], "last_ok": _mem["last_ok"], "device": DID}, f, ensure_ascii=False)
        os.replace(tmp, STATE)
    except Exception:
        pass


_load_state()


def _fetch():
    req = urllib.request.Request(URL + ("&" if "?" in URL else "?") + "t=" + str(int(time.time())),
                                 headers={"Cache-Control": "no-cache", "User-Agent": "saok"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.load(r)
    ent = (d.get("devices") or {}).get(DID)
    st = ent.get("state") if isinstance(ent, dict) else ent
    if st not in ("on", "off"):
        st = d.get("default", "off")
    return "on" if st == "on" else "off"


def refresh():
    try:
        st = _fetch()
        _mem["state"], _mem["last_ok"] = st, time.time()
        _save_state()
    except Exception:
        pass
    _mem["checked"] = time.time()


def ok():
    if not URL:
        return True                              # 허락 주소 없음(원본·시험) → 늘 켜짐
    if _mem["checked"] == 0:
        refresh()
    st = _mem["state"]
    if st == "off":
        return False                             # 꺼짐을 보면 멈춤 (다시 켜면 다음 확인 때 on)
    if st == "on":
        return (time.time() - _mem["last_ok"]) <= GRACE   # 인터넷 끊고 하루 넘기면 멈춤
    return False                                 # 아직 한 번도 확인 못 함 → 멈춤


def _loop():
    while True:
        time.sleep(3600)
        refresh()


if URL:
    threading.Thread(target=_loop, daemon=True).start()
