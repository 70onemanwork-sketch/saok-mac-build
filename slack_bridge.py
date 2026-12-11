# 열정그룹 사옥 ↔ 슬랙 연결
# - 사옥 화면의 "그룹|방"을 슬랙 채널에 짝지어(slack_rooms.json) 대화를 실시간으로 읽고 보냄
# - 보내는 글은 회장님 이름(슬랙 공식 '사용자 토큰')으로 올라가서 Aside가 사람 글로 받음
# - 실시간 수신은 슬랙 공식 Socket Mode (연결용 토큰). 토큰은 이 PC 전용 폴더(~/.saok_clone/slack.json)에만 저장
import json, os, re, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
PRIV = os.path.join(os.path.expanduser("~"), ".saok_clone")
CONF = os.path.join(PRIV, "slack.json")
ROOMS = os.path.join(HERE, "slack_rooms.json")

S = {"ready": {}, "error": {}, "me": {}, "users": {}, "clients": {}, "live": None, "bump": None, "max": 100}


def _load(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d


def conf():
    return _load(CONF, {"workspaces": {}})


def save_tokens(ws, user_token, app_token):
    ws = str(ws).strip()
    if ws not in ("열정그룹", "개인"):   # 복제본: 안쪽 이름표만 「열정그룹」(화면에는 안 보임)
        raise ValueError("워크스페이스 이름이 맞지 않아요")
    user_token, app_token = (user_token or "").strip(), (app_token or "").strip()
    if not user_token and not app_token:
        raise ValueError("토큰을 하나 이상 붙여 넣어 주세요")
    if user_token and not re.fullmatch(r"xoxp-[A-Za-z0-9-]{20,}", user_token):
        raise ValueError("첫 번째 칸은 xoxp-로 시작하는 User OAuth Token이에요")
    if app_token and not re.fullmatch(r"xapp-[A-Za-z0-9-]{20,}", app_token):
        raise ValueError("두 번째 칸은 xapp-로 시작하는 앱 연결 토큰이에요")
    c = conf()
    cur = c.setdefault("workspaces", {}).get(ws) or {}
    if user_token:
        from slack_sdk import WebClient
        who = WebClient(token=user_token).auth_test()  # 토큰이 맞는지 슬랙에 확인
        cur.update({"user_token": user_token, "team": who.get("team"), "user_id": who.get("user_id")})
    if app_token:
        cur["app_token"] = app_token
    c["workspaces"][ws] = cur
    os.makedirs(PRIV, exist_ok=True)
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONF)
    missing = [n for n, k in (("User OAuth Token(xoxp-)", "user_token"), ("앱 연결 토큰(xapp-)", "app_token")) if not cur.get(k)]
    if missing:
        return "저장됨 · 남은 것: " + ", ".join(missing)
    if not is_leader():  # 따라가는 PC: 토큰만 보관 (앞 PC가 꺼지면 그때 이 토큰으로 이어받음)
        return "두 토큰 모두 저장 · 대기 중 (앞 순서 PC가 꺼지면 이 PC가 이어받아요)"
    start_ws(ws)
    return "두 토큰 모두 저장 · 연결 완료 (" + str(cur.get("team") or ws) + ")"


# ---------- 방 연결 목록(slack_rooms.json) 보호 ----------
# 2026-12-01 사고: 여러 PC Aside가 동시에 새 방을 만들며 목록을 고치다가, 파일을 잠깐 못 읽은 순간 '빈 목록'으로 덮어써 61개 → 3개가 됨
# → 읽기 실패 시 빈 목록으로 쓰지 않음(다시 시도 후 멈춤) · 한 번에 하나만 고침 · 줄어드는 저장은 거부 · 저장 전 직전본 보관
ROOMS_LOCK = threading.RLock()
_ROOMS_GOOD = {"data": None}


def load_rooms():
    """고치기용 읽기: 못 읽으면 빈 목록을 주지 않고 오류 (빈 목록으로 덮어쓰는 사고 방지)"""
    err = None
    for _ in range(12):
        try:
            with open(ROOMS, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("rooms"), dict):
                _ROOMS_GOOD["data"] = d
                return d
        except Exception as e:
            err = e
        time.sleep(0.25)
    raise RuntimeError(f"방 연결 목록(slack_rooms.json)을 못 읽어서 저장을 멈췄어요: {err}")


def save_rooms(data, allow_shrink=False):
    with ROOMS_LOCK:
        try:
            cur = load_rooms()
        except Exception:
            cur = _ROOMS_GOOD["data"] or {"rooms": {}}
        if not allow_shrink and len(data.get("rooms", {})) < len(cur.get("rooms", {})):
            raise RuntimeError(f"방 연결 목록이 {len(cur['rooms'])}개 → {len(data['rooms'])}개로 줄어드는 저장이라 막았어요")
        try:
            with open(ROOMS + ".prev", "w", encoding="utf-8") as f:   # 직전본 보관
                json.dump(cur, f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        tmp = ROOMS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ROOMS)
        _ROOMS_GOOD["data"] = data


def rooms():
    try:
        return load_rooms().get("rooms", {})
    except Exception:
        return (_ROOMS_GOOD["data"] or {"rooms": {}}).get("rooms", {})   # 잠깐 못 읽어도 마지막 정상 목록으로


def _norm(s):
    s = str(s or "").replace("텔레그램", "슬랙")  # 방 이름이 '텔레그램 …' → '슬랙 …'으로 바뀐 것도 같은 방으로
    return re.sub(r"\s+", "", s).lower()


def room(group, topic):
    rs = rooms()
    r = rs.get(f"{group}|{topic}")
    if r:
        return r
    # 사옥 화면은 짧은 방 이름을 쓰기도 함 (예: '오늘의 사업' → '오늘의 사업현황'). 같은 그룹 안에서 하나만 맞으면 연결
    t = _norm(topic)
    if not t:
        return None
    hits = [v for k, v in rs.items() if k.split("|", 1)[0] == group and (t in _norm(k.split("|", 1)[1]) or _norm(k.split("|", 1)[1]) in t)]
    return hits[0] if len(hits) == 1 else None


def has_room(group, topic):
    r = room(group, topic)
    return bool(r and r.get("channel") and r.get("ws") in conf().get("workspaces", {}))


def _client(ws):
    from slack_sdk import WebClient
    if ws not in S["clients"]:
        S["clients"][ws] = WebClient(token=conf()["workspaces"][ws]["user_token"])
        try:  # SJ-006: 슬랙이 '잠깐 천천히'(ratelimited)라고 하면 기다렸다 다시 받기 → 대화가 비거나 답이 사라지지 않게
            from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler, ConnectionErrorRetryHandler
            S["clients"][ws].retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=3))
            S["clients"][ws].retry_handlers.append(ConnectionErrorRetryHandler(max_retry_count=2))
        except Exception as e:
            print("다시 받기 설정 오류:", e)
    return S["clients"][ws]


def _name(ws, uid):
    key = (ws, uid)
    if key not in S["users"]:
        try:
            u = _client(ws).users_info(user=uid)["user"]
            S["users"][key] = (u.get("profile", {}).get("display_name") or u.get("real_name") or u.get("name") or uid)
        except Exception:
            S["users"][key] = uid
    return S["users"][key]


