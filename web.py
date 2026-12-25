"""Сайт авторизации: Яндекс, ключи приложения Spotify, вход в Spotify.

Запускается по требованию, открывается по секретной ссылке и сам выключается,
когда всё готово. Слушает только localhost, HTTPS даёт обратный прокси.
"""
import html, json, os, re, secrets, threading, time, urllib.error, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sync

PUBLIC_URL = os.environ["PUBLIC_URL"].rstrip("/")
PORT = int(os.environ.get("PORT", "8091"))
CALLBACK = "/spotify/callback"
KEYS, USER, PAGE_FILE = (sync.STATE / n for n in ("spotify.json", "spotify-user.json", "auth-page.json"))
TEMPLATE = Path(__file__).with_name("page.html").read_text()
STATES, STATES_LOCK = {}, threading.Lock()
yandex = {"thread": None, "error": ""}


def page_path():
    if not PAGE_FILE.exists():
        sync.save(PAGE_FILE, {"path": "/spotify/" + secrets.token_hex(16)})
    return sync.load(PAGE_FILE, {})["path"]


def new_state():
    now = time.time()
    with STATES_LOCK:
        for k in [k for k, t in STATES.items() if now - t > 3600]:
            del STATES[k]
        st = secrets.token_urlsafe(24)
        STATES[st] = now
    return st


def take_state(st):
    with STATES_LOCK:
        return time.time() - STATES.pop(st, 0) < 3600


def yandex_login():
    try:
        sync.yandex_token()
        yandex["error"] = ""
        print("Яндекс: вход выполнен", flush=True)
    except Exception as e:
        yandex["error"] = "Код не подтверждён. Получи новый."
        print("Яндекс:", type(e).__name__, flush=True)


def start_yandex():
    t = yandex["thread"]
    if not (t and t.is_alive()):
        sync.CODE.unlink(missing_ok=True)
        yandex["error"] = ""
        yandex["thread"] = threading.Thread(target=yandex_login, daemon=True)
        yandex["thread"].start()
        for _ in range(50):
            if sync.CODE.exists() or not yandex["thread"].is_alive():
                break
            time.sleep(0.2)


def step(n, title, done, body):
    mark = '<span class="ok">Готово</span>' if done else ""
    return f'<section><h2>{n}. {title} {mark}</h2>{body}</section>'


def render(path, note=""):
    form = f'<form method="post" action="{path}">'
    has_y, has_k, has_u = sync.TOKEN.exists(), KEYS.exists(), USER.exists()
    t = yandex["thread"]
    code = sync.load(sync.CODE, None) if t and t.is_alive() else None
    if code:
        y = (f'<p>Открой <a href="{html.escape(code["url"])}" target="_blank" rel="noreferrer">страницу Яндекса</a> '
             f'и введи код:</p><p class="code">{html.escape(code["code"])}</p>'
             f'<p>Код действует пять минут.</p><a class="button" href="{path}">Я ввёл код</a>')
    else:
        err = f'<p class="note">{yandex["error"]}</p>' if yandex["error"] else ""
        y = err + form + f'<button name="action" value="yandex">{"Войти заново" if has_y else "Получить код"}</button></form>'
    k = (f'<p>Создай приложение в <a href="https://developer.spotify.com/dashboard" target="_blank" rel="noreferrer">'
         f'кабинете Spotify</a>, отметь Web API и укажи Redirect URI:</p>'
         f'<input readonly aria-label="Redirect URI" value="{PUBLIC_URL}{CALLBACK}">' + form +
         '<label>Client ID<input name="id" required autocomplete="off"></label>'
         '<label>Client secret<input name="secret" type="password" required autocomplete="off"></label>'
         '<button name="action" value="keys">Сохранить ключи</button></form>')
    if has_k:
        k = f"<details><summary>Заменить ключи</summary>{k}</details>"
        u = ('<p>Нужен только для «Любимых треков». Доступ на чтение, действует 180 дней.</p>' + form +
             f'<button name="action" value="spotify">{"Войти заново" if has_u else "Войти в Spotify"}</button></form>')
    else:
        u = "<p>Сначала сохрани ключи.</p>"
    end = form + '<button name="action" value="finish">Завершить и запустить перенос</button></form>' if has_y else ""
    return (note and f'<p class="note" role="status">{html.escape(note)}</p>') + step(1, "Яндекс Музыка", has_y, y) \
        + step(2, "Ключи Spotify", has_k, k) + step(3, "Вход в Spotify", has_u, u) + end


