"""What an ordinary account can see and do, over HTTP.

Covers the three things a signed-in user is promised -- their history, their
balance, and a way to ask for more -- plus what happens when the balance runs
out, which is the only one of them with a failure mode.
"""

import re
import sys
import time

import httpx

sys.path.insert(0, ".")

from sqlalchemy import delete, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Job, LedgerEntry, User  # noqa: E402

BASE = "http://127.0.0.1:8000"
PASSWORD = "user-check-password"
SHORT = "_smoke/test3s.wav"
LONG = "_smoke/test75s.wav"

passed, failed = [], []


def check(label, condition, detail=""):
    (passed if condition else failed).append(label)
    print(f"  {'OK  ' if condition else 'XATO'}  {label}{('  — ' + str(detail)) if detail else ''}")


def token_of(client, path="/"):
    page = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text) or re.search(
        r'data-csrf-token="([^"]+)"', page.text
    )
    if match is None:
        raise AssertionError(f"{path}: CSRF token topilmadi")
    return match.group(1), page


def main() -> int:
    email = f"user+{int(time.time())}@ovoza.test"
    client = httpx.Client(base_url=BASE, timeout=60, follow_redirects=True)

    print("\n[1] Ro'yxatdan o'tish")
    token, _ = token_of(client, "/register")
    client.post("/register", data={"email": email, "password": PASSWORD, "csrf_token": token})

    home = client.get("/")
    check("tizimga kirdi", "/logout" in home.text)
    check(
        "balans menyuda ko'rinadi va bosiladi",
        'class="chip"' in home.text and 'href="/balance"' in home.text,
    )
    check("balans bosh sahifada ko'rinadi", "Balansingiz" in home.text)

    print("\n[2] Balans sahifasi")
    page = client.get("/balance")
    check("/balance ochildi", page.status_code == 200, page.status_code)
    check("joriy balans ko'rsatilgan", "daqiqa qoldi" in page.text)
    check("boshlang'ich daqiqalar ledgerda", "boshlang'ich" in page.text)
    check("Telegram havolasi bor", "t.me/" in page.text)
    check("murojaat uchun pochta ko'rsatilgan", email in page.text)

    print("\n[3] Tarix")
    history = client.get("/history")
    check("/history ochildi", history.status_code == 200, history.status_code)
    check("bo'sh tarix to'g'ri ko'rsatilgan", "Birinchisini boshlang" in history.text)

    print("\n[4] Transkripsiya balansdan yechiladi")
    token, _ = token_of(client, "/")
    with open(SHORT, "rb") as handle:
        response = client.post(
            "/jobs",
            files={"audio": ("test.wav", handle, "audio/wav")},
            data={"source": "upload", "csrf_token": token},
        )
    check("yuklash qabul qilindi", response.status_code == 200, response.status_code)
    job_id = response.json()["id"] if response.status_code == 200 else None

    with SessionLocal() as db:
        account = db.scalar(select(User).where(User.email == email))
        check("balans kamaydi", float(account.minute_balance) < 10,
              f"{account.minute_balance} daq")
        reasons = [entry.reason.value for entry in account.ledger]
        check("ledgerda 'usage' qatori paydo bo'ldi", "usage" in reasons, reasons)
        user_id = account.id

    check("yangi job tarixda ko'rinadi",
          job_id is not None and job_id[:8] in client.get("/history").text
          or "s</td>" in client.get("/history").text)

    print("\n[5] Balans tugaganda")
    with SessionLocal() as db:
        account = db.get(User, user_id)
        account.minute_balance = 0.1
        db.commit()

    token, _ = token_of(client, "/")
    with open(LONG, "rb") as handle:
        refused = client.post(
            "/jobs",
            files={"audio": ("long.wav", handle, "audio/wav")},
            data={"source": "upload", "csrf_token": token},
        )
    body = refused.json() if refused.status_code != 200 else {}
    check("yetarli balans yo'qligi aniqlandi", refused.status_code == 402,
          refused.status_code)
    check("sabab tushunarli", body.get("error") == "insufficient_balance", body.get("message"))
    check("to'ldirish sahifasiga yo'naltiradi", body.get("action_url") == "/balance",
          body.get("action_url"))

    print("\n[6] Admin sahifalari yopiq")
    check("/admin 404 qaytaradi", client.get("/admin").status_code == 404)

    print(f"\n{'=' * 58}\nO'TDI: {len(passed)}   XATO: {len(failed)}")
    for name in failed:
        print(f"  - {name}")
    return 1 if failed else 0


def cleanup():
    with SessionLocal() as db:
        users = db.scalars(select(User).where(User.email.like("%@ovoza.test"))).all()
        for user in users:
            db.execute(delete(LedgerEntry).where(LedgerEntry.user_id == user.id))
            db.execute(delete(Job).where(Job.user_id == user.id))
            db.delete(user)
        db.commit()
        print(f"tozalandi: {len(users)} hisob")


if __name__ == "__main__":
    try:
        code = main()
    finally:
        cleanup()
    sys.exit(code)