# 슬랙은 이모지를 :이름: 으로 저장함 → 사옥 화면에서는 진짜 이모지로 보여 줌 (자주 쓰는 것)
EMOJI = {
    "white_check_mark": "✅", "heavy_check_mark": "✔️", "check": "✔️", "ballot_box_with_check": "☑️", "x": "❌", "negative_squared_cross_mark": "❎",
    "envelope_with_arrow": "📩", "envelope": "✉️", "incoming_envelope": "📨", "email": "📧", "mailbox": "📫", "memo": "📝", "pencil": "📝", "pencil2": "✏️",
    "date": "📅", "calendar": "📆", "spiral_calendar_pad": "🗓️", "clock1": "🕐", "alarm_clock": "⏰", "hourglass": "⌛", "hourglass_flowing_sand": "⏳", "stopwatch": "⏱️",
    "speech_balloon": "💬", "thought_balloon": "💭", "raising_hand": "🙋", "raised_hand": "✋", "wave": "👋", "pray": "🙏", "clap": "👏", "muscle": "💪",
    "compass": "🧭", "point_right": "👉", "point_left": "👈", "point_up": "☝️", "point_down": "👇", "arrow_right": "➡️", "arrow_left": "⬅️", "arrow_up": "⬆️", "arrow_down": "⬇️",
    "left_right_arrow": "↔️", "arrows_counterclockwise": "🔄", "repeat": "🔁", "fast_forward": "⏩",
    "thumbsup": "👍", "+1": "👍", "thumbsdown": "👎", "-1": "👎", "ok_hand": "👌", "eyes": "👀", "fire": "🔥", "star": "⭐", "star2": "🌟", "sparkles": "✨", "tada": "🎉", "rocket": "🚀",
    "warning": "⚠️", "rotating_light": "🚨", "exclamation": "❗", "heavy_exclamation_mark": "❗", "question": "❓", "grey_question": "❔", "bangbang": "‼️", "no_entry": "⛔", "no_entry_sign": "🚫",
    "bulb": "💡", "pushpin": "📌", "round_pushpin": "📍", "paperclip": "📎", "link": "🔗", "lock": "🔒", "unlock": "🔓", "key": "🔑", "mag": "🔍", "mag_right": "🔎",
    "bell": "🔔", "loudspeaker": "📢", "mega": "📣", "phone": "☎️", "telephone": "☎️", "telephone_receiver": "📞", "iphone": "📱", "computer": "💻", "desktop_computer": "🖥️",
    "camera": "📷", "camera_with_flash": "📸", "movie_camera": "🎥", "film_frames": "🎞️", "clapper": "🎬", "video_camera": "📹", "tv": "📺", "microphone": "🎤", "headphones": "🎧", "musical_note": "🎵", "art": "🎨", "frame_with_picture": "🖼️",
    "page_facing_up": "📄", "page_with_curl": "📃", "file_folder": "📁", "open_file_folder": "📂", "clipboard": "📋", "bookmark_tabs": "📑", "books": "📚", "book": "📖", "notebook": "📓", "newspaper": "📰",
    "bar_chart": "📊", "chart_with_upwards_trend": "📈", "chart_with_downwards_trend": "📉", "moneybag": "💰", "money_with_wings": "💸", "dollar": "💵", "credit_card": "💳", "receipt": "🧾", "gift": "🎁", "package": "📦", "shopping_trolley": "🛒",
    "house": "🏠", "office": "🏢", "school": "🏫", "car": "🚗", "airplane": "✈️",
    "smile": "😄", "smiley": "😃", "grinning": "😀", "blush": "😊", "slightly_smiling_face": "🙂", "joy": "😂", "sweat_smile": "😅", "wink": "😉", "heart_eyes": "😍", "thinking_face": "🤔", "sob": "😭", "cry": "😢", "pensive": "😔", "confused": "😕", "sweat": "😓", "scream": "😱", "rage": "😡", "sunglasses": "😎", "hugging_face": "🤗",
    "heart": "❤️", "orange_heart": "🧡", "yellow_heart": "💛", "green_heart": "💚", "blue_heart": "💙", "purple_heart": "💜", "100": "💯",
    "red_circle": "🔴", "large_orange_circle": "🟠", "large_yellow_circle": "🟡", "large_green_circle": "🟢", "large_blue_circle": "🔵", "white_circle": "⚪", "black_circle": "⚫", "small_blue_diamond": "🔹", "small_orange_diamond": "🔸", "large_blue_diamond": "🔷", "large_orange_diamond": "🔶",
    "one": "1️⃣", "two": "2️⃣", "three": "3️⃣", "four": "4️⃣", "five": "5️⃣", "six": "6️⃣", "seven": "7️⃣", "eight": "8️⃣", "nine": "9️⃣", "keycap_ten": "🔟", "new": "🆕", "ok": "🆗", "sos": "🆘", "information_source": "ℹ️",
    # 지침·텔레그램 기록에 실제로 쓰인 이모지 (2026-11-30 전수 확인)
    "brain": "🧠", "hearts": "♥️", "test_tube": "🧪", "black_right_pointing_double_triangle_with_vertical_bar": "⏭️", "next_track_button": "⏭️",
    "clock2": "🕑", "clock3": "🕒", "clock4": "🕓", "clock9": "🕘", "radio_button": "🔘", "confetti_ball": "🎊", "o": "⭕", "face_with_monocle": "🧐", "boom": "💥",
    "vertical_traffic_light": "🚦", "disappointed_relieved": "😥", "card_index_dividers": "🗂️", "girl": "👧", "boy": "👦", "first_place_medal": "🥇", "closed_book": "📕", "blue_book": "📘", "green_book": "📗",
    "writing_hand": "✍️", "calling": "📲", "convenience_store": "🏪", "jigsaw": "🧩", "shield": "🛡️", "money_mouth_face": "🤑", "no_bell": "🔕", "studio_microphone": "🎙️",
    "low_brightness": "🔅", "high_brightness": "🔆", "trident": "🔱", "fleur_de_lis": "⚜️", "hotel": "🏨", "triumph": "😤", "adult": "🧑", "broom": "🧹", "crescent_moon": "🌙", "mortar_board": "🎓",
    "flag-kr": "🇰🇷", "kr": "🇰🇷", "keyboard": "⌨️", "identification_card": "🪪", "bow": "🙇", "face_with_rolling_eyes": "🙄", "exploding_head": "🤯", "four_leaf_clover": "🍀",
    "speaking_head_in_silhouette": "🗣️", "printer": "🖨️", "triangular_ruler": "📐", "abc": "🔤", "zzz": "💤", "eye": "👁️", "double_vertical_bar": "⏸️", "label": "🏷️", "female_sign": "♀️", "male_sign": "♂️",
    "arrow_forward": "▶️", "arrow_backward": "◀️", "heavy_plus_sign": "➕", "heavy_minus_sign": "➖", "heavy_multiplication_x": "✖️", "black_small_square": "▪️", "white_small_square": "▫️",
    "small_red_triangle": "🔺", "small_red_triangle_down": "🔻", "grey_exclamation": "❕", "hash": "#️⃣", "heavy_heart_exclamation_mark_ornament": "❣️", "sparkle": "❇️", "eight_spoked_asterisk": "✳️",
    "skin-tone-2": "🏻", "skin-tone-3": "🏼", "skin-tone-4": "🏽", "skin-tone-5": "🏾", "skin-tone-6": "🏿",
    "hammer_and_wrench": "🛠️", "wrench": "🔧", "hammer": "🔨", "gear": "⚙️", "robot_face": "🤖", "zap": "⚡", "seedling": "🌱", "trophy": "🏆", "medal": "🏅", "dart": "🎯", "crown": "👑", "busts_in_silhouette": "👥", "bust_in_silhouette": "👤", "man": "👨", "woman": "👩", "family": "👪", "handshake": "🤝",
}


def _emoji(text):
    text = re.sub(r"::(skin-tone-[2-6]):", lambda x: EMOJI[x.group(1)], text)  # 피부색 (:wave::skin-tone-3:)
    return re.sub(r":([a-z0-9_+\-]+):", lambda x: EMOJI.get(x.group(1), x.group(0)), text)


def _dict(ws, m):
    me = conf()["workspaces"][ws].get("user_id")
    who = "me" if m.get("user") == me else ("bot" if m.get("bot_id") else "other")
    text = re.sub(r"<@(\w+)>", lambda x: "@" + _name(ws, x.group(1)), m.get("text") or "")  # 봇 호출 코드 → @이름
    text = re.sub(r"<(?:https?|mailto):[^|>]+\|([^>]*)>", r"\1", text)  # 슬랙 링크 표기 <주소|글> → 원래 글 (슬랙이 따옴표까지 링크로 먹는 경우가 있어 원래 글을 씀)
    text = re.sub(r"<((?:https?|mailto):[^>]+)>", r"\1", text)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")  # 슬랙이 바꿔 둔 기호 되돌림 (일정 JSON 등)
    if "TT_" not in text:  # 일정 데이터(JSON)는 그대로 둠
        text = _emoji(text)
    if who == "bot":  # SJ-004(12-01 회장님): 답 끝 「Worked for 3s · 모델」(걸린 시간·모델)은 사옥 대화창에 보이지 않게
        text = re.sub(r"\s*_?Worked for [0-9][0-9hms ]*(?:·[^\n]*)?_?\s*$", "", text).rstrip()
    files = m.get("files") or []
    d = {"id": m.get("ts"), "who": who, "text": text or ("[파일]" if files else ""), "at": int(float(m.get("ts", "0")))}
    if who == "other" and m.get("user"):
        d["name"] = _name(ws, m["user"])
    if files:
        f = files[0]
        mt = _mt(f)
        d["media"] = "photo" if mt.startswith("image/") else ("video" if mt.startswith("video/") else "file")
        d["fname"], d["link"] = f.get("name", ""), f.get("permalink", "")
        # SJ-175(12-11 회장님 「지금 보고 있는 피씨나 폰에서 받기」): 이 글의 파일 모두 기억 → 사옥에서 그 기기로 바로 받기
        fl = [(x.get("name") or f"파일{i+1}", x.get("url_private_download") or x.get("url_private")) for i, x in enumerate(files)]
        fl = [(n, u) for n, u in fl if u]
        if fl:
            S.setdefault("files", {})[m.get("ts")] = (ws, fl)
            d["fnames"] = [n for n, _ in fl]
        # SJ-002(12-01): 사옥 대화창 '사진 보기'용 — 이 글의 사진 주소를 기억(여러 장이면 모두)
        imgs = [x.get("url_private_download") or x.get("url_private") for x in files if _mt(x).startswith("image/")]
        imgs = [u for u in imgs if u]
        if imgs:
            S.setdefault("imgs", {})[m.get("ts")] = (ws, imgs)
            d["nimg"] = len(imgs)
        # 12-01 회장님: 영상도 채팅 안에서 (작게 줄여서) 보기 — 영상 주소 기억
        vids = [x.get("url_private_download") or x.get("url_private") for x in files if (x.get("mimetype") or "").startswith("video/")]
        vids = [u for u in vids if u]
        if vids:
            S.setdefault("vids", {})[m.get("ts")] = (ws, vids[0])
            d["media"], d["vid"] = "video", 1
    return d


def _mt(f):
    """SR-005(12-01 회장님): 봇이 올린 png·jpg가 종류 없이(파일로) 와도 사진으로 보이게 — 파일 이름·filetype으로도 판단"""
    mt = (f.get("mimetype") or "").lower()
    if mt.startswith(("image/", "video/")):
        return mt
    ext = ((f.get("filetype") or "") + " " + (f.get("name") or "").rsplit(".", 1)[-1]).lower().split()
    if any(e in ("png", "jpg", "jpeg", "gif", "webp", "bmp") for e in ext):
        return "image/png"
    return mt


