"""One real transcription, start to finish, against a running server.

Uses an actual Uzbek recording rather than a generated tone, so this exercises
the part a synthetic test cannot: whether the backend returns usable text for
the audio a browser actually produces.
"""

import pathlib
import re
import sys
import time

import httpx

BASE = "http://127.0.0.1:8000"
AUDIO = sys.argv[1] if len(sys.argv) > 1 else "_smoke/real.ogg"


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=120, follow_redirects=True)

    page = client.get("/")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    # The recording runs past the guest limit, so sign up first. That also
    # puts registration, the session cookie and the longer allowance on the
    # path this check covers.
    email = f"smoke+{int(time.time())}@ovoza.test"
    signup = client.post(
        "/register",
        data={"email": email, "password": "smoke-test-password", "csrf_token": token},
    )
    print(f"ro'yxatdan o'tish: {signup.status_code} ({email})")

    home = client.get("/")
    signed_in = "/logout" in home.text
    print(f"sessiya ochildi : {signed_in}")
    if not signed_in:
        print("kirish amalga oshmadi")
        return 1
    token = re.search(r'data-csrf-token="([^"]+)"', home.text).group(1)

    with open(AUDIO, "rb") as handle:
        response = client.post(
            "/jobs",
            files={"audio": (pathlib.Path(AUDIO).name, handle, "application/octet-stream")},
            data={"source": "recording", "csrf_token": token},
        )

    if response.status_code != 200:
        print(f"yuklash rad etildi: {response.status_code} {response.text[:300]}")
        return 1

    job = response.json()
    print(f"qabul qilindi   : {job['id']}")
    print(f"davomiyligi     : {job['duration_seconds']} soniya")
    print("\nkutilmoqda", end="", flush=True)

    deadline = time.time() + 180
    final = None

    while time.time() < deadline:
        body = client.get(f"/jobs/{job['id']}/status").json()
        if body["finished"]:
            final = body
            break
        print(".", end="", flush=True)
        time.sleep(2)

    print()

    if final is None:
        print("vaqt tugadi, job hali tugamadi")
        return 1

    print(f"\nholat           : {final['status']}")

    if final["status"] == "completed":
        print("\n" + "=" * 60)
        print(final["text"])
        print("=" * 60)
        return 0

    print(f"xato            : {final['error']}")
    return 1


def cleanup() -> None:
    """Remove the throwaway account and its job, nothing else.

    This runs against the development database, so it must leave real accounts
    and their work untouched.
    """
    sys.path.insert(0, ".")
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import Job, User

    with SessionLocal() as db:
        users = db.scalars(select(User).where(User.email.like("%@ovoza.test"))).all()
        for user in users:
            for job in db.scalars(select(Job).where(Job.user_id == user.id)).all():
                db.delete(job)
            db.delete(user)
        db.commit()
        print(f"\ntozalandi: {len(users)} sinov hisobi")


if __name__ == "__main__":
    try:
        code = main()
    finally:
        cleanup()
    sys.exit(code)
