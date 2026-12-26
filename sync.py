#!/usr/bin/env python3
"""Односторонняя синхронизация плейлистов: Spotify -> Яндекс Музыка. Только добавляет.

login  - вход в Яндекс по коду, затем первая синхронизация
sync   - перенести новые треки (по умолчанию)
check  - показать, что найдётся в Яндексе (ничего не меняет)
order ID - расставить уже перенесённые треки плейлиста в порядке Spotify
"""
import base64, difflib, fcntl, json, os, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from yandex_music import Client
from yandex_music.utils.difference import Difference

STATE = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/playlist-sync"))
CONFIG = Path(os.environ.get("PLAYLISTS", Path(__file__).with_name("playlists.json")))
TOKEN, DB, CODE = STATE / "token.json", STATE / "state.json", STATE / "code.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36"
EMBED_LIMIT = 100
TR = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    "a b v g d e e zh z i i k l m n o p r s t u f h c ch sh sh _ y _ e yu ya".split()))
TR["ъ"] = TR["ь"] = ""


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def retry(fn, n=4):
    for i in range(n):
        try:
            return fn()
        except Exception:
            if i == n - 1:
                raise
            time.sleep(3 * 2 ** i)


def token_request(cid, secret, **form):
    req = urllib.request.Request("https://accounts.spotify.com/api/token", urllib.parse.urlencode(form).encode(),
        {"Authorization": "Basic " + base64.b64encode(f"{cid}:{secret}".encode()).decode(),
         "Content-Type": "application/x-www-form-urlencoded"})
    return json.load(urllib.request.urlopen(req, timeout=30))


def spotify_liked():
    """«Любимые треки»: нужен вход пользователя, действует 180 дней."""
    keys, user = load(STATE / "spotify.json", None), load(STATE / "spotify-user.json", None)
    if not keys or not user:
        raise RuntimeError("нет входа в Spotify")
    try:
        t = token_request(keys["id"], keys["secret"], grant_type="refresh_token", refresh_token=user["refresh_token"])
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"вход в Spotify не продлён (ошибка {e.code})") from None
    if t.get("refresh_token"):
        user["refresh_token"] = t["refresh_token"]
        save(STATE / "spotify-user.json", user)
    out, url = [], "https://api.spotify.com/v1/me/tracks?limit=50"
    while url:
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + t["access_token"]})
        page = retry(lambda: json.load(urllib.request.urlopen(req, timeout=30)))
        for x in page["items"]:
            k = x.get("track")
            if k and not k.get("is_local"):
                out.append(dict(uri=k["uri"], title=k["name"], ms=k["duration_ms"],
                                artists=", ".join(a["name"] for a in k["artists"])))
        url = page["next"]
    return "Любимые треки", out


def api_token(cid, secret):
    req = urllib.request.Request("https://accounts.spotify.com/api/token", b"grant_type=client_credentials",
        {"Authorization": "Basic " + base64.b64encode(f"{cid}:{secret}".encode()).decode(),
         "Content-Type": "application/x-www-form-urlencoded"})
    return json.load(urllib.request.urlopen(req, timeout=30))["access_token"]


def spotify_api(pid, cid, secret):
    """Официальный API: плейлист целиком."""
    tok = retry(lambda: api_token(cid, secret), 3)

    def get(url):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
        return retry(lambda: json.load(urllib.request.urlopen(req, timeout=30)), 3)
    base = f"https://api.spotify.com/v1/playlists/{pid}"
    name, out, offset = get(base + "?fields=name")["name"], [], 0
    while True:
        page = get(f"{base}/items?limit=100&offset={offset}")
        for x in page["items"]:
            t = x.get("item") or x.get("track")
            if t and t.get("type") == "track" and not t.get("is_local"):
                out.append(dict(uri=t["uri"], title=t["name"], ms=t["duration_ms"],
                                artists=", ".join(a["name"] for a in t["artists"])))
        offset += len(page["items"])
        if not page["items"] or offset >= page["total"]:
            return name, out


