"""End-to-end check of the guest flow against a running server.

Not part of the test suite: this one needs the web process, the worker and a
database. Run it from the project root with the server up.

It runs against the development database, so it cleans up **only the rows it
created**, tracked by id as it goes. It must never truncate a table: doing
that once already deleted a real account somebody was in the middle of using,
and the symptom -- a browser holding a session for a user that no longer
exists, silently demoted to guest limits -- was far from obvious.

Transcription is billed per minute, and this script deliberately uploads a
dozen files to prove the per-address cap works. Point the worker somewhere
harmless so a run costs nothing::

    STT_API_URL=http://127.0.0.1:9 python -m app.worker

The jobs then fail at the transport, which is all section 8 needs: it checks
that work reaches a terminal state, not what the backend thought of a sine
tone.
"""

import re
import sys
import time
from datetime import datetime, timezone

import httpx

sys.path.insert(0, ".")

from sqlalchemy import delete, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Device, Job, User  # noqa: E402

#: Every job this script creates, so cleanup can be exact.
CREATED_JOBS: list[str] = []

#: Emails this script registers. The domain is reserved for testing and will
#: never collide with a real sign-up.
TEST_EMAIL_DOMAIN = "@ovoza.test"

BASE = "http://127.0.0.1:8000"
SHORT = "_smoke/test3s.wav"
LONG = "_smoke/test75s.wav"

passed = []
failed = []


def check(label, condition, detail=""):
    (passed if condition else failed).append(label)
    mark = "OK  " if condition else "XATO"
    print(f"  {mark}  {label}{('  — ' + str(detail)) if detail else ''}")


def csrf_from(text):
    """Pull the CSRF token out of a rendered page.

    Pages carry it either in a form field or on a script tag's data
    attribute; which one depends on the page, so look for both.
    """
    match = re.search(r'name="csrf_token" value="([^"]+)"', text) or re.search(
        r'data-csrf-token="([^"]+)"', text
    )
    if match is None:
        raise AssertionError("sahifada CSRF token topilmadi")
    return match.group(1)


def post(client, token, path, source="upload"):
    with open(path, "rb") as handle:
        response = client.post(
            "/jobs",
            files={"audio": ("test.wav", handle, "audio/wav")},
            data={"source": source, "csrf_token": token},
        )

    if response.status_code == 200:
        CREATED_JOBS.append(response.json()["id"])

    return response


def cleanup(started_at: datetime) -> None:
    """Remove exactly what this run added, and nothing else."""
    with SessionLocal() as db:
        jobs = db.scalars(
            select(Job).where(Job.public_id.in_(CREATED_JOBS))
        ).all() if CREATED_JOBS else []

        device_ids = {job.device_id for job in jobs if job.device_id}

        for job in jobs:
            db.delete(job)
        db.flush()

        # Devices this run minted: created during it, and with nothing left
        # pointing at them now that their jobs are gone.
        for device_id in device_ids:
            device = db.get(Device, device_id)
            if device is None or device.created_at < started_at:
                continue
            if db.scalar(select(Job).where(Job.device_id == device_id)) is None:
                db.delete(device)

        db.execute(delete(User).where(User.email.like(f"%{TEST_EMAIL_DOMAIN}")))
        db.commit()

        print(f"\ntozalandi: {len(jobs)} job, {len(device_ids)} qurilma")