def save_keys(cid, secret):
    if not all(re.fullmatch(r"\w{20,64}", x) for x in (cid, secret)):
        return "Ключи выглядят неполными. Скопируй их ещё раз."
    try:
        sync.api_token(cid, secret)
    except urllib.error.HTTPError as e:
        return "Spotify не принял ключи." if e.code in (400, 401) else f"Ошибка Spotify: {e.code}."
    except OSError:
        return "Нет связи со Spotify, попробуй ещё раз."
    if sync.load(KEYS, {}).get("id") != cid:
        USER.unlink(missing_ok=True)  # вход привязан к прежнему приложению
    sync.save(KEYS, {"id": cid, "secret": secret})
    return "Ключи сохранены."


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def send(self, body, code=200):
        data = TEMPLATE.replace("{{body}}", body).encode()
        self.reply(code, {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(data))})
        self.wfile.write(data)

    def redirect(self, url):
        self.reply(303, {"Location": url, "Content-Length": "0"})

    def reply(self, code, headers):
        self.send_response(code)
        for k, v in {**headers, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                     "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}.items():
            self.send_header(k, v)
        self.end_headers()

    def is_page(self):
        # к ссылке могут добавиться параметры, например utm_source
        path = self.path.partition("?")[0].rstrip("/")
        return secrets.compare_digest(path.encode(), self.server.page.encode())

    def do_GET(self):
        if self.is_page():
            return self.send(render(self.server.page))
        path, _, query = self.path.partition("?")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        if path != CALLBACK or not take_state(q.get("state", "")):
            return self.send_error(404)
        self.send(render(self.server.page, self.spotify_callback(q)))

    def spotify_callback(self, q):
        if "code" not in q:
            return "Доступ к Spotify не разрешён."
        keys = sync.load(KEYS, {})
        try:
            t = sync.token_request(keys["id"], keys["secret"], grant_type="authorization_code",
                                   code=q["code"], redirect_uri=PUBLIC_URL + CALLBACK)
            sync.save(USER, {"refresh_token": t["refresh_token"], "issued": time.time()})
            return f"Вход выполнен. Любимых треков: {len(sync.spotify_liked()[1])}."
        except Exception as e:
            print("Spotify:", type(e).__name__, getattr(e, "code", ""), flush=True)
            return "Spotify не дал доступ. Попробуй ещё раз."

    def do_POST(self):
        if not self.is_page():
            return self.send_error(404)
        size = min(int(self.headers.get("Content-Length") or 0), 4000)
        f = {k: v[0].strip() for k, v in urllib.parse.parse_qs(self.rfile.read(size).decode()).items()}
        action, note = f.get("action"), ""
        if action == "yandex":
            start_yandex()
        elif action == "keys":
            note = save_keys(f.get("id", ""), f.get("secret", ""))
        elif action == "spotify" and KEYS.exists():
            return self.redirect("https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(dict(
                response_type="code", client_id=sync.load(KEYS, {})["id"], scope="user-library-read",
                redirect_uri=PUBLIC_URL + CALLBACK, state=new_state())))
        elif action == "finish" and sync.TOKEN.exists():
            PAGE_FILE.unlink(missing_ok=True)
            self.send('<p class="note">Готово. Перенос запущен, страницу можно закрыть.</p>')
            threading.Thread(target=self.server.shutdown).start()
            return
        self.send(render(self.server.page, note))

    def log_message(self, *args):
        pass  # в адресе секрет


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    server.page = page_path()
    print("страница авторизации:", PUBLIC_URL + server.page, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