def video_download(ts, dest, group=None, topic=None):
    """12-01: 사옥 대화창 영상 하나를 회장님 토큰으로 받아 dest 파일로 저장 (크기 큰 영상도 나눠 받음)"""
    import urllib.request, shutil
    hit = S.get("vids", {}).get(ts)
    if not hit and group and topic and has_room(group, topic):
        _fetch(room(group, topic))
        hit = S.get("vids", {}).get(ts)
    if not hit:
        raise ValueError("영상을 찾지 못했어요")
    ws, url = hit
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + conf()["workspaces"][ws]["user_token"]})
    with urllib.request.urlopen(req, timeout=120) as res, open(dest, "wb") as f:
        if "text/html" in (res.headers.get("Content-Type") or ""):
            raise ValueError("영상을 받지 못했어요")
        shutil.copyfileobj(res, f, 1024 * 256)
    return dest


def file_get(ts, idx=0, group=None, topic=None):
    """SJ-175: 사옥 대화창 파일 하나를 회장님 토큰으로 받아 (바이트, 이름, 종류)로 돌려줌 — 보고 있는 기기에 바로 저장용"""
    import urllib.request
    hit = S.get("files", {}).get(ts)
    if not hit and group and topic and has_room(group, topic):
        (globals().get("_fetch_orig142") or _fetch)(room(group, topic))  # 예전 글은 이어받기(SJ-142)에 안 들어 있어 한 번 전체로 받음
        hit = S.get("files", {}).get(ts)
    if not hit:
        raise ValueError("파일을 찾지 못했어요")
    ws, fl = hit
    name, url = fl[max(0, min(int(idx), len(fl) - 1))]
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + conf()["workspaces"][ws]["user_token"]})
    with urllib.request.urlopen(req, timeout=120) as res:
        ctype = (res.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip()
        b = res.read()
    if ctype.startswith("text/html") and b[:15].lower().startswith((b"<!doctype", b"<html")):
        raise ValueError("슬랙에서 파일을 받지 못했어요")
    return b, name, ctype


def photo(ts, idx=0, group=None, topic=None):
    """SJ-002: 사옥 대화창에서 누른 슬랙 사진 하나를 회장님 토큰으로 받아 (바이트, 종류)로 돌려줌"""
    import urllib.request
    hit = S.get("imgs", {}).get(ts)
    if not hit and group and topic and has_room(group, topic):
        _fetch(room(group, topic))  # 아직 안 받은 대화면 한 번 새로 받아 봄
        hit = S.get("imgs", {}).get(ts)
    if not hit:
        raise ValueError("사진을 찾지 못했어요")
    ws, urls = hit
    url = urls[max(0, min(int(idx), len(urls) - 1))]
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + conf()["workspaces"][ws]["user_token"]})
    with urllib.request.urlopen(req, timeout=40) as res:
        ctype = (res.headers.get("Content-Type") or "").split(";")[0].strip()
        b = res.read()
    if not ctype.startswith("image/"):  # SR-005: 종류 없이 온 사진은 내용 앞부분으로 확인
        ctype = "image/png" if b[:8] == b"\x89PNG\r\n\x1a\n" else ("image/jpeg" if b[:3] == b"\xff\xd8\xff" else ("image/gif" if b[:4] == b"GIF8" else ("image/webp" if b[8:12] == b"WEBP" else ctype)))
    if not ctype.startswith("image/"):
        raise ValueError("사진을 받지 못했어요")
    return b, ctype


def _key(channel):  # 채널 하나 = 대화 기록 하나 (사옥에서 짧은 이름으로 불러도 같은 기록)
    return ("slack", channel)


def _fetch(r):
    """슬랙에서 그 채널 대화를 새로 받아 화면 메모리에 넣음 (스레드 답글은 여러 개를 한꺼번에 받음)"""
    from concurrent.futures import ThreadPoolExecutor
    cl = _client(r["ws"])
    res = cl.conversations_history(channel=r["channel"], limit=S["max"])
    msgs = [m for m in res.get("messages", []) if m.get("type") == "message" and not m.get("subtype") in ("channel_join", "channel_purpose", "channel_topic")]
    msgs.reverse()

    def reps(m):
        if not m.get("reply_count"):
            return []
        rk = (r["channel"], m["ts"])
        try:
            got = cl.conversations_replies(channel=r["channel"], ts=m["ts"], limit=200)["messages"][1:]
            S.setdefault("reps", {})[rk] = got
            return got
        except Exception as e:
            print("스레드 읽기 오류:", e)
            return S.setdefault("reps", {}).get(rk, [])  # SJ-006: 못 받으면 지난번에 받은 답을 그대로 (답이 사라지지 않게)
    with ThreadPoolExecutor(6) as ex:
        allreps = list(ex.map(reps, msgs))
    out = []
    for m, rs in zip(msgs, allreps):  # 스레드 답글(Aside 답 등)도 대화에 이어서 보여줌
        out.append(_dict(r["ws"], m))
        for x in rs:
            out.append(_dict(r["ws"], x))
    # 이어 쓸 Aside 스레드를 미리 기억 → 첫 보내기도 슬랙에 다시 묻지 않음
    me = conf()["workspaces"][r["ws"]].get("user_id")
    thr = S.setdefault("thr", {})   # 통합(12-01): 이어 쓸 스레드는 '채널|봇'마다 따로 — 다른 PC 봇과 하던 스레드에 그룹 봇 지시를 이어 쓰지 않게
    for m in reversed(msgs):
        if m.get("user") == me and not m.get("subtype"):
            for b in set(m.get("reply_users") or []) | set(re.findall(r"<@(\w+)>", m.get("text") or "")):
                thr.setdefault(f"{r['channel']}|{b}", m["ts"])
    key = _key(r["channel"])
    # 12-01 회장님 "답변이 오다가 왜 없어져": 스레드 답글을 옛 스레드 자리에 끼우면 최근 60개 밖으로 밀려 사라져 보임 → 보낸 시간 순서로
    out.sort(key=lambda d: float(d.get("id") or 0))
    S["live"][key] = out[-S["max"]:]
    S["live"][("_at",) + key] = time.time()
    return S["live"][key]


def _refresh_bg(r):
    key = ("_busy",) + _key(r["channel"])
    if S["live"].get(key):
        return
    S["live"][key] = True

    def run():
        try:
            old = S["live"].get(_key(r["channel"]))
            new = _fetch(r)
            if old != new and S["bump"]:
                for k, v in rooms().items():
                    if v["channel"] == r["channel"]:
                        S["bump"](*k.split("|", 1))
                        break
        except Exception as e:
            print("대화 새로 받기 오류:", e)
        finally:
            S["live"][key] = False
    threading.Thread(target=run, daemon=True).start()


def history(group, topic, limit=40):
    """저장된 대화를 바로 돌려줌. 오래됐으면 뒤에서 새로 받고 다 받으면 화면에 알림 (기다리지 않음)"""
    r = room(group, topic)
    key = _key(r["channel"])
    live = S["live"]
    if key not in live:
        _fetch(r)
    elif time.time() - live.get(("_at",) + key, 0) > 300:
        _refresh_bg(r)
    return live[key][-limit:]


def _warm():
    """서버가 켜지면 모든 방 대화를 미리 받아 둠 → 처음 여는 방도 바로 보임"""
    time.sleep(2)
    for r in list(rooms().values()):
        if r.get("ws") in conf().get("workspaces", {}) and _key(r["channel"]) not in S["live"]:
            try:
                _fetch(r)
            except Exception as e:
                print("미리 받기 오류:", r.get("name"), e)
            time.sleep(0.3)
    print("슬랙 대화 미리 받기 끝:", len(rooms()), "개 방")


def _aside_id(ws, name="aside"):
    """그 방을 맡은 컴퓨터의 Aside 봇 (집=aside, 리더=asideleader, 그룹=asidegroup)"""
    key = f"aside_{ws}_{name}"
    if not S.get(key):
        S[key] = None
        for m in _client(ws).users_list(limit=500)["members"]:
            if m.get("is_bot") and not m.get("deleted") and name in (m.get("name", "").lower(), (m.get("real_name") or "").lower(), (m.get("profile", {}).get("display_name") or "").lower()):
                S[key] = m["id"]
    return S[key]


