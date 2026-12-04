"""
triage_action.py — GitHub Actions entrypoint for Bob IT Triage.

Reads the GitHub event payload from GITHUB_EVENT_PATH (set automatically by
the Actions runner), runs Bob CLI, and posts the response as a GitHub Issue
comment.

Intentionally self-contained: only stdlib + requests. Does NOT import
bob_wrapper.py (langchain_core) or webhook_server.py (fastapi).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
BOB_API_KEY = os.environ.get("BOB_API_KEY", "")
PROJECT_WORKSPACE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Bob runner
# ---------------------------------------------------------------------------

def run_bob_agent(prompt: str) -> str:
    """Runs IBM Bob CLI and returns the response text."""
    if not BOB_API_KEY:
        raise EnvironmentError("BOB_API_KEY environment variable is not set.")

    # BOB_EXE is injected by the workflow via $GITHUB_ENV after npm install.
    # Fall back to shutil.which for local runs.
    bob_exe = os.environ.get("BOB_EXE") or shutil.which("bob") or "bob"

    cmd = [
        bob_exe,
        "run",
        "--format", "json",
        "--mode", "it-troubleshooter",
        "--workspace", PROJECT_WORKSPACE,
        "--max-turns", "5",
        "--disable-mcp",
        "--disable-tool-groups", "read,edit,execute,mcp",
        "--trust",
        "--accept-license",
        prompt,
    ]

    process = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    if process.returncode != 0:
        return f"Bob Shell Error (exit {process.returncode}):\n{process.stderr.strip()}"

    try:
        data = json.loads(process.stdout.strip())
        return data.get("last_message") or json.dumps(data, indent=2)
    except json.JSONDecodeError:
        return process.stdout.strip()


# ---------------------------------------------------------------------------
# GitHub helpers
# ---------------------------------------------------------------------------

def extract_and_download_images(markdown_body: str, issue_number: int) -> list[str]:
    """Downloads images embedded in the issue body to /tmp."""
    image_urls = re.findall(r"!\[.*?\]\((https?://[^\s)]+)\)", markdown_body or "")
    saved_paths = []
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}"} if GITHUB_TOKEN else {}

    for idx, url in enumerate(image_urls):
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code == 200:
                img_path = f"/tmp/issue_{issue_number}_img_{idx}.png"
                with open(img_path, "wb") as f:
                    f.write(resp.content)
                saved_paths.append(img_path)
        except Exception as e:
            print(f"[triage] Failed to download screenshot {url}: {e}")

    return saved_paths


def post_github_comment(comments_url: str, body: str) -> None:
    """Posts Bob's response back onto the GitHub Issue."""
    if not GITHUB_TOKEN:
        print("[triage] GITHUB_TOKEN not set; skipping comment post.")
        return
    resp = requests.post(
        comments_url,
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
        },
        json={"body": body},
        timeout=15,
    )
    print(f"[triage] comment post status: {resp.status_code}")


def search_similar_issues(repo_full_name: str, title: str, top_n: int = 3) -> list[dict]:
    """Searches the repo for closed issues with a similar title."""
    if not GITHUB_TOKEN:
        return []
    keywords = " ".join(title.split()[:6])
    query = urllib.parse.quote(f"{keywords} repo:{repo_full_name} is:issue is:closed")
    url = f"https://api.github.com/search/issues?q={query}&sort=updated&per_page={top_n}"
    try:
        resp = requests.get(
            url,
            headers={
                "Authorization": f"Bearer {GITHUB_TOKEN}",
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        return [
            {"number": i["number"], "title": i["title"], "url": i["html_url"]}
            for i in resp.json().get("items", [])
        ]
    except Exception as e:
        print(f"[triage] similar-issues search failed: {e}")
        return []


def build_references_section(similar_issues: list[dict]) -> str:
    """Renders a markdown section listing similar resolved issues."""
    if not similar_issues:
        return ""
    lines = ["\n\n---\n## Similar Resolved Issues"]
    for issue in similar_issues:
        lines.append(f"- [#{issue['number']} — {issue['title']}]({issue['url']})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Event handlers
# ---------------------------------------------------------------------------

def handle_issue_opened(payload: dict) -> None:
    issue = payload["issue"]
    repo_full_name = payload.get("repository", {}).get("full_name", "")
    issue_number = issue["number"]
    title = issue.get("title", "")
    body = issue.get("body") or "No description provided."
    comments_url = issue["comments_url"]

    screenshot_paths = extract_and_download_images(body, issue_number)

    prompt = f"GitHub Issue #{issue_number}: {title}\n\nDescription:\n{body}\n"
    if screenshot_paths:
        prompt += f"\nAttached screenshots downloaded at: {', '.join(screenshot_paths)}\n"

    reply = run_bob_agent(prompt)
    reply += build_references_section(search_similar_issues(repo_full_name, title))

    post_github_comment(comments_url, reply)
    print(f"[triage] posted comment on issue #{issue_number}")


def handle_issue_comment(payload: dict) -> None:
    # Bot-loop guard: skip comments posted by bots (e.g. the Actions token itself)
    if payload.get("sender", {}).get("type") == "Bot":
        print("[triage] ignored: comment from bot sender")
        return

    if payload.get("action") != "created":
        print(f"[triage] ignored: comment action={payload.get('action')!r}")
        return

    issue = payload["issue"]
    comment = payload["comment"]
    repo_full_name = payload.get("repository", {}).get("full_name", "")
    issue_number = issue["number"]
    title = issue.get("title", "")
    comment_body = comment.get("body") or ""
    comments_url = issue["comments_url"]

    prompt = (
        f"GitHub Issue #{issue_number}: {title}\n\n"
        f"User follow-up comment:\n{comment_body}\n"
    )

    reply = run_bob_agent(prompt)
    reply += build_references_section(search_similar_issues(repo_full_name, title))

    post_github_comment(comments_url, reply)
    print(f"[triage] posted comment on issue #{issue_number}")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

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

    if event_name == "issues" and payload.get("action") in ("opened", "reopened"):
        handle_issue_opened(payload)

    elif event_name == "issue_comment":
        handle_issue_comment(payload)

    else:
        print(f"[triage] ignored: event={event_name!r} action={payload.get('action')!r}")


if __name__ == "__main__":
    main()
