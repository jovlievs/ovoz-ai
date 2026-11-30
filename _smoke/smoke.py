"""End-to-end check of the guest flow against a running server.

Not part of the test suite: this one needs the web process, the worker and a
database. Run it from the project root with the server up.
"""

import re
import sys
import time

import httpx

BASE = "http://127.0.0.1:8000"
SHORT = "_smoke/test3s.wav"
LONG = "_smoke/test75s.wav"

passed = []
failed = []


def check(label, condition, detail=""):
    (passed if condition else failed).append(label)
    mark = "OK  " if condition else "XATO"
    print(f"  {mark}  {label}{('  — ' + str(detail)) if detail else ''}")


def post(client, token, path, source="upload"):
    with open(path, "rb") as handle:
        return client.post(
            "/jobs",
            files={"audio": ("test.wav", handle, "audio/wav")},
            data={"source": source, "csrf_token": token},
        )


def main() -> int:
    guest = httpx.Client(base_url=BASE, timeout=60, follow_redirects=False)

    print("\n[1] Sahifa va cookie'lar")
    page = guest.get("/")
    check("sahifa ochildi", page.status_code == 200, page.status_code)
    check("csrf cookie berildi", "ovoza_csrf" in guest.cookies)
    check("device cookie berildi", "ovoza_device" in guest.cookies)

    token = re.search(r'csrfToken:\s*"([^"]+)"', page.text).group(1)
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
    stranger_token = re.search(r'csrfToken:\s*"([^"]+)"', stranger_page.text).group(1)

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
    blocked_at = None
    accepted = 3  # the guest's three, already counted against this address
    for _ in range(40):
        response = post(stranger, stranger_token, SHORT)

        if response.status_code == 200:
            accepted += 1
            continue

        reason = response.json().get("error")
        if reason == "ip_rate":
            blocked_at = accepted
            break
        if reason == "trials_exhausted":
            stranger = httpx.Client(base_url=BASE, timeout=30)
            stranger_token = re.search(
                r'csrfToken:\s*"([^"]+)"', stranger.get("/").text
            ).group(1)
            continue
        break

    check(
        "cookie tozalash limitni aylanib o'tmadi",
        blocked_at is not None,
        f"{blocked_at} ta qabul qilingandan keyin to'sildi",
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
    check("job yakuniy holatga yetdi", final is not None, final and final["status"])
    if final:
        # No API key is configured in this environment, so the pipeline should
        # carry the job all the way to the backend and stop there with a
        # configuration error -- not with an audio or transport failure.
        check(
            "to'xtash sababi: API kaliti sozlanmagan",
            final["status"] == "failed" and "api key" in (final["error"] or "").lower(),
            final["error"],
        )

    print(f"\n{'=' * 58}")
    print(f"O'TDI: {len(passed)}   XATO: {len(failed)}")
    if failed:
        for name in failed:
            print(f"  - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