def send(group, topic, text, images=None):
    r = room(group, topic)
    cl = _client(r["ws"])
    aid = _aside_id(r["ws"], room_bot(group, topic))
    if aid:  # '@Aside' 라고 쓰면 슬랙 정식 호출로 바꿈 (Aside가 받아서 답함)
        text = re.sub(r"@aside\b", f"<@{aid}>", text, flags=re.I)
    # 텔레그램 방처럼: 이 방에 Aside와 이어 오던 대화(스레드)가 있으면 거기에 이어서 보냄
    thread = None
    thr = S.setdefault("thr", {})  # 채널별로 이어 쓰는 Aside 스레드 (매번 슬랙에 묻지 않아 빠름)
    tkey = f"{r['channel']}|{aid}"   # 이 봇과 하던 스레드만 이어 씀
    if text.startswith("/new"):
        thr.pop(tkey, None)
    elif aid and thr.get(tkey):
        thread = thr[tkey]
    if aid and not thread and not text.startswith("/new"):
        try:
            me = conf()["workspaces"][r["ws"]].get("user_id")
            for m in cl.conversations_history(channel=r["channel"], limit=30)["messages"]:
                if m.get("subtype") or m.get("user") != me:  # 'Aside 참여' 같은 안내·봇 글에는 이어 쓰지 않음 (회장님 글 스레드만)
                    continue
                if aid in (m.get("reply_users") or []) or f"<@{aid}>" in (m.get("text") or ""):
                    thread = m["ts"]
                    break
        except Exception as e:
            print("스레드 찾기 오류:", e)
    if not thread and aid and f"<@{aid}>" not in text:
        text = f"<@{aid}> " + text  # 새 대화는 Aside를 불러서 시작
    if text.startswith("/new"):
        text = f"<@{aid}> " + text[4:].strip() if aid else text[4:].strip()
    if images:  # SJ-004(12-01): 사진 보내기 — 글과 사진을 메시지 하나로 (같은 스레드 규칙)
        up = cl.files_upload_v2(channel=r["channel"], thread_ts=thread, initial_comment=text or None,
                                file_uploads=[{"content": b, "filename": n} for n, b in images])
        fid = ((up.get("files") or [{}])[0] or {}).get("id")
        ts = None
        for _ in range(12):  # 올라간 글 번호(ts)는 조금 뒤에 잡힘
            try:
                sh = cl.files_info(file=fid)["file"].get("shares") or {}
                for kind in ("public", "private"):
                    lst = (sh.get(kind) or {}).get(r["channel"]) or []
                    if lst:
                        ts = lst[0]["ts"]
                        break
            except Exception:
                pass
            if ts:
                break
            time.sleep(0.5)
        ts = ts or "%.6f" % time.time()
        if aid:
            thr[tkey] = thread or ts
        if aid and f"<@{aid}>" in text or thread:
            _track(group, topic, r, ts, thread or ts)
        try:
            S["live"][("_at",) + _key(r["channel"])] = 0
        except Exception:
            pass
        return ts
    res = cl.chat_postMessage(channel=r["channel"], text=text, thread_ts=thread) if thread else cl.chat_postMessage(channel=r["channel"], text=text)
    if aid:
        thr[tkey] = thread or res["ts"]
    if aid and f"<@{aid}>" in text or thread:
        _track(group, topic, r, res["ts"], thread or res["ts"])
    _push(r["ws"], r["channel"], res["message"])
    return res["ts"]


# ---------- Aside 상태 (보냄 → 생각 중 → 답 쓰는 중 → 완료) ----------
# Aside는 메시지를 받으면 👀(eyes)를 달고, 답은 스레드에 써 내려가며, 끝에 'Worked for …'를 붙임
AST = {}  # (group, topic) -> {"phase", "t0", "t1", "ts", "root", "ch", "ws"}


def aside_state(group, topic):
    a = AST.get((group, topic))
    if not a:
        return None
    if a["phase"] == "done" and time.time() - a["t1"] > 20:  # 완료 표시는 20초 뒤 사라짐
        return None
    if a["phase"] == "sent" and time.time() - a["t0"] > 30:
        return dict(a, phase="stuck")
    return {k: a[k] for k in ("phase", "t0", "t1")}


def _set(a, phase):
    if a["phase"] == phase or a["phase"] == "done":
        return
    if phase == "thinking" and a["phase"] == "writing":
        return
    a["phase"] = phase
    if phase == "done":
        a["t1"] = time.time()
        try:  # 답이 끝나면 그 방 대화를 슬랙에서 새로 받아 옴 (글이 써지는 중간 상태로 남지 않게)
            S["live"][("_at",) + _key(a["ch"])] = 0
        except Exception:
            pass
    if S["bump"]:
        S["bump"](a["group"], a["topic"])


def _track(group, topic, r, ts, root):
    a = AST[(group, topic)] = {"phase": "sent", "t0": time.time(), "t1": 0, "ts": ts, "root": root, "ch": r["channel"], "ws": r["ws"], "group": group, "topic": topic}
    if S["bump"]:
        S["bump"](group, topic)

    def watch():  # 👀가 달렸는지 0.8초마다 확인 (실시간 알림이 오면 그쪽이 먼저 바꿈)
        cl = _client(a["ws"])
        end = time.time() + 600
        while AST.get((group, topic)) is a and a["phase"] != "done" and time.time() < end:
            try:
                if a["phase"] == "sent":
                    m = cl.reactions_get(channel=a["ch"], timestamp=a["ts"]).get("message") or {}
                    if any(x.get("name") == "eyes" for x in m.get("reactions") or []):
                        _set(a, "thinking")
                    time.sleep(0.8)
                else:  # 받은 뒤에는 답이 끝났는지 가끔 확인 (실시간 알림을 놓쳤을 때 대비)
                    time.sleep(4)
                    for x in cl.conversations_replies(channel=a["ch"], ts=a["root"], limit=50)["messages"]:
                        if x.get("bot_id") and float(x["ts"]) > float(a["ts"]):
                            _on_bot(a, x)
            except Exception as e:
                print("Aside 상태 확인 오류:", e)
                time.sleep(3)

    threading.Thread(target=watch, daemon=True).start()


def _on_bot(a, m):
    if "Worked for" in (m.get("text") or "") or "Stopped." in (m.get("text") or ""):
        _set(a, "done")
    else:
        _set(a, "writing")


def _aside_event(ev):
    """실시간 알림으로 상태를 바로 바꿈 (👀 달림 / Aside 답 글)"""
    t = ev.get("type")
    for a in list(AST.values()):
        if a["phase"] == "done":
            continue
        if t in ("reaction_added", "reaction_removed"):
            it = ev.get("item") or {}
            if it.get("channel") == a["ch"] and it.get("ts") == a["ts"] and ev.get("reaction") == "eyes":
                _set(a, "thinking" if t == "reaction_added" else "done")
        elif t == "message" and ev.get("channel") == a["ch"]:
            m = ev.get("message") if ev.get("subtype") == "message_changed" else ev
            m = m or {}
            if m.get("bot_id") and m.get("thread_ts") == a["root"] and float(m.get("ts", 0)) > float(a["ts"]):
                _on_bot(a, m)


def _push(ws, channel, m):
    """새 글이 오면 화면 메모리에 넣고 화면에 알림"""
    for k, r in rooms().items():
        if r.get("ws") == ws and r.get("channel") == channel:
            group, topic = k.split("|", 1)
            key = _key(channel)
            lst = S["live"].get(key)
            if lst is not None:
                d = _dict(ws, m)
                i = next((n for n, x in enumerate(lst) if x["id"] == d["id"]), None)
                if i is None:
                    lst.append(d)
                    del lst[:-S["max"]]
                else:
                    lst[i] = d
            S["bump"](group, topic)
            return


def start_ws(ws):
    c = conf()["workspaces"].get(ws)
    if not c:
        return
    try:
        from slack_sdk.socket_mode import SocketModeClient
        from slack_sdk.socket_mode.response import SocketModeResponse
        from slack_sdk import WebClient
    except Exception as e:
        S["error"][ws] = f"slack_sdk 없음: {e}"
        return
    old = S.get("sock_" + ws)
    if old:
        try:
            old.close()
        except Exception:
            pass
    S["clients"].pop(ws, None)
    sm = SocketModeClient(app_token=c["app_token"], web_client=WebClient(token=c["user_token"]))

    def on(client, req):
        client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
        if req.type != "events_api":
            return
        ev = (req.payload or {}).get("event") or {}
        try:
            _aside_event(ev)
        except Exception as e:
            print("Aside 상태 처리 오류:", e)
        if ev.get("type") != "message":
            return
        st = ev.get("subtype")
        if st == "message_changed":
            m = ev.get("message") or {}
        elif st in (None, "bot_message", "file_share", "thread_broadcast"):
            m = ev
        else:
            return
        try:
            _push(ws, ev.get("channel"), m)
        except Exception as e:
            print("슬랙 수신 처리 오류:", e)

    sm.socket_mode_request_listeners.append(on)
    try:
        sm.connect()
        S["sock_" + ws] = sm
        S["ready"][ws] = True
        S["error"][ws] = ""
        print(f"슬랙 연결됨: {ws}")
    except Exception as e:
        S["ready"][ws] = False
        S["error"][ws] = str(e)
        print(f"슬랙 연결 오류 ({ws}):", e)


def start(live, bump, leader=True):
    """leader=True: 이 PC가 슬랙 실시간 연결을 잡음 / False: 준비만 (다른 PC가 잡고 있음)"""
    S["live"], S["bump"] = live, bump
    if leader:
        become_leader()


def is_leader():
    return bool(S.get("leader"))


def become_leader():
    """세 PC 중 이 PC가 슬랙 실시간 연결을 맡음 (앞 순서 PC가 꺼졌을 때 이어받기)"""
    if S.get("leader"):
        return
    S["leader"] = True
    for ws in conf().get("workspaces", {}):
        threading.Thread(target=start_ws, args=(ws,), daemon=True).start()
    threading.Thread(target=_warm, daemon=True).start()
    print("슬랙 실시간 연결: 이 PC가 맡음")


def become_follower():
    """앞 순서 PC가 돌아오면 슬랙 연결을 돌려줌 (두 곳이 동시에 잡으면 새 메시지가 나뉘어 빠짐)"""
    if not S.get("leader"):
        return
    S["leader"] = False
    for k in [k for k in list(S) if k.startswith("sock_")]:
        try:
            S[k].close()
        except Exception:
            pass
        S.pop(k, None)
    for ws in list(S["ready"]):
        S["ready"][ws] = False
    print("슬랙 실시간 연결: 앞 순서 PC에 돌려줌")


def status():
    return {ws: {"ready": bool(S["ready"].get(ws)), "error": S["error"].get(ws, "")} for ws in conf().get("workspaces", {})}


# ---- 채널 만들기 (이 PC에서 한 번 실행) ----
PREFIX = {"그룹 자동화": "그룹", "리더": "리더", "집자동화": "집", "Aside 업무": "aside", "리더컴 자동화": "리더컴", "집자동화 (옛 그룹)": "집옛"}


