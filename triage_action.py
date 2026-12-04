"""
triage_action.py — GitHub Actions entrypoint for Bob IT Triage.

Reads the GitHub event payload from GITHUB_EVENT_PATH (set automatically by
the Actions runner), delegates to the same helpers used by webhook_server.py,
and posts Bob's response back as a GitHub Issue comment.

No FastAPI, no uvicorn, no ngrok required.
"""

import json
import os
import sys

# webhook_server.py contains all the reusable helpers; import them directly.
from webhook_server import (
    _handle_issue_comment,
    _handle_issue_opened,
)


def main() -> None:
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")

    if not event_name:
        print("ERROR: GITHUB_EVENT_NAME is not set.", file=sys.stderr)
        sys.exit(1)

    if not event_path or not os.path.exists(event_path):
        print(f"ERROR: GITHUB_EVENT_PATH '{event_path}' not found.", file=sys.stderr)
        sys.exit(1)

    with open(event_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)

    print(f"[triage] event={event_name!r}  action={payload.get('action')!r}")

    if event_name == "issues" and payload.get("action") == "opened":
        result = _handle_issue_opened(payload)
        print(f"[triage] done: {result}")

    elif event_name == "issue_comment":
        result = _handle_issue_comment(payload)
        print(f"[triage] done: {result}")

    else:
        print(f"[triage] ignored: event={event_name!r} action={payload.get('action')!r}")


if __name__ == "__main__":
    main()
