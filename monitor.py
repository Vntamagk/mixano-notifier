"""
Παρακολούθηση "ελεύθερων" περιστατικών στο mixano.dent.auth.gr
και ειδοποίηση στο κινητό μέσω ntfy.

Ρυθμίσεις (μεταβλητές περιβάλλοντος / GitHub Secrets):
  MIXANO_USER      κωδικός χρήστη φοιτητή            (υποχρεωτικό)
  MIXANO_PASS      συνθηματικό                        (υποχρεωτικό)
  NTFY_TOPIC       μυστικό όνομα καναλιού ntfy        (υποχρεωτικό)
  NTFY_SERVER      προαιρετικό, default https://ntfy.sh
  CASES_URL        προαιρετικό: απευθείας URL της σελίδας "ελεύθερα"
                   (αν το βάλεις, παρακάμπτεται η πλοήγηση στα μενού)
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
CASES_URL = os.environ.get("CASES_URL", "").strip()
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
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f"[notify] {r.status} {title}")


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


# ---------------------------------------------------------------- navigate
def open_free_cases(page) -> None:
    if CASES_URL:
        page.goto(CASES_URL, wait_until="networkidle", timeout=45000)
        return
    if not click_text(page, r"επιλογ[ήη]\s+περιστατικ"):
        # ίσως είμαστε σε άλλη σελίδα: πήγαινε στο προφίλ και ξαναδοκίμασε
        page.goto(f"{BASE}/user/myprofile.php", wait_until="networkidle", timeout=45000)
        if not click_text(page, r"επιλογ[ήη]\s+περιστατικ"):
            raise RuntimeError("Δεν βρέθηκε το μενού 'Επιλογή περιστατικών'")
    if not click_text(page, r"ελε[υύ]θερ"):
        raise RuntimeError("Δεν βρέθηκε η καρτέλα 'Ελεύθερα'")


# ---------------------------------------------------------------- parse
def extract_cases(page) -> list[str]:
    """Επιστρέφει το κείμενο κάθε γραμμής δεδομένων όλων των πινάκων της σελίδας."""
    rows = page.evaluate(
        """() => {
            const out = [];
            for (const tr of document.querySelectorAll('table tr')) {
                if (tr.querySelector('table')) continue;          // εξωτερικοί πίνακες layout
                const cells = [...tr.querySelectorAll('td')];
                if (cells.length < 2) continue;                    // headers / κενές
                const txt = cells.map(c => c.innerText.replace(/\\s+/g,' ').trim())
                                 .filter(Boolean).join(' | ');
                if (txt) out.push(txt);
            }
            return out;
        }"""
    )
    rows = [norm(r) for r in rows if norm(r)]
    # Αν η 1η στήλη είναι απλή αρίθμηση 1..N, την αφαιρούμε: αλλιώς όταν
    # φεύγει ένα περιστατικό "αλλάζουν" όλα τα επόμενα.
    firsts = [r.split(" | ", 1)[0] for r in rows]
    if rows and all(f.isdigit() for f in firsts):
        nums = [int(f) for f in firsts]
        if nums == list(range(nums[0], nums[0] + len(nums))) and nums[0] in (0, 1):
            rows = [r.split(" | ", 1)[1] if " | " in r else r for r in rows]
    return rows


def h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- main
def main() -> int:
    if not (USER and PASS):
        print("Λείπουν MIXANO_USER / MIXANO_PASS")
        return 2

    state = {"seen": [], "initialized": False, "fail_count": 0}
    if STATE_FILE.exists():
        state.update(json.loads(STATE_FILE.read_text(encoding="utf-8")))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=HEADLESS)
            page = browser.new_page(locale="el-GR")
            page.set_default_timeout(20000)
            try:
                login(page)
                open_free_cases(page)
                cases = extract_cases(page)
                if os.environ.get("DEBUG") == "1":
                    # Χωρίς περιεχόμενο (τα logs ενός public repo είναι δημόσια)
                    print(f"[debug] url={page.url} title={page.title()!r}")
                    print(f"[debug] πίνακες={page.locator('table').count()} "
                          f"γραμμές={len(cases)} πεδία/γραμμή={[c.count('|') + 1 for c in cases[:20]]}")
                cases_url = page.url
            except Exception:
                if os.environ.get("DEBUG") == "1":
                    dump_debug(page, "error")
                raise
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001
        state["fail_count"] = state.get("fail_count", 0) + 1
        print(f"ΣΦΑΛΜΑ: {e}")
        # Ειδοποίηση μόνο στην 3η συνεχόμενη αποτυχία (για να μην ενοχλεί σε προσωρινά προβλήματα)
        if state["fail_count"] == 3:
            notify("⚠️ Πρόβλημα στην παρακολούθηση",
                   f"3 συνεχόμενες αποτυχίες: {e}", tags="warning", priority="default")
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        return 1

    state["fail_count"] = 0
    print(f"Βρέθηκαν {len(cases)} ελεύθερα περιστατικά")

    seen = set(state["seen"])
    current = {h(c): c for c in cases}
    new = [txt for k, txt in current.items() if k not in seen]

    if not state["initialized"]:
        notify("✅ Η παρακολούθηση ξεκίνησε",
               f"Αυτή τη στιγμή υπάρχουν {len(cases)} ελεύθερα περιστατικά. "
               "Θα ειδοποιηθείς για κάθε καινούριο.",
               tags="white_check_mark", priority="default", click=cases_url)
        state["initialized"] = True
    elif new:
        if NOTIFY_DETAILS:
            body = "\n\n".join(new[:8]) + (f"\n\n…και άλλα {len(new) - 8}" if len(new) > 8 else "")
        else:
            body = "Άνοιξε τη Μηχανογράφηση → Επιλογή περιστατικών → Ελεύθερα."
        title = ("🦷 Νέο ελεύθερο περιστατικό" if len(new) == 1
                 else f"🦷 {len(new)} νέα ελεύθερα περιστατικά")
        notify(title, body, click=cases_url)

    # Κρατάμε μόνο hashes (όχι στοιχεία ασθενών). Κρατάμε και τα παλιά για
    # να μη ξαναειδοποιήσει αν ένα περιστατικό εξαφανιστεί και ξαναεμφανιστεί.
    state["seen"] = sorted(seen | set(current))[-5000:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