def channel_name(group, topic):
    n = f"{PREFIX.get(group, group)}-{topic}".lower()
    n = re.sub(r"[\s.·/]+", "-", n)
    n = re.sub(r"[^0-9a-z가-힣ㄱ-ㅎㅏ-ㅣ_-]", "", n)
    return re.sub(r"-+", "-", n).strip("-")[:80]


ROOM_BOT = {"집자동화": "aside", "Aside 업무": "aside", "리더": "asideleader", "그룹 자동화": "asidegroup"}  # 그룹(=컴퓨터)별 Aside 봇
MAIN_BOT_FILE = os.path.join(PRIV, "main_bot.json")   # PC 통합(2026-12-01): 이 PC가 메인일 때 모든 방에 부를 봇 {"bot": "asidegroup"}


def room_bot(group, topic=""):
    """보낼 때 부를 Aside 봇: 이 PC에 메인 봇 설정이 있으면 모든 방에 그 봇(통합), 없으면 방 그룹별 원래 봇
    main_bot.json "rooms": {"그룹|방": "봇이름"} = 그 방만 다른 봇(카톡 PC 등), 값이 null이면 그 방은 보내지 않음(연결 전)"""
    cfg = _load(MAIN_BOT_FILE, {}) or {}
    per = cfg.get("rooms") or {}
    k = f"{group}|{topic}"
    if k in per:
        if not per[k]:
            raise ValueError("카톡 PC 연결 전이라 이 방은 아직 사옥에서 보내지 않아요 (카톡 PC는 따로 연결)")
        return per[k]
    return cfg.get("bot") or ROOM_BOT.get(group, "aside")


def plain_name(title):
    """업무명 그대로의 슬랙 채널 이름 (앞에 집-/리더- 같은 것 안 붙임 · 슬랙은 띄어쓰기를 못 써서 '-'로만 바꿈) — 회장님 지시 2026-12-01"""
    n = str(title or "").strip().lower()
    n = re.sub(r"[\s.·/]+", "-", n)
    n = re.sub(r"[^0-9a-z가-힣ㄱ-ㅎㅏ-ㅣ_-]", "", n)
    return re.sub(r"-+", "-", n).strip("-")[:80]


def new_room(group, title, ws="열정그룹", name=None):
    """'채팅방 세팅' 방 요청용: 새 업무방 하나를 슬랙 채널(이름 = 업무명 그대로)로 만들고, 그 컴퓨터의 Aside 봇을 넣고, 사옥에 연결"""
    group, title = str(group).strip(), re.sub(r"\s+", " ", str(title)).strip()
    if not title or len(title) > 60:
        raise ValueError("방 이름을 1~60자로 적어 주세요")
    if group not in PREFIX:
        raise ValueError("그룹은 " + ", ".join(PREFIX) + " 중 하나예요")
    t, nm = _norm(title), plain_name(name or title)   # name: 같은 이름 채널이 이미 있을 때만 쓰는 슬랙 채널 이름
    for k, v in rooms().items():
        g, tp = k.split("|", 1)
        if g == group and _norm(tp) == t:
            raise ValueError(f"이미 있는 방이에요: #{v.get('name')} ({tp})")
        if v.get("name") == nm:
            raise ValueError(f"같은 이름의 슬랙방이 이미 있어요: #{nm} ({g} · {tp}) — 업무명을 조금 다르게 해 주세요")
    create_rooms([(group, title)], ws, invite_user_names=("aside", "asideleader", "asidegroup"), pause=0, plain=True, names={title: nm})
    r = room(group, title)
    team = (conf()["workspaces"].get(ws) or {}).get("team")
    return {"group": group, "topic": title, "channel": r["channel"], "name": r["name"], "ws": ws,
            "link": f"https://app.slack.com/client/{_client(ws).auth_test()['team_id']}/{r['channel']}", "team": team}


def create_rooms(plan, ws, invite_user_names=("aside",), pause=3.2, plain=False, names=None):
    """plan: [(group, topic)] 순서대로 채널을 만들고 slack_rooms.json 에 기록. 이미 있으면 그대로 연결."""
    cl = _client(ws)
    existing = {}
    cur = None
    while True:
        res = cl.conversations_list(types="public_channel,private_channel", limit=1000, cursor=cur, exclude_archived=True)
        for ch in res["channels"]:
            existing[ch["name"]] = ch["id"]
        cur = (res.get("response_metadata") or {}).get("next_cursor")
        if not cur:
            break
    bots = []
    for m in cl.users_list(limit=500)["members"]:
        if m.get("is_bot") and not m.get("deleted") and (m.get("name", "").lower() in invite_user_names or (m.get("real_name", "").lower() in invite_user_names)):
            bots.append(m["id"])
    made = 0
    for group, topic in plan:
        name = (names or {}).get(topic) or (plain_name(topic) if plain else channel_name(group, topic))
        cid = existing.get(name)
        if not cid:
            for _ in range(5):
                try:
                    cid = cl.conversations_create(name=name)["channel"]["id"]
                    break
                except Exception as e:
                    if "ratelimited" in str(e):
                        time.sleep(30)
                        continue
                    raise
            existing[name] = cid
            made += 1
            time.sleep(pause)
        for b in bots:
            try:
                cl.conversations_invite(channel=cid, users=b)
            except Exception as e:
                if "already_in_channel" not in str(e):
                    print("초대 오류:", name, e)
        with ROOMS_LOCK:   # 저장 직전에 최신 목록을 다시 읽고 이 방 하나만 더함 (동시에 만들어도 서로 안 지움)
            data = load_rooms()
            data["rooms"][f"{group}|{topic}"] = {"ws": ws, "channel": cid, "name": name}
            save_rooms(data)
        print(f"  #{name}  ←  {group} › {topic}")
    return made, len(bots)


# ===== SJ-128 시작 (12-06 회장님 「지금 현재 작업 중인 거를 그 진행 중에서 바뀌면서 계속 얘기해 줄 수 있어?」 → 시안 A 진행 카드 「이대로 넣어」 · 「진행카드 안에 하라고」)
#   Aside 상태(AST)에 「지금 하는 일 한 줄」(line)과 「마지막으로 움직인 시각」(tl)을 더함 → 사옥 화면 진행 카드가 씀
#   line = 그 스레드 Aside 최신 봇 글의 마지막 비어 있지 않은 줄(「Worked for …」 꼬리 지움 · 60자까지)
#   슬랙에 더 묻지 않음(이미 받는 실시간 알림 + 4초 확인 그대로) · 원래 함수는 그대로 부르고 그 뒤에 덧붙임
#   되돌리기: PROG128_ON = False (원래 그대로) 또는 이 블록 삭제
PROG128_ON = True
_on_bot_orig128 = _on_bot
_aside_state_orig128 = aside_state


def _line128(text):
    t = re.sub(r"\s*_?Worked for [0-9][0-9hms ]*(?:·[^\n]*)?_?\s*$", "", str(text or "")).rstrip()
    t = t.replace("Stopped.", "").rstrip()
    for ln in reversed(t.split("\n")):
        s = re.sub(r"[*_`>#]+", "", ln).strip()
        s = re.sub(r"^[-•·\d.)\s]+", "", s).strip()
        if s:
            return s[:60] + ("…" if len(s) > 60 else "")
    return ""


def _on_bot(a, m):
    _on_bot_orig128(a, m)
    if not PROG128_ON:
        return
    try:
        ln = _line128(m.get("text"))
        if ln and a.get("line") != ln:
            a["line"] = ln
            a["tl"] = time.time()
            if S["bump"]:
                S["bump"](a["group"], a["topic"])
    except Exception as e:
        print("SJ-128 진행 줄 오류:", e)


def aside_state(group, topic):
    r = _aside_state_orig128(group, topic)
    if not PROG128_ON or not r:
        return r
    try:
        a = AST.get((group, topic)) or {}
        r = dict(r)
        r["line"] = a.get("line", "")
        r["tl"] = a.get("tl", 0)
    except Exception:
        pass
    return r
# ===== SJ-128 끝



# ===== SJ-142 시작 (12-06 회장님 「슬랙 대화도 바뀐 것만 해. 전체 맞출 필요가 없어」 · 「전체 다 받는 거 … 새벽 5시에 하루에 한 번씩 딱 한 번」 · 「받아 둔 기억이 있으면 그 뒤의 새 글만, 기억 없는 방만 천천히」)
#   ① 5분 새로 읽기(_fetch) = 이미 받아 둔 방은 마지막으로 받은 글 뒤의 새 글만(oldest) + 그 새 글에 달린 답글만 → 받아 둔 목록에 덧붙임
#      (옛 글에 새로 달린 답글·고친 글은 원래대로 실시간 연결로 들어옴)
#   ② 매일 새벽 5시에 하루 한 번 전체 맞추기 — 방 하나씩, 1.2초에 한 방 · 통째로 갈아 끼우지 않고 받아 둔 것과 비교해 달라진 글만 추가·편집·삭제(받은 범위보다 옛 글은 그대로 둠)
#      미리 돌리기: %LOCALAPPDATA%\saok_cache\run142_now 파일을 만들면 1분 안에 한 번 돌고 결과를 run142_result.json 에 씀
#   ④ 받아 둔 옛 글(100개 넘는 것)을 지우지 않음 (새 글이 와도 앞쪽을 잘라 내지 않음)
#   ③ 받아 둔 대화를 이 PC(로컬, 마이박스 밖)에 저장 → 서버를 다시 켜도 그 뒤 새 글만 받음 · 기억 없는 방만 1.2초에 한 방씩 천천히 전체
#   ⑤ 비서 답이 끝나면 그 대화 줄만 다시 받아 그 글만 바꿔 넣음 · 아직 빈 비서 글(30분 안)은 1분마다 그 글 줄만 다시 확인 (12-06 빈 글로 남던 것 고침)
#   원래 함수는 그대로 두고 감쌈 · 되돌리기: SLACK142_ON = False (원래대로) 또는 이 블록 삭제
SLACK142_ON = True
SLACK142_FILE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "saok_clone_cache", "slack_live142.json")
SLACK142_GAP = 1.2
SLACK142 = {"last": {}, "sig": "", "full_day": "", "stat": {"inc": 0, "inc_calls": 0, "full": 0}}
_fetch_orig142 = _fetch
_warm_orig142 = _warm
_start_orig142 = start


