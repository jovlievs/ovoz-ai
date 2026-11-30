"""Admin panel and the minute balance, over HTTP against a running server.

Cleans up after itself: every account it makes is on the reserved
@ovoza.test domain and is deleted at the end.
"""

import re
import sys
import time

import httpx

sys.path.insert(0, ".")

from sqlalchemy import delete, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Job, User  # noqa: E402

BASE = "http://127.0.0.1:8000"
PASSWORD = "admin-check-password"

passed, failed = [], []


def check(label, condition, detail=""):
    (passed if condition else failed).append(label)
    print(f"  {'OK  ' if condition else 'XATO'}  {label}{('  — ' + str(detail)) if detail else ''}")


def token_of(client, path):
    page = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text) or re.search(
        r'data-csrf-token="([^"]+)"', page.text
    )
    if match is None:
        raise AssertionError(f"{path}: CSRF token topilmadi")
    return match.group(1), page


def register(email):
    client = httpx.Client(base_url=BASE, timeout=30, follow_redirects=True)
    token, _ = token_of(client, "/register")
    client.post(
        "/register", data={"email": email, "password": PASSWORD, "csrf_token": token}
    )
    return client


def main() -> int:
    stamp = int(time.time())
    admin_email = f"admin+{stamp}@ovoza.test"
    user_email = f"user+{stamp}@ovoza.test"

    print("\n[1] Hisoblar yaratildi")
    admin_client = register(admin_email)
    user_client = register(user_email)

    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == admin_email))
        member = db.scalar(select(User).where(User.email == user_email))
        check("ro'yxatdan o'tgan hisob bepul daqiqa oldi",
              float(member.minute_balance) > 0, f"{member.minute_balance} daq")

        # ADMIN_EMAIL is read at sign-up, so promote directly for this check.
        admin.is_admin = True
        db.commit()
        admin_id, member_id = admin.id, member.id

    print("\n[2] Ruxsatlar")
    check("oddiy foydalanuvchiga /admin ko'rinmaydi",
          user_client.get("/admin").status_code == 404)
    check("oddiy foydalanuvchi grant qila olmaydi",
          user_client.get(f"/admin/users/{member_id}").status_code == 404)

    mehmon = httpx.Client(base_url=BASE, timeout=30, follow_redirects=False)
    check("mehmon /admin ga kira olmaydi",
          mehmon.get("/admin").status_code in (303, 401, 404))

    print("\n[3] Admin sahifalari")
    for path in ("/admin", "/admin/users", "/admin/jobs", f"/admin/users/{member_id}"):
        check(f"{path} ochildi", admin_client.get(path).status_code == 200)

    print("\n[4] Hisobni to'ldirish")
    token, _ = token_of(admin_client, "/admin/users")
    before = float(member.minute_balance)
    response = admin_client.post(
        f"/admin/users/{member_id}/grant",
        data={"minutes": "25", "note": "sinov", "csrf_token": token},
    )
    check("grant qabul qilindi", response.status_code == 200, response.status_code)

    with SessionLocal() as db:
        member = db.get(User, member_id)
        entries = sorted(member.ledger, key=lambda e: e.id)
        check("balans oshdi", float(member.minute_balance) == before + 25,
              f"{before} -> {member.minute_balance}")
        check("ledgerga yozildi", entries[-1].reason.value == "grant")
        check("qaysi admin qilgani saqlandi", entries[-1].actor_id == admin_id)
        check("ledger yig'indisi balansga teng",
              abs(sum(float(e.minutes) for e in entries) - float(member.minute_balance)) < 0.01)

    print("\n[5] Noto'g'ri grant rad etiladi")
    token, _ = token_of(admin_client, "/admin/users")
    bad = admin_client.post(
        f"/admin/users/{member_id}/grant",
        data={"minutes": "-5", "note": "", "csrf_token": token},
    )
    check("manfiy daqiqa rad etildi", bad.status_code == 400, bad.status_code)

    no_csrf = admin_client.post(
        f"/admin/users/{member_id}/grant",
        data={"minutes": "5", "note": "", "csrf_token": "yolgon"},
    )
    check("CSRF'siz grant rad etildi", no_csrf.status_code == 403, no_csrf.status_code)

    print(f"\n{'=' * 58}\nO'TDI: {len(passed)}   XATO: {len(failed)}")
    for name in failed:
        print(f"  - {name}")
    return 1 if failed else 0


def cleanup():
    with SessionLocal() as db:
        users = db.scalars(select(User).where(User.email.like("%@ovoza.test"))).all()
        for user in users:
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
