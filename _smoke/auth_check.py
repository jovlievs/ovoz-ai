import re, time, httpx

BASE = "http://127.0.0.1:8000"
EMAIL = f"auth+{int(time.time())}@ovoza.test"
PASSWORD = "parol-12345"

def token_of(client, path="/"):
    page = client.get(path)
    m = re.search(r'data-csrf-token="([^"]+)"', page.text)
    if not m:
        m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    return m.group(1), page

a = httpx.Client(base_url=BASE, timeout=30, follow_redirects=False)
tok, _ = token_of(a, "/register")
r = a.post("/register", data={"email": EMAIL, "password": PASSWORD, "csrf_token": tok})
print(f"register           -> {r.status_code}")
print(f"  sessiya cookie   -> {'ovoza_session' in a.cookies}")

home = a.get("/", follow_redirects=True)
m = re.search(r"Maksimal (\d+) daqiqa", home.text)
g = re.search(r"(\d+) ta bepul sinov", home.text)
print(f"  bosh sahifa      -> {'LOGIN QILINGAN: ' + m.group(0) if m else ('MEHMON: ' + g.group(0) if g else '?')}")

print()
b = httpx.Client(base_url=BASE, timeout=30, follow_redirects=False)
tok, _ = token_of(b, "/login")
r = b.post("/login", data={"email": EMAIL, "password": PASSWORD, "csrf_token": tok})
print(f"login (yangi klient) -> {r.status_code}  (303 kutilgan)")
if r.status_code != 303:
    err = re.findall(r"<li>([^<]+)</li>", r.text)
    print(f"  xato             -> {err}")
print(f"  sessiya cookie   -> {'ovoza_session' in b.cookies}")

home = b.get("/", follow_redirects=True)
m = re.search(r"Maksimal (\d+) daqiqa", home.text)
g = re.search(r"(\d+) ta bepul sinov", home.text)
print(f"  bosh sahifa      -> {'LOGIN QILINGAN: ' + m.group(0) if m else ('MEHMON: ' + g.group(0) if g else '?')}")
print(f"  /history         -> {b.get('/history').status_code}  (200 kutilgan)")
