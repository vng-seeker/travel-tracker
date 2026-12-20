"""Headless browser login to Famileo → writes /out/famileo_session.json.

Used by scripts/famileo_refresh_session.sh to regenerate the fallback session
when it expires (the direct API login is reCAPTCHA-gated, so a real browser is
needed once; the captured session — with REMEMBERME — lasts ~1 year).

Needs FAMILEO_EMAIL / FAMILEO_PASSWORD in the environment. Exits non-zero if the
login did not authenticate.
"""

import json
import os
import re
import time

EMAIL = os.environ["FAMILEO_EMAIL"]
PW = os.environ["FAMILEO_PASSWORD"]
OUT = os.environ.get("FAM_OUT", "/out/famileo_session.json")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as p:
    b = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
    ctx = b.new_context(
        locale="fr-FR",
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    )
    pg = ctx.new_page()
    pg.set_default_timeout(20000)
    pg.goto("https://www.famileo.com/login", wait_until="domcontentloaded", timeout=30000)
    pg.fill('input[name="_username"]', EMAIL)
    pg.fill('input[name="_password"]', PW)
    try:
        cb = pg.locator('input[type="checkbox"]').first  # "Rester connecté"
        if cb.count() and not cb.is_checked():
            cb.check()
    except Exception:
        pass
    try:
        pg.get_by_role("button", name=re.compile("me connecter", re.I)).click(timeout=5000)
    except Exception:
        pg.locator('button[type="submit"], input[type="submit"]').first.click()
    try:
        pg.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    pg.wait_for_timeout(3000)
    log("url_after", pg.url)

    r = ctx.request.get(
        "https://www.famileo.com/api/user/pad?include_subscription_when_no_manager=true",
        headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
    )
    authed = r.status == 200 and ("pad_id" in r.text() or "pads" in r.text())
    cookies = ctx.cookies()
    sess = [
        {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c.get("path", "/")}
        for c in cookies if "famileo" in c["domain"]
    ]
    with open(OUT, "w") as f:
        json.dump(sess, f)
    log("authenticated", authed, "cookies", sorted(c["name"] for c in cookies))
    b.close()

raise SystemExit(0 if authed else 2)
