# study/check.py
# Checks the Google Sheet upload on this computer and says what is wrong.
#
# Tester copy (PowerShell, in the FLOW folder):
#   cd runtime\backend; ..\python\python.exe -m study.check; cd ..\..
# Dev copy:
#   cd Backend; python -m study.check
#
# It sends one test row with participant "CHECK" (delete it from the sheet after),
# then tries to send any rows still waiting in the outbox.
import json

import requests

from config import settings
from study import upload


def _mask(value: str) -> str:
    return "(empty)" if not value else value[:4] + "..." + value[-4:] if len(value) > 10 else "(set)"


def main() -> None:
    print("PARTICIPANT_CODE:", settings.participant_code or "(empty)")
    print("STUDY_URL:       ", settings.study_url or "(empty)")
    print("STUDY_TOKEN:     ", _mask(settings.study_token))
    if not upload.enabled():
        print("\nUpload is OFF: PARTICIPANT_CODE and STUDY_URL must both be set in .env here.")
        return
    if not settings.study_url.rstrip("/").endswith("/exec"):
        print("\nWARNING: STUDY_URL should be the web app URL ending in /exec (not /dev, not the sheet's URL).")
    waiting = 0
    if upload.OUTBOX.exists():
        waiting = sum(1 for line in upload.OUTBOX.read_text(encoding="utf-8").splitlines() if line.strip())
    print(f"Rows waiting in {upload.OUTBOX.name}: {waiting}")

    row = {"participant": "CHECK", "session_id": "check-" + upload.datetime.now(upload.timezone.utc).strftime("%Y%m%d%H%M%S"),
           "sent_at": upload.datetime.now(upload.timezone.utc).isoformat(timespec="seconds")}
    try:
        r = requests.post(settings.study_url, json={"token": settings.study_token, "row": row}, timeout=30)
    except requests.RequestException as e:
        print(f"\nFAILED: can't reach the sheet: {type(e).__name__}: {e}")
        print("Check the internet connection, or a college/office firewall blocking script.google.com.")
        return
    reply = r.text.strip()
    print(f"\nTest row: HTTP {r.status_code}, reply {reply[:200]!r}")
    if r.status_code == 200 and reply == "ok":
        print("OK: the sheet accepted it (look for participant CHECK on the 'sessions' tab).")
        sent = upload.flush()
        print(f"Sent {sent} waiting row(s).")
    elif reply == "denied":
        print("FAILED: STUDY_TOKEN here doesn't match TOKEN in the Apps Script.")
    elif "<html" in reply.lower():
        print("FAILED: the URL returned a web page. Use the /exec web app URL, and set the deployment to "
              "'Execute as: Me' and 'Who has access: Anyone'.")
    else:
        print("FAILED: unexpected reply. Open Apps Script > Executions to see the error.")


if __name__ == "__main__":
    main()