def _last142(lst):
    try:
        return max(float(d.get("id") or 0) for d in lst) if lst else 0.0
    except Exception:
        return 0.0


def _fetch_full142(r):
    out = _fetch_orig142(r)
    SLACK142["last"][r["channel"]] = _last142(out)
    SLACK142["stat"]["full"] += 1
    return out


def _fetch(r):
    if not SLACK142_ON:
        return _fetch_orig142(r)
    key = _key(r["channel"])
    lst = S["live"].get(key)
    last = SLACK142["last"].get(r["channel"]) or _last142(lst)
    if not lst or not last:
        return _fetch_full142(r)
    cl = _client(r["ws"])
    res = cl.conversations_history(channel=r["channel"], oldest=("%.6f" % last), limit=S["max"])
    calls = 1
    msgs = [m for m in res.get("messages", []) if m.get("type") == "message" and not m.get("subtype") in ("channel_join", "channel_purpose", "channel_topic")]
    msgs.reverse()
    new = []
    for m in msgs:
        new.append(_dict(r["ws"], m))
        if m.get("reply_count"):
            try:
                got = cl.conversations_replies(channel=r["channel"], ts=m["ts"], limit=200)["messages"][1:]
                calls += 1
                S.setdefault("reps", {})[(r["channel"], m["ts"])] = got
                for x in got:
                    new.append(_dict(r["ws"], x))
            except Exception as e:
                print("SJ-142 답글 읽기 오류:", e)
    me = conf()["workspaces"][r["ws"]].get("user_id")
    thr = S.setdefault("thr", {})
    for m in reversed(msgs):
        if m.get("user") == me and not m.get("subtype"):
            for b in set(m.get("reply_users") or []) | set(re.findall(r"<@(\w+)>", m.get("text") or "")):
                thr[f"{r['channel']}|{b}"] = m["ts"]
    if new:
        cur = {d.get("id"): d for d in (S["live"].get(key) or [])}
        for d in new:
            cur[d.get("id")] = d
        S["live"][key] = sorted(cur.values(), key=lambda d: float(d.get("id") or 0))   # 옛 글 안 자름
    if msgs:
        SLACK142["last"][r["channel"]] = max(float(m.get("ts") or 0) for m in msgs)
    S["live"][("_at",) + key] = time.time()
    SLACK142["stat"]["inc"] += 1
    SLACK142["stat"]["inc_calls"] += calls
    return S["live"][key]


def _warm():
    if not SLACK142_ON:
        return _warm_orig142()
    time.sleep(2)
    n = 0
    for r in list(rooms().values()):
        if r.get("ws") in conf().get("workspaces", {}) and _key(r["channel"]) not in S["live"]:
            try:
                _fetch_full142(r)
                n += 1
            except Exception as e:
                print("미리 받기 오류:", r.get("name"), e)
            time.sleep(SLACK142_GAP)
    print("SJ-142 슬랙 미리 받기 끝: 기억 없던 방", n, "개만 전체로 받음 (나머지는 기억 + 새 글만)")


def _save142():
    try:
        live = S.get("live") or {}
        rooms_ = {k[1]: v for k, v in list(live.items()) if isinstance(k, tuple) and len(k) == 2 and k[0] == "slack" and isinstance(v, list)}
        sig = str(sum(len(v) for v in rooms_.values())) + "|" + str(sum(_last142(v) for v in rooms_.values()))
        if sig == SLACK142["sig"]:
            return
        data = {"rooms": rooms_, "last": SLACK142["last"], "thr": S.get("thr") or {},
                "imgs": {k: [v[0], v[1]] for k, v in (S.get("imgs") or {}).items()},
                "vids": {k: [v[0], v[1]] for k, v in (S.get("vids") or {}).items()}, "at": time.time()}
        os.makedirs(os.path.dirname(SLACK142_FILE), exist_ok=True)
        tmp = SLACK142_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, SLACK142_FILE)
        SLACK142["sig"] = sig
    except Exception as e:
        print("SJ-142 대화 기억 저장 오류:", e)


def _load142(live):
    try:
        with open(SLACK142_FILE, encoding="utf-8") as f:
            data = json.load(f)
        known = {r["channel"] for r in rooms().values()}
        n = 0
        for ch, v in (data.get("rooms") or {}).items():
            if ch in known and isinstance(v, list) and v:
                live[("slack", ch)] = v
                live[("_at", "slack", ch)] = 0   # 처음 열 때 그 뒤 새 글만 받음
                n += 1
        SLACK142["last"].update({k: float(v) for k, v in (data.get("last") or {}).items()})
        S.setdefault("thr", {}).update(data.get("thr") or {})
        S.setdefault("imgs", {}).update({k: (v[0], v[1]) for k, v in (data.get("imgs") or {}).items()})
        S.setdefault("vids", {}).update({k: (v[0], v[1]) for k, v in (data.get("vids") or {}).items()})
        print("SJ-142 받아 둔 슬랙 대화 기억 불러옴:", n, "개 방")
    except FileNotFoundError:
        pass
    except Exception as e:
        print("SJ-142 대화 기억 불러오기 오류:", e)


_push_orig142 = _push


def _push(ws, channel, m):
    """원래대로 넣고, 원래 코드가 100개 넘어 잘라 낸 옛 글은 다시 앞에 붙임 (옛 글 안 지움)"""
    lst = S["live"].get(_key(channel)) if S.get("live") is not None else None
    keep = list(lst) if (SLACK142_ON and lst) else None
    _push_orig142(ws, channel, m)
    if keep:
        try:
            ids = {x.get("id") for x in lst}
            lost = [x for x in keep if x.get("id") not in ids]
            if lost:
                lst[:0] = lost
        except Exception as e:
            print("SJ-142 옛 글 지키기 오류:", e)


def _sync142(r):
    """새벽 맞추기 한 방: 슬랙에서 최근 범위를 받아 받아 둔 것과 비교 → 달라진 것만 추가·편집·삭제 (범위보다 옛 글은 그대로)"""
    key = _key(r["channel"])
    old = list(S["live"].get(key) or [])
    new = _fetch_orig142(r)            # 원래 함수: 최근 100개 + 답글
    new = list(new or [])
    add = edit = gone = 0
    if not old:
        S["live"][key] = new
        add = len(new)
    else:
        lo = min((float(d.get("id") or 0) for d in new), default=float("inf"))
        nm = {d.get("id"): d for d in new}
        om = {d.get("id"): d for d in old}
        for i, d in nm.items():
            if i not in om:
                add += 1
            elif om[i] != d:
                edit += 1
        keep = []
        for d in old:
            i = d.get("id")
            if i in nm:
                continue
            if float(i or 0) >= lo:
                gone += 1               # 받은 범위 안인데 슬랙에 없음 = 지워진 글
                continue
            keep.append(d)              # 범위보다 옛 글 = 그대로 둠
        S["live"][key] = sorted(keep + new, key=lambda d: float(d.get("id") or 0))
    S["live"][("_at",) + key] = time.time()
    SLACK142["last"][r["channel"]] = _last142(new)
    SLACK142["stat"]["full"] += 1
    return add, edit, gone, old != S["live"][key]