def spotify(pid):
    if pid == "liked":
        return spotify_liked()
    keys = load(STATE / "spotify.json", None)
    if keys:
        try:
            return spotify_api(pid, keys["id"], keys["secret"])
        except Exception as e:
            print(f"Spotify API недоступен ({type(e).__name__} {getattr(e, 'code', '')}), беру открытую страницу")
    return spotify_embed(pid)


def spotify_embed(pid):
    def get():
        req = urllib.request.Request(f"https://open.spotify.com/embed/playlist/{pid}", headers={"User-Agent": UA})
        html = urllib.request.urlopen(req, timeout=30).read().decode()
        m = re.search(r'__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        ent = json.loads(m[1])["props"]["pageProps"]["state"]["data"]["entity"]
        return ent["name"], [dict(uri=t["uri"], title=t["title"], artists=t["subtitle"].replace("\xa0", " "),
                                  ms=t["duration"]) for t in ent["trackList"]]
    return retry(get)


def norm(s):
    s = s.lower().replace("&", " ")
    s = "".join(TR.get(c, c) for c in s)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = s.replace("kh", "h").replace("ts", "c").replace("w", "v").replace("j", "y")
    return " ".join(re.findall(r"[^\W_]+", s))


def core(title):
    """Без соавторов, пометок «из фильма» и «Originally Performed by»."""
    t = re.sub(r"\s+-\s+(from|из)\s+.*$", "", title, flags=re.I)
    t = re.sub(r"[;,]?\s*originally performed by[^)\]]*", "", t, flags=re.I)
    return re.sub(r"[\(\[]\s*((feat|ft|with|из|from|prod)\b.*?)?[\)\]]", "", t, flags=re.I).strip() or title


def base(title):
    """Без приставки «Тень 6.» и пояснений в скобках."""
    t = re.sub(r"^\w+(\s+\d+)?\.\s+", "", title)
    t = re.sub(r"\s+-\s+((\d{4}\s+)?remaster\w*|live|bonus|single version|radio edit)\b.*$", "", t, flags=re.I)
    return re.sub(r"\s*[\(\[].*?[\)\]]", "", t).strip() or title


def ratio(a, b):
    a, b = norm(a), norm(b)
    return max(difflib.SequenceMatcher(None, x, y).ratio()
               for x, y in ((a, b), (a.replace(" ", ""), b.replace(" ", ""))))


VERSION = {"remix", "live", "instrumental", "acoustic", "remiks", "karaoke", "minus", "cover", "kaver",
           "sped", "slowed", "akustika", "kontsert", "koncert"}


# имена, которые в Spotify переведены, а не записаны транслитом
ALIAS = {"dolphin": "Дельфин", "boombox": "Бумбокс"}


def score(src, t):
    title = f"{t.title} ({t.version})" if t.version else t.title
    a, b = core(src["title"]), core(title)
    ts = max(ratio(a, b), ratio(a, core(t.title)), ratio(base(a), base(b)) - 0.04)
    if set(norm(src["title"]).split()) & VERSION != set(norm(title).split()) & VERSION:
        ts -= 0.35
    mine = [x for x in re.split(r",\s*", src["artists"]) if x]
    mine += [ALIAS[x.lower()] for x in mine if x.lower() in ALIAS]
    theirs = [x.name for x in t.artists or [] if x.name]
    art = max((ratio(x, y) for x in mine for y in theirs), default=0)
    diff = abs((t.duration_ms or 0) - src["ms"]) / 1000
    return ts, art, diff


CATALOG = {}


def catalog(client, name):
    """Все треки исполнителя: общий поиск Яндекса показывает не всё."""
    if name not in CATALOG:
        if len(CATALOG) >= 5:
            CATALOG.clear()
        CATALOG[name] = out = []
        res = retry(lambda: client.search(name, type_="artist"))
        for a in (res.artists.results if res and res.artists else [])[:3]:
            if ratio(a.name, name) < 0.85:
                continue
            for page in range(6):
                r = retry(lambda: client.artists_tracks(a.id, page=page, page_size=100))
                time.sleep(0.4)
                if not r or not r.tracks:
                    break
                out.extend(r.tracks)
    return CATALOG[name]


def find(client, src):
    seen, best = set(), None

    def consider(tracks):
        nonlocal best
        for t in tracks:
            if t.id in seen or t.available is False or not t.albums:
                continue
            seen.add(t.id)
            ts, art, diff = score(src, t)
            ok = ts >= 0.8 and ((art >= 0.75 and diff <= 15) or (ts >= 0.9 and diff <= 2 and art >= 0.65)
                                or (ts >= 0.95 and art >= 0.9 and diff <= 30)
                                or (ts >= 0.6 and art >= 0.95 and diff <= 1))
            rank = ts + art - min(diff, 20) / 20
            if ok and (best is None or rank > best[0]):
                best = (rank, t)

    title, names = core(src["title"]), [x for x in re.split(r",\s*", src["artists"]) if x]
    for q in (f"{names[0]} {title}", f"{' '.join(names)} {title}", title):
        res = retry(lambda: client.search(q, type_="track", nocorrect=False))
        time.sleep(0.4)
        consider(res.tracks.results if res and res.tracks else [])
        if best and best[0] > 1.7:
            return best[1]
    if best is None:
        for name in reversed(names):
            consider(catalog(client, name))
            if best:
                break
    return best and best[1]


def label(t):
    return f"{', '.join(a.name for a in t.artists)} - {t.title}" + (f" ({t.version})" if t.version else "")


def check(client):
    for pid in load(CONFIG, []):
        name, tracks = spotify(pid)
        print(f"== {name}: {len(tracks)}")
        for s in tracks:
            t = find(client, s)
            print(("OK  " if t else "НЕТ ") + f"{s['artists']} - {s['title']}  =>  "
                  + (f"{label(t)} [{(t.duration_ms - s['ms']) / 1000:+.0f}s]" if t else "-"))


def track_ids(pl):
    return [str(x.id) for x in pl.tracks or []]


def place(order, ids, i):
    """Куда поставить i-й трек Spotify: сразу за ближайшим соседом сверху, иначе перед соседом снизу.

    order - треки плейлиста Яндекса, ids - их же номера в порядке Spotify (None, если трек не найден).
    """
    for y in reversed(ids[:i]):
        if y in order:
            return order.index(y) + 1
    for y in ids[i + 1:]:
        if y in order:
            return order.index(y)
    return len(order)


def insert(client, kind, pl, t, order, ids, i):
    """После обрыва перечитывает плейлист: трек мог уже добавиться."""
    for n in range(5):
        try:
            at = place(order, ids, i)
            pl = client.users_playlists_insert_track(kind, t.id, t.albums[0].id, at=at, revision=pl.revision)
            order.insert(at, str(t.id))
            return pl
        except Exception:
            if n == 4:
                raise
            time.sleep(3 * 2 ** n)
            pl = retry(lambda: client.users_playlists(kind))
            order[:] = track_ids(pl)
            if str(t.id) in order:
                return pl


def misplaced(order, ids):
    """Наименьший набор треков, которые надо переставить, чтобы порядок совпал с ids."""
    pos = {}
    for i, y in enumerate(ids):
        if y is not None:
            pos.setdefault(y, i)
    seq = [y for y in order if y in pos]
    best, prev = [1] * len(seq), [-1] * len(seq)
    for i in range(len(seq)):
        for j in range(i):
            if pos[seq[j]] < pos[seq[i]] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    keep, i = set(), max(range(len(seq)), key=best.__getitem__, default=-1)
    while i >= 0:
        keep.add(seq[i])
        i = prev[i]
    return sorted((y for y in seq if y not in keep), key=pos.get), pos


def reorder(client, pid):
    """Каждая перестановка - один запрос «вставить и убрать», поэтому трек не теряется при обрыве."""
    st = load(DB, {})[pid]
    name, tracks = spotify(pid)
    ids = [st["done"].get(s["uri"], {}).get("yandex") for s in tracks]
    pl = retry(lambda: client.users_playlists(st["kind"]))
    start = track_ids(pl)
    if len(set(start)) != len(start):
        sys.exit("в плейлисте Яндекса есть повторы, порядок не меняю")
    moves, pos = misplaced(start, ids)
    for n, y in enumerate(moves):
        order, waiting = track_ids(pl), set(moves[n:])
        old = order.index(y)
        # соседей, которые сами ещё не на месте, пропускаем
        at = place(order, [None if x in waiting else x for x in ids], pos[y])
        x = pl.tracks[old]
        if at not in (old, old + 1):
            diff = Difference().add_insert(at, {"id": x.id, "album_id": x.album_id or x.track.albums[0].id}).add_delete(old, old + 1)
            client.users_playlists_change(st["kind"], diff.to_json(), pl.revision)
            time.sleep(1)
            pl = retry(lambda: client.users_playlists(st["kind"]))
        if sorted(track_ids(pl)) != sorted(start):
            sys.exit("состав плейлиста изменился, остановился")
    left = len(misplaced(track_ids(pl), ids)[0])
    print(f"{name}: переставлено {len(moves)}, не на месте {left}, всего {len(start)}")


def sync(client):
    failed = False
    for pid in load(CONFIG, []):
        try:
            sync_one(client, load(DB, {}), pid)
        except Exception as e:
            failed = True
            print(f"ОШИБКА {pid}: {type(e).__name__}: {str(e)[:300]}")
    if failed:
        sys.exit(1)


def sync_one(client, db, pid):
    name, tracks = spotify(pid)
    if len(tracks) == EMBED_LIMIT:
        print(f"ВНИМАНИЕ: {name}: видны только первые {EMBED_LIMIT} треков, остальные не переносятся")
    st = db.setdefault(pid, {"kind": None, "done": {}, "missing": {}})
    tried = st.setdefault("tried", {})
    if st["kind"] is None:
        pl = client.users_playlists_create(name, visibility="private")
        st["kind"] = pl.kind
        save(DB, db)
    pl = retry(lambda: client.users_playlists(st["kind"]))
    order = track_ids(pl)
    ids = [st["done"].get(s["uri"], {}).get("yandex") for s in tracks]
    added = 0
    for i, s in enumerate(tracks):
        if s["uri"] in st["done"] or time.time() - tried.get(s["uri"], 0) < 20 * 3600:
            continue
        t = find(client, s)
        if not t:
            tried[s["uri"]] = time.time()
            st["missing"][s["uri"]] = f"{s['artists']} - {s['title']}"
            continue
        if str(t.id) not in order:
            pl = insert(client, st["kind"], pl, t, order, ids, i)
            time.sleep(1)
            added += 1
        ids[i] = str(t.id)
        st["done"][s["uri"]] = {"yandex": str(t.id), "track": label(t)}
        st["missing"].pop(s["uri"], None)
        tried.pop(s["uri"], None)
        save(DB, db)
    current = {s["uri"] for s in tracks}
    st["missing"] = {k: v for k, v in st["missing"].items() if k in current}
    save(DB, db)
    print(f"{name}: в Spotify {len(tracks)}, добавлено {added}, не найдено {len(st['missing'])}")
    for v in st["missing"].values():
        print("  не найдено:", v)


def yandex_token():
    """Вход по коду: блокирует до подтверждения или истечения кода."""
    def show(c):
        save(CODE, {"code": c.user_code, "url": c.verification_url, "expires": time.time() + c.expires_in})
        print(f"открой {c.verification_url} и введи код {c.user_code} (действует {c.expires_in} с)", flush=True)
    try:
        tok = Client().device_auth(show, device_name="Playlist sync")
        save(TOKEN, {"access_token": tok.access_token, "refresh_token": tok.refresh_token,
                     "expires": time.time() + (tok.expires_in or 0)})
    finally:
        CODE.unlink(missing_ok=True)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd == "check":
        tok = load(TOKEN, {})
        return check(Client(tok["access_token"]).init() if tok else Client())
    if cmd == "login":
        yandex_token()
        print("вход выполнен", flush=True)
    if not TOKEN.exists():
        sys.exit("нет входа в Яндекс: запусти login")
    with open(STATE / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        client = retry(lambda: Client(load(TOKEN, {})["access_token"]).init())
        reorder(client, sys.argv[2]) if cmd == "order" else sync(client)


if __name__ == "__main__":
    main()