def main() -> int:
    guest = httpx.Client(base_url=BASE, timeout=60, follow_redirects=False)

    print("\n[1] Sahifa va cookie'lar")
    page = guest.get("/")
    check("sahifa ochildi", page.status_code == 200, page.status_code)
    check("csrf cookie berildi", "ovoza_csrf" in guest.cookies)
    check("device cookie berildi", "ovoza_device" in guest.cookies)

    token = csrf_from(page.text)
    left = re.search(r"(\d+) ta bepul sinov qoldi", page.text).group(1)
    check("boshida 3 ta sinov ko'rsatildi", left == "3", left)

    print("\n[2] CSRF himoyasi")
    bad = post(guest, "yolgon-token", SHORT)
    check("soxta token rad etildi", bad.status_code == 403, bad.status_code)

    print("\n[3] Davomiylik serverda o'lchanadi")
    too_long = post(guest, token, LONG)
    check("75 soniyalik audio rad etildi", too_long.status_code == 429, too_long.status_code)
    check(
        "ro'yxatdan o'tish taklif qilindi",
        too_long.status_code == 429 and too_long.json().get("needs_login") is True,
    )
    check(
        "rad etish sinovni sarflamadi",
        re.search(r"(\d+) ta bepul", guest.get("/").text).group(1) == "3",
    )

    print("\n[4] Uchta bepul sinov")
    job_ids = []
    for attempt in range(1, 4):
        response = post(guest, token, SHORT)

        # The per-address cap counts every job from here in the last day,
        # including real work already in the development database. Rather
        # than predicting the headroom from configuration -- which the server
        # may have been started with an override for -- find out by asking,
        # and say so plainly instead of reporting failures that are about the
        # database rather than the code.
        if response.status_code == 429 and response.json().get("error") == "ip_rate":
            print(
                "\n  TO'XTATILDI  bu IP uchun kunlik limit to'lgan, "
                "qolgan tekshiruvlar uchun joy yo'q."
            )
            print("  Yo'llari:")
            print("    - oyna suriluvchi: eng eski job 24 soatdan keyin chiqadi, yoki")
            print("    - serverni ko'tarilgan limit bilan ishga tushiring:")
            print(
                "        IP_DAILY_JOB_LIMIT=300 .venv/Scripts/python -m "
                "uvicorn app.main:app"
            )
            print(f"\n{'=' * 58}\nO'TDI: {len(passed)}   XATO: {len(failed)}")
            return 1 if failed else 0

        ok = response.status_code == 200
        check(f"{attempt}-sinov qabul qilindi", ok, response.status_code)
        if not ok:
            break
        body = response.json()
        job_ids.append(body["id"])
        check(
            f"  qolgan sinov = {3 - attempt}",
            body["trials_left"] == 3 - attempt,
            body["trials_left"],
        )
        check("  davomiylik o'lchandi", abs(body["duration_seconds"] - 3.0) < 0.3,
              body["duration_seconds"])

    print("\n[5] To'rtinchisi to'siladi")
    fourth = post(guest, token, SHORT)
    check("4-sinov rad etildi", fourth.status_code == 429, fourth.status_code)
    check(
        "sabab: sinovlar tugadi",
        fourth.status_code == 429 and fourth.json().get("error") == "trials_exhausted",
    )

    print("\n[6] Brauzerdan limitni aylanib o'tib bo'lmaydi")
    # A fresh client with no device cookie is a new visitor, exactly as if the
    # browser had cleared its storage. It gets new trials -- the per-address
    # cap is what stops this being unlimited.
    stranger = httpx.Client(base_url=BASE, timeout=30)
    stranger_page = stranger.get("/")
    stranger_token = csrf_from(stranger_page.text)

    check(
        "boshqa job'ni o'qib bo'lmaydi",
        stranger.get(f"/jobs/{job_ids[0]}/status").status_code == 404,
    )
    check(
        "begona natija sahifasi ko'rinmaydi",
        stranger.get(f"/j/{job_ids[0]}").status_code == 404,
    )

    print("\n[7] IP bo'yicha kunlik limit")
    # Clearing cookies mints a new visitor with fresh trials, so keep doing
    # exactly that. The per-address cap is the thing that has to stop it.
    #
    # How many attempts that takes depends on the configured limit and on
    # what is already in the database, so keep going until the cap answers
    # rather than predicting a number. The loop is bounded only so a broken
    # limit fails the check instead of running forever.
    blocked = False
    accepted = 0

    for _ in range(120):
        response = post(stranger, stranger_token, SHORT)

        if response.status_code == 200:
            accepted += 1
            continue

        reason = response.json().get("error")
        if reason == "ip_rate":
            blocked = True
            break
        if reason == "trials_exhausted":
            stranger = httpx.Client(base_url=BASE, timeout=30)
            stranger_token = csrf_from(stranger.get("/").text)
            continue
        break

    check(
        "cookie tozalash limitni aylanib o'tmadi",
        blocked,
        f"{accepted} ta qabul qilindi, keyin to'sildi",
    )

    print("\n[8] Worker job'ni oldi")
    deadline = time.time() + 30
    final = None
    while time.time() < deadline:
        body = guest.get(f"/jobs/{job_ids[0]}/status").json()
        if body["finished"]:
            final = body
            break
        time.sleep(1)
    # What the backend makes of a sine tone is its business. What this checks
    # is that the pipeline carried the job all the way to a terminal state:
    # claimed, converted, submitted, polled, recorded. Asserting a particular
    # verdict would only pin down the test audio.
    check("job yakuniy holatga yetdi", final is not None, final and final["status"])
    if final:
        check(
            "yakuniy holat to'g'ri qayd etildi",
            final["status"] in {"completed", "failed"},
            f"{final['status']}: {final['error'] or final['text']}",
        )

    print(f"\n{'=' * 58}")
    print(f"O'TDI: {len(passed)}   XATO: {len(failed)}")
    if failed:
        for name in failed:
            print(f"  - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    started = datetime.now(timezone.utc)
    try:
        code = main()
    finally:
        # Runs even when a check fails, so a broken run does not leave rows
        # behind that would skew the next one's per-address count.
        cleanup(started)
    sys.exit(code)