def _full142(why):
    t0 = time.time()
    n = add = edit = gone = err = 0
    for k, r in list(rooms().items()):
        if r.get("ws") not in conf().get("workspaces", {}):
            continue
        try:
            a, e_, g, ch = _sync142(r)
            n += 1
            add += a
            edit += e_
            gone += g
            if ch and S["bump"]:
                S["bump"](*k.split("|", 1))
        except Exception as e:
            err += 1
            print("SJ-142 전체 맞추기 오류:", r.get("name"), e)
        time.sleep(SLACK142_GAP)
    res = {"why": why, "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), "sec": round(time.time() - t0, 1),
           "rooms": n, "added": add, "edited": edit, "deleted": gone, "errors": err}
    print("SJ-142 전체 맞추기 끝:", res)
    try:
        with open(os.path.join(os.path.dirname(SLACK142_FILE), "run142_result.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    _save142()
    return res


_set_orig142 = _set


def _thread142(ch, ts, ws):
    """그 대화 줄(스레드) 하나만 슬랙에서 다시 받아, 받아 둔 글 중 바뀐 글만 바꿔 넣고 없는 글은 더함 (12-06 비서 답 빈 글 고침)"""
    key = _key(ch)
    lst = S["live"].get(key)
    if lst is None:
        return 0
    got = _client(ws).conversations_replies(channel=ch, ts=ts, limit=200)["messages"]
    pos = {x.get("id"): i for i, x in enumerate(lst)}
    n = 0
    for m in got:
        if m.get("type") != "message":
            continue
        d = _dict(ws, m)
        i = pos.get(d.get("id"))
        if i is None:
            lst.append(d)
            n += 1
        elif lst[i] != d:
            lst[i] = d
            n += 1
    if n:
        lst.sort(key=lambda d: float(d.get("id") or 0))
    return n


def _set(a, phase):
    was = a.get("phase")
    _set_orig142(a, phase)
    if SLACK142_ON and phase == "done" and was != "done":   # 비서 답이 끝나면 그 대화 줄만 다시 받아 그 글만 바꿔 넣음
        def run():
            for wait in (1.5, 6):
                time.sleep(wait)
                try:
                    if _thread142(a["ch"], a["root"], a["ws"]) and S["bump"]:
                        S["bump"](a["group"], a["topic"])
                except Exception as e:
                    print("SJ-142 비서 답 다시 받기 오류:", e)
        threading.Thread(target=run, daemon=True).start()


def _fill142(max_age=1800, limit=6):
    """아직 비어 있는 비서 글(최근 max_age 초)만 슬랙에서 그 글 줄을 다시 받아 채움"""
    done = 0
    now = time.time()
    for k, r in list(rooms().items()):
        lst = S["live"].get(_key(r["channel"])) or []
        for d in list(lst):
            if done >= limit:
                return done
            if d.get("who") == "bot" and not (d.get("text") or "").strip() and now - (d.get("at") or 0) < max_age:
                try:
                    if _thread142(r["channel"], d["id"], r["ws"]) and S["bump"]:
                        S["bump"](*k.split("|", 1))
                except Exception as e:
                    print("SJ-142 빈 글 채우기 오류:", e)
                done += 1
                time.sleep(SLACK142_GAP)
    return done


def _loop142():
    while True:
        time.sleep(60)
        if not SLACK142_ON:
            continue
        try:
            _fill142()
        except Exception as e:
            print("SJ-142 빈 글 채우기 오류:", e)
        _save142()
        lt = time.localtime()
        day = time.strftime("%Y-%m-%d", lt)
        now_f = os.path.join(os.path.dirname(SLACK142_FILE), "run142_now")
        if os.path.exists(now_f):
            try:
                os.remove(now_f)
            except Exception:
                pass
            _full142("미리 돌리기")
        elif lt.tm_hour == 5 and SLACK142["full_day"] != day and S.get("leader"):
            SLACK142["full_day"] = day
            _full142("새벽 5시")


def start(live, bump, leader=True):
    if SLACK142_ON:
        S["live"] = live
        _load142(live)
        threading.Thread(target=_loop142, daemon=True).start()
        threading.Thread(target=lambda: (time.sleep(20), _fill142(max_age=86400, limit=40)), daemon=True).start()   # 켜질 때 오늘 빈 비서 글 한 번 채움
    return _start_orig142(live, bump, leader)
# ===== SJ-142 끝


# ===== SJ-145 시작 (12-07 회장님 「생각 중, 진행 중 이렇게 해 놓고 기다리다가 슬랙이 오면 하면 되잖아 … 알림이 한 단계씩 오면 그때 바꾸는 방식으로 … 그걸 왜 계속 물어봐」) (스위치 ASIDE145_ON)
#   비서 글 상태·진행 카드(SJ-128): 보내는 순간 「보냄」 → 그 뒤로는 실시간 알림(👀 달림 · 스레드 새 글 · 글 고침 · 「Worked for …」 끝)이 올 때만 바꿈
#   0.8초마다 👀 묻기 · 4초마다 답글 읽기(watch) 를 돌리지 않음
#   예외 하나: 실시간 연결이 끊겼다 다시 붙은 순간에만 그사이 진행 중이던 글을 한 번 확인 (정해진 시간마다 묻기 없음)
#   잼: 슬랙 묻기 횟수(reactions_get · conversations_replies)와 단계별 걸린 초를 %LOCALAPPDATA%\saok_cache\aside145.json 에 적음 (읽기만 · 슬랙에 보내는 것 없음)
#   비교용: %LOCALAPPDATA%\saok_cache\aside145_off 파일이 있으면 예전 방식(watch) 그대로 · 되돌리기: ASIDE145_ON = False
ASIDE145_ON = True
ASIDE145_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.dirname(os.path.abspath(__file__)), "saok_clone_cache")
ASIDE145 = {"n": {"reactions_get": 0, "conversations_replies": 0, "conversations_history": 0}, "log": [], "hello": {}, "reconnect": 0, "save": 0}
_track_orig145 = _track
_set_orig145 = _set
_aside_event_orig145 = _aside_event
_start_ws_orig145 = start_ws


def _off145():
    return (not ASIDE145_ON) or os.path.exists(os.path.join(ASIDE145_DIR, "aside145_off"))


def _save145():
    try:
        os.makedirs(ASIDE145_DIR, exist_ok=True)
        p = os.path.join(ASIDE145_DIR, "aside145.json")
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"at": time.time(), "mode": "예전" if _off145() else "알림만", "n": ASIDE145["n"], "reconnect": ASIDE145["reconnect"], "hist146": globals().get("HIST146"), "log": ASIDE145["log"][-60:]}, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except Exception as e:
        print("SJ-145 기록 오류:", e)


try:   # 묻기 횟수 세기만 (부르는 일은 그대로)
    from slack_sdk import WebClient as _WC145
    for _nm145 in ("reactions_get", "conversations_replies", "conversations_history"):
        def _mk145(orig, nm):
            def f(self, *a, **k):
                ASIDE145["n"][nm] += 1
                return orig(self, *a, **k)
            f._sj145 = True
            return f
        if not getattr(getattr(_WC145, _nm145), "_sj145", False):
            setattr(_WC145, _nm145, _mk145(getattr(_WC145, _nm145), _nm145))
except Exception as _e145:
    print("SJ-145 세기 준비 오류:", _e145)


def _track(group, topic, r, ts, root):
    if _off145():
        _track_orig145(group, topic, r, ts, root)
    else:   # 원래 _track 의 앞부분과 같음 (상태 「보냄」 + 화면 알림) · watch 는 돌리지 않음
        a = AST[(group, topic)] = {"phase": "sent", "t0": time.time(), "t1": 0, "ts": ts, "root": root, "ch": r["channel"], "ws": r["ws"], "group": group, "topic": topic}
        if S["bump"]:
            S["bump"](group, topic)
    a = AST.get((group, topic))
    if a is not None:
        a["s145"] = {"g": group, "t": topic, "mode": "예전" if _off145() else "알림만", "t0": a["t0"], "steps": [], "ev": []}
        a["lastev"] = time.time()
        ASIDE145["log"].append(a["s145"])
        _save145()
        if not _off145():
            threading.Thread(target=_fill145, args=(a, group, topic), daemon=True).start()


def _fill145(a, group, topic):
    """알림이 안 오는 단계 메우기: 방 전체가 아니라 이 글 하나만, 마지막 알림 뒤 3·6·12·24·48·60초에 한 번씩 확인 (알림이 오면 처음부터)"""
    cl = _client(a["ws"])
    end = a["t0"] + 600
    gap, base = 0.8, a.get("lastev") or a["t0"]
    while AST.get((group, topic)) is a and a["phase"] != "done" and time.time() < end:
        time.sleep(0.5)
        le = a.get("lastev") or a["t0"]
        if le > base:   # 그사이 알림이 왔음 → 다시 3초부터 (보냄 단계면 0.8초)
            gap, base = (0.8 if a["phase"] == "sent" else 3), le
            continue
        if time.time() - base < gap:
            continue
        try:
            ASIDE145["by"] = "메움"
            if a["phase"] == "sent":
                m = cl.reactions_get(channel=a["ch"], timestamp=a["ts"]).get("message") or {}
                if any(x.get("name") == "eyes" for x in m.get("reactions") or []):
                    _set(a, "thinking")
            if a["phase"] != "sent":
                for x in cl.conversations_replies(channel=a["ch"], ts=a["root"], oldest=a["ts"], limit=50)["messages"]:
                    if x.get("bot_id") and float(x["ts"]) > float(a["ts"]):
                        _on_bot(a, x)
        except Exception as e:
            print("SJ-145 메움 확인 오류:", e)
        finally:
            ASIDE145["by"] = None
        # 👀(받음)는 실시간 알림이 오지 않음(12-07 테스트 3번 모두) → 「보냄」 단계에서만 그 글 하나를 0.8초마다(최대 20번) 확인, 그 뒤 단계는 3·6·12…초
        if a["phase"] == "sent" and time.time() - a["t0"] < 16:
            base, gap = time.time(), 0.8
        else:
            base, gap = time.time(), min(max(gap, 1.5) * 2, 60)


def _set(a, phase):
    was = a.get("phase")
    _set_orig145(a, phase)
    try:
        lg = a.get("s145")
        if lg is not None and a.get("phase") != was:
            lg["steps"].append({"p": a["phase"], "s": round(time.time() - lg["t0"], 2), "by": ASIDE145.get("by") or "확인", "lag": ASIDE145.get("lag")})
            _save145()
    except Exception:
        pass


