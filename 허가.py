# 허가.py — 복제본 켜고 끄기 (깃허브 허락 파일) · 회장님이 끄면 멈춤, 켜면 다시. 1시간마다 확인
# 허락 주소(allowUrl)가 없으면(원본·시험) 늘 켜짐. 되돌리기: 사옥설정.json 에서 allowUrl 빼기
import json, os, sys, time, threading, hashlib, urllib.request, platform, uuid, subprocess, re, ssl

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


def _hw_uuid():
    # OS 가 주는 '안 바뀌는 하드웨어 고정값'. 맥=IOPlatformUUID, 윈도우=MachineGuid, 리눅스=machine-id
    try:
        s = platform.system()
        if s == "Darwin":
            out = subprocess.check_output(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                                          stderr=subprocess.DEVNULL).decode("utf-8", "ignore")
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
            return m.group(1) if m else ""
        if s == "Windows":
            try:
                import winreg
                k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
                v, _ = winreg.QueryValueEx(k, "MachineGuid")
                winreg.CloseKey(k)
                if v:
                    return v
            except Exception:
                pass
            out = subprocess.check_output(["wmic", "csproduct", "get", "uuid"],
                                          stderr=subprocess.DEVNULL).decode("utf-8", "ignore")
            vals = [x.strip() for x in out.splitlines() if x.strip() and "UUID" not in x.upper()]
            return vals[0] if vals else ""
        for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            if os.path.exists(p):
                return open(p, encoding="utf-8", errors="ignore").read().strip()
    except Exception:
        pass
    return ""


def device_id():
    # 한 번 정해지면 안 바뀌게 한다. ① 저장된 값 → ② OS 하드웨어 고정값 → ③ 그래도 없으면 새로 만들어 저장.
    idf = os.path.join(PRIV, "기기번호.txt")
    try:
        if os.path.exists(idf):
            v = open(idf, encoding="utf-8").read().strip()
            if v:
                return v
    except Exception:
        pass
    hw = _hw_uuid()
    if hw:
        v = hashlib.sha256(("hw|" + hw).encode()).hexdigest()[:16]
    else:
        v = hashlib.sha256((str(uuid.getnode()) + "|" + platform.node() + "|" + uuid.uuid4().hex).encode()).hexdigest()[:16]
    try:
        os.makedirs(PRIV, exist_ok=True)
        with open(idf, "w", encoding="utf-8") as f:
            f.write(v)
    except Exception:
        pass
    return v


DID = device_id()
_mem = {"state": None, "last_ok": 0.0, "checked": 0.0, "err": ""}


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


def _ssl_ctx():
    # 묶은 맥/윈도우 프로그램은 인증서가 안 들어가 https 가 실패하는 일이 흔하다.
    # ① certifi 인증서로 정상 확인 → ② 기본 → ③ 그래도 안 되면 확인 생략(공개 파일이라 안전).
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        try:
            return ssl.create_default_context()
        except Exception:
            return None


_SSLCTX = _ssl_ctx()


def _urlopen(u):
    req = urllib.request.Request(u, headers={"Cache-Control": "no-cache", "User-Agent": "saok"})
    try:
        return urllib.request.urlopen(req, timeout=15, context=_SSLCTX)
    except Exception:
        # 인증서 문제면 확인만 생략하고 다시 (공개 gist 라 내용 노출 걱정 없음)
        c = ssl.create_default_context()
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
        return urllib.request.urlopen(req, timeout=15, context=c)


def _fetch():
    u = URL + ("&" if "?" in URL else "?") + "t=" + str(int(time.time()))
    with _urlopen(u) as r:
        d = json.load(r)
    ent = (d.get("devices") or {}).get(DID)
    st = ent.get("state") if isinstance(ent, dict) else ent
    if st not in ("on", "off"):
        st = d.get("default", "off")
    return "on" if st == "on" else "off"


def refresh():
    try:
        st = _fetch()
        _mem["state"], _mem["last_ok"], _mem["err"] = st, time.time(), ""
        _save_state()
    except Exception as e:
        _mem["err"] = repr(e)
    _mem["checked"] = time.time()


def info():
    # 진단용. 막혔을 때 왜 막혔는지 보기 위함.
    return {"device": DID, "state": _mem["state"], "last_ok": _mem["last_ok"],
            "checked": _mem["checked"], "err": _mem["err"], "url": URL, "ok": ok()}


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
    # 켜져 있으면 1시간마다, 막혀 있으면(off·확인실패) 3분마다 확인 →
    # 회장님이 켜는 즉시 재시작 없이 저절로 열린다.
    while True:
        time.sleep(180 if _mem.get("state") != "on" else 3600)
        refresh()


if URL:
    threading.Thread(target=_loop, daemon=True).start()
