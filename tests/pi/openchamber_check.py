#!/usr/bin/env python3
"""Drive a running OpenChamber the way a user would and report what works: for `openjail --pi chamber`
(openchamber-pi-connector) and, as the reference, `openjail chamber` (opencode). Manual check, not a CI test: needs
Python Playwright and Chrome/Chromium, and the jail's model pointed at tests/pi/fake_openai.py with the scenario below.

    python3 fake_openai.py --host 0.0.0.0 --port 18080 --scenario <(openchamber_check.py --scenario) --record rec.jsonl &
    openchamber_check.py http://127.0.0.1:3300/ --password PW --project JAILNAME --out /tmp/oc   # screenshots and traffic: /tmp/oc*

Steps: log in; new session; "please look at a.txt" (a bash tool call, then text); "push it" (`git push` with
`"git push *": "ask"` in the permission config: a permission card must appear), "Allow once", the turn must end.
Each check prints PASS/FAIL; exit 1 on a failure. Traffic to /api is saved for comparing with the reference.
"""
import argparse
import json
import re
import sys

SCENARIO = {"rules": [
    {"name": "title", "match_msg": "Here is the first message of the conversation", "repeat": True,
     "replies": [{"text": "Check"}]},
    {"name": "parent", "replies": [
        {"tool": "bash", "args": {"command": "cat a.txt"}},
        {"text": "The file was read. CHAT-OK"},
        {"tool": "bash", "args": {"command": "git push origin main"}},
        {"text": "PUSH-DONE"}]}]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--project", help="project to open first (the jail folder's name) when none is selected")
    ap.add_argument("--password", default="")
    ap.add_argument("--out", default="/tmp/openchamber-check")
    ap.add_argument("--browser", default="/usr/bin/google-chrome")
    ap.add_argument("--scenario", action="store_true", help="print the fake model's scenario and exit")
    a = ap.parse_args()
    if a.scenario:
        return print(json.dumps(SCENARIO))
    if not a.url:
        sys.exit("URL required")
    from playwright.sync_api import sync_playwright

    rec, errors, results = [], [], []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail and not ok else ""))

    def on_resp(r):
        if "/api/" not in r.url:
            return
        body = None
        if "event-stream" not in r.headers.get("content-type", ""):
            try:
                body = r.text()[:3000]
            except Exception:
                body = "<unreadable>"
        path = "/" + re.sub(r"(ses|msg|prt|per|que)_[A-Za-z0-9]+|[0-9a-f-]{36}", "<id>", r.url.split("://", 1)[1].split("/", 1)[1])
        rec.append({"m": r.request.method, "u": path, "s": r.status, "req": (r.request.post_data or "")[:1000], "body": body})

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=a.browser, args=["--no-sandbox"])
        pg = b.new_page(viewport={"width": 1400, "height": 900})
        pg.on("response", on_resp)
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text[:300]))
        pg.goto(a.url)
        pg.wait_for_timeout(2500)
        pw = pg.locator("input[type=password]")
        if pw.count():
            pw.first.fill(a.password)
            pw.first.press("Enter")
        pg.wait_for_timeout(7000)
        pg.screenshot(path=f"{a.out}-1-boot.png")
        check("workspace opens", pg.get_by_text("Could not initialize workspace").count() == 0
              and pg.get_by_text("is not supported").count() == 0)

        def send(text, wait):
            box = pg.locator("textarea, [contenteditable=true]").first
            box.click()
            box.type(text)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(wait)

        if a.project and pg.get_by_text("Choose project").count():  # no project selected: the session would run in
            for _ in range(5):                                           # OpenChamber's chats folder, not /workspace
                pg.get_by_text("Choose project").first.click()           # (the list can still be loading: retry until
                pg.wait_for_timeout(800)                                 # OpenChamber leaves "Choose project"). The
                proj = pg.get_by_role("menuitem", name=a.project)        # composer's picker, not the sidebar folder
                if not proj.count():                                     # (clicking that only expands it)
                    proj = pg.get_by_text(a.project, exact=True).last
                if proj.count():
                    proj.first.click()
                pg.wait_for_timeout(1500)
                if not pg.get_by_text("Choose project").count():
                    break
            else:
                print(f"note: \"Choose project\" still shown after selecting {a.project}")
        ns = pg.get_by_text("New session")
        if ns.count():
            ns.first.click()
            pg.wait_for_timeout(1500)
        send("please look at a.txt", 12000)
        pg.screenshot(path=f"{a.out}-2-chat.png")
        main_pane = pg.locator("main") if pg.locator("main").count() else pg.locator("body")
        check("user message shown", main_pane.get_by_text("please look at a.txt", exact=True).count() >= 1)
        check("tool call shown", pg.get_by_text("Bash", exact=True).count() >= 1)
        check("assistant text streamed", pg.get_by_text("CHAT-OK").count() >= 1)
        send("push it", 10000)
        pg.screenshot(path=f"{a.out}-3-ask.png")
        card = pg.get_by_text("Permission required")
        check("permission card for git push", card.count() >= 1 and pg.get_by_text("git push origin main").count() >= 1)
        allow = pg.get_by_role("button", name="Allow once")
        if allow.count():
            allow.first.click()
            pg.wait_for_timeout(6000)
        pg.screenshot(path=f"{a.out}-4-allowed.png")
        check("turn ends after Allow once", pg.get_by_text("PUSH-DONE").count() >= 1)
        replies = [r for r in rec if r["u"].split("?")[0].endswith("/reply")]
        check("permission reply accepted", any(r["s"] in (200, 204) for r in replies),
              "; ".join(f"{r['s']} {r['body']}" for r in replies))
        b.close()
    json.dump({"rec": rec, "errors": errors}, open(f"{a.out}.json", "w"), indent=1)
    print(f"{len(rec)} /api responses, {len(errors)} console errors: {a.out}.json, screenshots {a.out}-*.png")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