def _aside_event(ev):
    try:
        et = float(ev.get("event_ts") or 0)
        ASIDE145["lag"] = round(time.time() - et, 2) if et else None   # 슬랙에서 일이 생긴 뒤 이 PC에 알림이 오기까지
    except Exception:
        ASIDE145["lag"] = None
    ASIDE145["by"] = "알림"
    try:   # 진행 중 글에 해당하는 알림인지 적어 둠 (어떤 단계 알림이 실제로 오는지 확인용)
        t = ev.get("type")
        for a in list(AST.values()):
            lg = a.get("s145")
            if lg is None or a.get("phase") == "done":
                continue
            kind = None
            if t in ("reaction_added", "reaction_removed"):
                it = ev.get("item") or {}
                if it.get("channel") == a["ch"] and it.get("ts") == a["ts"]:
                    kind = t + ":" + str(ev.get("reaction"))
            elif t == "message" and ev.get("channel") == a["ch"]:
                m = (ev.get("message") if ev.get("subtype") == "message_changed" else ev) or {}
                if m.get("thread_ts") == a["root"] and float(m.get("ts", 0) or 0) > float(a["ts"]):
                    tx = m.get("text") or ""
                    kind = ("고침" if ev.get("subtype") == "message_changed" else "새 글") + ("·봇" if m.get("bot_id") else "") + ("·끝표시" if ("Worked for" in tx or "Stopped." in tx) else "")
            if kind:
                a["lastev"] = time.time()
                if len(lg["ev"]) < 80:
                    lg["ev"].append({"k": kind, "s": round(time.time() - lg["t0"], 2), "lag": ASIDE145["lag"]})
    except Exception:
        pass
    try:
        return _aside_event_orig145(ev)
    finally:
        ASIDE145["by"] = None


def _recheck145(ws):
    """실시간 연결이 다시 붙은 순간 한 번만: 그사이 진행 중이던 글 확인"""
    for a in list(AST.values()):
        if a.get("ws") != ws or a.get("phase") == "done" or time.time() - a.get("t0", 0) > 600:
            continue
        try:
            cl = _client(ws)
            ASIDE145["by"] = "다시 연결 확인"
            if a["phase"] == "sent":
                m = cl.reactions_get(channel=a["ch"], timestamp=a["ts"]).get("message") or {}
                if any(x.get("name") == "eyes" for x in m.get("reactions") or []):
                    _set(a, "thinking")
            for x in cl.conversations_replies(channel=a["ch"], ts=a["root"], limit=50)["messages"]:
                if x.get("bot_id") and float(x["ts"]) > float(a["ts"]):
                    _on_bot(a, x)
        except Exception as e:
            print("SJ-145 다시 연결 확인 오류:", e)
        finally:
            ASIDE145["by"] = None


def start_ws(ws):
    r = _start_ws_orig145(ws)
    sm = S.get("sock_" + ws)
    if sm is not None and not getattr(sm, "_sj145", False):
        ASIDE145["hello"][ws] = time.time()

        def on_msg(client, message, raw=None):
            try:
                if (message or {}).get("type") == "hello":   # 처음 붙을 때(5초 안)는 빼고, 다시 붙을 때만
                    if time.time() - ASIDE145["hello"].get(ws, 0) > 5:
                        ASIDE145["reconnect"] += 1
                        if not _off145():
                            threading.Thread(target=_recheck145, args=(ws,), daemon=True).start()
                        if HIST146_ON:
                            threading.Thread(target=_catchup146, args=(ws,), daemon=True).start()
            except Exception as e:
                print("SJ-145 연결 알림 오류:", e)
        try:
            sm.message_listeners.append(on_msg)
            sm._sj145 = True
        except Exception as e:
            print("SJ-145 연결 듣기 오류:", e)
    return r


def _loop145():
    last = None
    while True:
        time.sleep(10)
        cur = (tuple(ASIDE145["n"].values()), str(globals().get("HIST146")))
        if cur != last:
            last = cur
            _save145()


if ASIDE145_ON:
    threading.Thread(target=_loop145, daemon=True).start()
# ===== SJ-145 끝


# ===== SJ-146 시작 (12-07 회장님 「지금 세팅해 놓은 거를 최대한 슬랙 알림으로 할 수 있게」) (스위치 HIST146_ON)
#   채팅방 대화: 화면이 읽을 때 「받은 지 5분 넘었으면 슬랙에 다시 묻기」를 하지 않음 → 받아 둔 대화는 실시간 알림(새 글 · 고침 · 지움)으로만 바뀜
#   지운 글 알림(message_deleted)도 받아 둔 대화에서 그 글만 뺌 (예전엔 5분 다시 받기 때 빠졌음)
#   실시간 연결이 끊겼다 다시 붙은 순간에만 받아 둔 방마다 한 번 따라잡기(마지막 글 뒤 새 글만 · 1.2초에 한 방)
#   실시간 연결이 안 된 워크스페이스는 예전처럼 5분 다시 받기 · 새벽 5시 전체 맞추기·빈 비서 글 채우기(SJ-142)는 그대로 · 되돌리기: HIST146_ON = False
HIST146_ON = True
HIST146 = {"skip": 0, "orig": 0, "del": 0, "catchup": 0}
_history_orig146 = history
_aside_event_orig146 = _aside_event


def history(group, topic, limit=40):
    if HIST146_ON and not _off145():   # 비교용 aside145_off 파일이 있으면 예전처럼
        try:
            r = room(group, topic)
            key = _key(r["channel"])
            if key in S["live"] and S.get("leader") and S["ready"].get(r.get("ws")):
                HIST146["skip"] += 1
                return S["live"][key][-limit:]
        except Exception:
            pass
    HIST146["orig"] += 1
    return _history_orig146(group, topic, limit)


def _aside_event(ev):
    r = _aside_event_orig146(ev)
    if HIST146_ON and ev.get("type") == "message" and ev.get("subtype") == "message_deleted":
        try:
            ch = ev.get("channel")
            did = ev.get("deleted_ts") or (ev.get("previous_message") or {}).get("ts")
            lst = S["live"].get(_key(ch))
            if lst is not None and did:
                n = len(lst)
                lst[:] = [d for d in lst if str(d.get("id")) != str(did)]
                if len(lst) != n:
                    HIST146["del"] += 1
                    for k, v in rooms().items():
                        if v.get("channel") == ch and S["bump"]:
                            S["bump"](*k.split("|", 1))
                            break
        except Exception as e:
            print("SJ-146 지운 글 처리 오류:", e)
    return r


def _catchup146(ws):
    time.sleep(2)
    for k, r in list(rooms().items()):
        if r.get("ws") != ws or _key(r["channel"]) not in S["live"]:
            continue
        try:
            old = list(S["live"].get(_key(r["channel"])) or [])
            new = _fetch(r)
            HIST146["catchup"] += 1
            if old != new and S["bump"]:
                S["bump"](*k.split("|", 1))
        except Exception as e:
            print("SJ-146 따라잡기 오류:", r.get("name"), e)
        time.sleep(1.2)
# ===== SJ-146 끝


# ===== SJ-151 시작 (12-07 회장님 「원인 찾게 하고 두세 건 더 해봐.」 · 진행 카드 알림이 실제 답에서 덜 오는 원인 찾기) (스위치 EVLOG151_ON)
#   하는 일은 적기만: 진행 중인 비서 글이 있는 방에 오는 실시간 알림을 그대로(모양만) aside145.json 의 그 글 기록 「raw」 에 적음
#   스레드가 달라도 · 이미 「끝」 이 된 뒤 60초까지도 적음 → 끝 알림이 늦게 왔는지, 아예 안 왔는지, 모양이 달라 못 알아봤는지 구분
#   상태 바꾸기·슬랙 묻기는 하나도 바꾸지 않음 (기존 처리 그대로 부름) · 되돌리기: EVLOG151_ON = False
EVLOG151_ON = True
_aside_event_orig151 = _aside_event


def _endmark151(m):
    tx = m.get("text") or ""
    a = ("Worked for" in tx or "Stopped." in tx)
    b = False
    try:
        b = any(("Worked for" in json.dumps(x, ensure_ascii=False) or "Stopped." in json.dumps(x, ensure_ascii=False)) for x in (m.get("blocks") or []))
    except Exception:
        pass
    return ("글" if a else "") + ("블록" if b else "")


def _aside_event(ev):
    if EVLOG151_ON:
        try:
            now = time.time()
            t = ev.get("type")
            for a in list(AST.values()):
                lg = a.get("s145")
                if lg is None or now - a.get("t0", 0) > 600:
                    continue
                if a.get("phase") == "done":
                    dn = next((s["s"] for s in lg.get("steps", []) if s.get("p") == "done"), None)
                    if dn is not None and now - lg["t0"] - dn > 60:
                        continue
                row = None
                if t == "message" and ev.get("channel") == a["ch"]:
                    st = ev.get("subtype")
                    m = (ev.get("message") if st == "message_changed" else ev) or {}
                    row = {"sub": st or "", "봇": bool(m.get("bot_id")), "ts": m.get("ts"), "스레드": m.get("thread_ts") or "",
                           "같은스레드": m.get("thread_ts") == a["root"], "뒤": float(m.get("ts", 0) or 0) > float(a["ts"]),
                           "끝": _endmark151(m), "글자": len(m.get("text") or ""), "블록": [b.get("type") for b in (m.get("blocks") or [])][:6],
                           "숨김": bool(ev.get("hidden")), "고침표시": bool(m.get("edited"))}
                elif t in ("reaction_added", "reaction_removed"):
                    it = ev.get("item") or {}
                    if it.get("channel") == a["ch"]:
                        row = {"sub": t + ":" + str(ev.get("reaction")), "ts": it.get("ts"), "이글": it.get("ts") == a["ts"]}
                if row is not None:
                    row["s"] = round(now - lg["t0"], 2)
                    row["단계"] = a.get("phase")
                    try:
                        et = float(ev.get("event_ts") or 0)
                        row["lag"] = round(now - et, 2) if et else None
                    except Exception:
                        pass
                    raw = lg.setdefault("raw", [])
                    if len(raw) < 80:
                        raw.append(row)
                        _save145()
        except Exception as e:
            print("SJ-151 기록 오류:", e)
    return _aside_event_orig151(ev)
# ===== SJ-151 끝
