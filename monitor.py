"""
Παρακολούθηση "ελεύθερων" περιστατικών στο mixano.dent.auth.gr
και ειδοποίηση στο κινητό μέσω ntfy.

Ρυθμίσεις (μεταβλητές περιβάλλοντος / GitHub Secrets):
  MIXANO_USER      κωδικός χρήστη φοιτητή            (υποχρεωτικό)
  MIXANO_PASS      συνθηματικό                        (υποχρεωτικό)
  NTFY_TOPIC       μυστικό όνομα καναλιού ntfy        (υποχρεωτικό)
  NTFY_SERVER      προαιρετικό, default https://ntfy.sh
  CATEGORIES       ποιες κατηγορίες να παρακολουθεί, default "4" (Ελεύθερα).
                   π.χ. "4,5" = Ελεύθερα + Ελεύθερα-Ουλίτιδες
                   (1 Τέταρτο, 2 Συνολική, 3 ASA, 4 Ελεύθερα, 5 Ελ.-Ουλίτιδες, 6 Μεμ. Ολικές)
  NOTIFY_DETAILS   "1" = η ειδοποίηση περιέχει το κείμενο της γραμμής
                   του πίνακα. Default "0" = μόνο πλήθος νέων περιστατικών
                   (για να μη φεύγουν στοιχεία ασθενών σε τρίτο server).
  STATE_FILE       default state.json
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE = "https://mixano.dent.auth.gr"
LOGIN_URL = os.environ.get("LOGIN_URL", f"{BASE}/foitites/login_foitites.php")
USER = os.environ.get("MIXANO_USER", "")
PASS = os.environ.get("MIXANO_PASS", "")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NOTIFY_DETAILS = os.environ.get("NOTIFY_DETAILS", "0") == "1"
STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
DEBUG_DIR = Path(os.environ.get("DEBUG_DIR", "debug"))
HEADLESS = os.environ.get("HEADLESS", "1") == "1"


# ---------------------------------------------------------------- ntfy
def notify(title: str, message: str, tags: str = "tooth", priority: str = "high",
           click: str | None = None) -> None:
    if not NTFY_TOPIC:
        print(f"[notify skipped – no NTFY_TOPIC] {title}: {message}")
        return
    payload = {
        "topic": NTFY_TOPIC,
        "title": title,
        "message": message,
        "tags": tags.split(","),
        "priority": {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}[priority],
    }
    if click:
        payload["click"] = click
    req = urllib.request.Request(
        NTFY_SERVER,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                print(f"[notify] {r.status} {title}")
                return
        except Exception as e:  # noqa: BLE001
            print(f"[notify] αποτυχία ({attempt + 1}/3): {e}")
            time.sleep(3)


# ---------------------------------------------------------------- helpers
def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def dump_debug(page, name: str) -> None:
    DEBUG_DIR.mkdir(exist_ok=True)
    try:
        page.screenshot(path=str(DEBUG_DIR / f"{name}.png"), full_page=True)
        (DEBUG_DIR / f"{name}.html").write_text(page.content(), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        print(f"[debug] could not dump {name}: {e}")


def visible(locator) -> bool:
    try:
        return locator.count() > 0 and locator.first.is_visible()
    except Exception:  # noqa: BLE001
        return False


def click_text(page, pattern: str, timeout: int = 8000) -> bool:
    """Κάνει κλικ στο πρώτο ορατό link/κουμπί/tab που ταιριάζει στο regex."""
    rx = re.compile(pattern, re.I)
    for role in ("link", "button", "tab"):
        loc = page.get_by_role(role, name=rx)
        if visible(loc):
            loc.first.click(timeout=timeout)
            page.wait_for_load_state("networkidle", timeout=20000)
            return True
    loc = page.get_by_text(rx)
    if visible(loc):
        loc.first.click(timeout=timeout)
        page.wait_for_load_state("networkidle", timeout=20000)
        return True
    return False


# ---------------------------------------------------------------- login
def login(page) -> None:
    page.goto(LOGIN_URL, wait_until="networkidle", timeout=45000)
    pw = page.locator("input[type=password]")
    if not visible(pw):
        # Η σελίδα δείχνει πρώτα ένα κουμπί "Είσοδος"
        click_text(page, r"^\s*είσοδος\s*$") or click_text(page, r"είσοδος|login|σύνδεση")
        pw = page.locator("input[type=password]")
        pw.first.wait_for(state="visible", timeout=20000)

    # Πεδίο χρήστη: το πρώτο ορατό text/email/number input της ίδιας φόρμας
    form = pw.first.locator("xpath=ancestor::form[1]")
    scope = form if form.count() else page
    user_box = scope.locator(
        "input:not([type]), input[type=text], input[type=email], input[type=number], input[type=tel]"
    )
    user_field = None
    for i in range(user_box.count()):
        if user_box.nth(i).is_visible():
            user_field = user_box.nth(i)
            break
    if user_field is None:
        raise RuntimeError("Δεν βρέθηκε πεδίο ονόματος χρήστη στη φόρμα σύνδεσης")

    user_field.fill(USER)
    pw.first.fill(PASS)

    submit = scope.locator("button[type=submit], input[type=submit], button:not([type])")
    if visible(submit):
        submit.first.click()
    else:
        pw.first.press("Enter")
    page.wait_for_load_state("networkidle", timeout=45000)
    time.sleep(1)

    if visible(page.locator("input[type=password]")):
        raise RuntimeError("Η σύνδεση απέτυχε (η φόρμα κωδικού είναι ακόμα εκεί) – λάθος στοιχεία;")


# ---------------------------------------------------------------- cases
# Η σελίδα "Ελεύθερα" (web_istorika.php?case=4) δείχνει ΕΝΑ περιστατικό τη φορά:
#   "Προβάλλεται το 1o από τα N περιστατικά."
#   <h3>Σχέδιο θεραπείας ασθενή με κωδικό διανομής 47996</h3>
#   <div><b>Σημειώσεις περιστατικού : </b> ...</div>
#   <table> Δόντι | Θεραπεία | Σημειώσεις </table>
# και βελάκι "next" (img alt=next) για το επόμενο.
CATEGORIES = [c.strip() for c in (os.environ.get("CATEGORIES") or "4").split(",") if c.strip()]
CATEGORY_NAMES = {"1": "Τέταρτο", "2": "Συνολική Αντιμετώπιση", "3": "ASA", "4": "Ελεύθερα",
                  "5": "Ελεύθερα - Ουλίτιδες", "6": "Μεμονωμένες Ολικές"}

READ_CASE_JS = r"""() => {
    const c = document.querySelector('#content') || document.body;
    const txt = c.innerText || '';
    const total = (txt.match(/από τα\s+(\d+)\s+περιστατικ/) || [])[1];
    const h3 = [...c.querySelectorAll('h3')].find(h => /κωδικό διανομής/i.test(h.innerText));
    if (!h3) return {total: total ? +total : 0, code: null};
    const code = (h3.innerText.match(/(\d+)\s*$/) || [])[1] || h3.innerText.trim();
    let notes = '', rows = [];
    for (let el = h3.nextElementSibling; el && el.tagName !== 'H3'; el = el.nextElementSibling) {
        if (!notes && /Σημειώσεις περιστατικού/i.test(el.innerText || ''))
            notes = el.innerText.replace(/Σημειώσεις περιστατικού\s*:?/i, '').replace(/\s+/g, ' ').trim();
        if (el.tagName === 'TABLE' && !rows.length) {
            for (const tr of el.querySelectorAll('tr')) {
                const tds = [...tr.querySelectorAll('td')].map(td => td.innerText.replace(/\s+/g, ' ').trim());
                if (tds.length) rows.push(tds);
            }
        }
    }
    const next = [...c.querySelectorAll('a')].find(a => a.querySelector('img[alt=next][src*="front"]'));
    const nextHref = next && next.getAttribute('href') !== '#' ? next.href : null;
    return {total: total ? +total : 0, code, notes, rows, nextHref, url: location.href};
}"""


def read_category(page, cat: str) -> list[dict]:
    url = f"{BASE}/foitites/web_istorika.php?case={cat}"
    page.goto(url, wait_until="networkidle", timeout=45000)
    if visible(page.locator("input[type=password]")):
        raise RuntimeError("Η συνεδρία έληξε / δεν είμαστε συνδεδεμένοι")
    cases, seen_codes = [], set()
    info = page.evaluate(READ_CASE_JS)
    total = info.get("total", 0)
    for _ in range(max(total, 1) + 2):  # όριο ασφαλείας
        if not info.get("code") or info["code"] in seen_codes:
            break
        seen_codes.add(info["code"])
        info["category"] = cat
        cases.append(info)
        if not info.get("nextHref") or len(cases) >= total:
            break
        page.goto(info["nextHref"], wait_until="networkidle", timeout=45000)
        info = page.evaluate(READ_CASE_JS)
    if total and len(cases) < total:
        print(f"[warn] κατηγορία {cat}: διαβάστηκαν {len(cases)} από {total}")
    return cases, total


def format_case(c: dict) -> str:
    lines = [f"Ασθενής {c['code']}" + (f" ({CATEGORY_NAMES.get(c['category'], c['category'])})"
                                       if len(CATEGORIES) > 1 else "")]
    if c.get("notes"):
        lines.append(f"Σημ.: {c['notes']}")
    for r in c.get("rows", []):
        r = [x for x in r if x]
        if len(r) >= 2 and r[1].strip().upper() == "ΕΞΕΤΑΣΤΗΣ":
            lines.append(f"Εξεταστής: {r[0]}")
        elif r:
            lines.append("• " + " – ".join(r))
    return "\n".join(lines)


# ---------------------------------------------------------------- main
def main() -> int:
    if not (USER and PASS):
        print("Λείπουν MIXANO_USER / MIXANO_PASS")
        return 2

    state = {"seen": [], "initialized": False, "fail_count": 0}
    if STATE_FILE.exists():
        state.update(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    state.setdefault("version", 1)
    if state["version"] < 2:          # αλλαγή μορφής: ξεκινάμε από την αρχή
        state.update({"seen": [], "initialized": False, "version": 2})

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=HEADLESS)
            page = browser.new_page(locale="el-GR")
            page.set_default_timeout(20000)
            try:
                login(page)
                cases, totals = [], {}
                for cat in CATEGORIES:
                    cs, tot = read_category(page, cat)
                    cases += cs
                    totals[cat] = tot
                if os.environ.get("DEBUG") == "1":
                    print(f"[debug] totals={totals} διαβάστηκαν={len(cases)} "
                          f"γραμμές/περιστατικό={[len(c['rows']) for c in cases]}")
            except Exception:
                if os.environ.get("DEBUG") == "1":
                    dump_debug(page, "error")
                raise
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001
        state["fail_count"] = state.get("fail_count", 0) + 1
        print(f"ΣΦΑΛΜΑ: {e}")
        if state["fail_count"] in (3, 50, 300):   # 15', ~4 ώρες, ~1 μέρα
            notify("⚠️ Πρόβλημα στην παρακολούθηση",
                   f"{state['fail_count']} συνεχόμενες αποτυχίες: {e}", tags="warning", priority="default")
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        return 1

    if state.get("fail_count", 0) >= 3:
        notify("✅ Η παρακολούθηση λειτουργεί ξανά", "Όλα κανονικά.", tags="white_check_mark",
               priority="default")
    state["fail_count"] = 0
    print(f"Βρέθηκαν {len(cases)} περιστατικά ({totals})")

    seen = set(state["seen"])
    key = lambda c: f"{c['category']}:{c['code']}"
    new = [c for c in cases if key(c) not in seen]
    list_url = f"{BASE}/foitites/web_istorika.php?case={CATEGORIES[0]}"

    if not state["initialized"]:
        body = f"Αυτή τη στιγμή υπάρχουν {len(cases)} ελεύθερα περιστατικά."
        if NOTIFY_DETAILS and cases:
            body += "\n\n" + "\n\n".join(format_case(c) for c in cases[:5])
        notify("✅ Η παρακολούθηση ξεκίνησε", body, tags="white_check_mark",
               priority="default", click=list_url)
        state["initialized"] = True
    else:
        for c in new[:5]:
            body = (format_case(c) if NOTIFY_DETAILS
                    else "Άνοιξε τη Μηχανογράφηση → Επιλογή περιστατικών → Ελεύθερα.")
            notify(f"🦷 Νέο ελεύθερο περιστατικό {c['code']}", body, click=c.get("url") or list_url)
        if len(new) > 5:
            notify(f"🦷 …και άλλα {len(new) - 5} νέα περιστατικά", "Δες τη σελίδα.", click=list_url)

    state["seen"] = list(dict.fromkeys(state["seen"] + [key(c) for c in cases]))[-3000:]
    # μία εγγραφή την ημέρα: δείχνει ότι τρέχει & κρατά το repo "ενεργό" για το GitHub
    state["last_ok_day"] = time.strftime("%Y-%m-%d")
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
