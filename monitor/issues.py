"""
Step 3: one GitHub issue per problem, with evidence and a suggested fix, and no duplicates.

A hidden marker in the issue text holds the problem's fingerprint. Before opening an issue, the monitor looks
for an open one with the same fingerprint.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

from monitor.fixes import describe_fix, suggest_fix

LABEL, APPROVED, FIXED, DEMO = "tracking-monitor", "approved", "fixed", "demo"
TRIES = 3      # attempts to open an issue when GitHub has a server error
LABELS = {LABEL: ("1d76db", "Opened by the simulated tracking monitor"),
          APPROVED: ("0e8a16", "Owner approves the suggested fix"),
          FIXED: ("5319e7", "The approved fix was applied"),
          DEMO: ("fbca04", "Live demo, not part of the daily score")}

WHAT_TO_CHECK = {
    "01_missing_events": "Check the GTM trigger, the consent banner and any shop release on that day.",
    "02_sudden_drops": "Compare with releases, campaigns and holidays first. It may be a real drop in demand.",
    "03_seven_day_drops": "Look for a change about a week ago. It may be a real drop in demand.",
    "04_duplicate_transactions": "Check whether the purchase tag fires again when the thank-you page is reloaded.",
    "05_broken_utms": "Correct the link in the ad platform or newsletter tool, or new visits will stay broken.",
}


class GitHub:
    """The few GitHub REST calls the monitor needs."""

    def __init__(self, repo, token):
        api = os.environ.get("GITHUB_API_URL", "https://api.github.com")      # set by GitHub Actions
        self.base, self.token = f"{api}/repos/{repo}", token

    def _call(self, method, path, body=None):
        request = urllib.request.Request(self.base + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "Accept": "application/vnd.github+json",
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or "null")

    def _pages(self, path):
        page, out = 1, []
        while True:
            rows = self._call("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            out += rows
            if len(rows) < 100:
                return out
            page += 1

    def ensure_labels(self):
        for name, (color, description) in LABELS.items():
            try:
                self._call("POST", "/labels", {"name": name, "color": color, "description": description})
            except urllib.error.HTTPError as error:
                if error.code != 422:             # 422 = the label already exists
                    raise

    def monitor_issues(self):
        """All issues with the monitor's label. Only people with repo access can set labels."""
        return [{"number": i["number"], "body": i["body"] or "", "state": i["state"], "closed_at": i["closed_at"],
                 "labels": [label["name"] for label in i["labels"]]}
                for i in self._pages(f"/issues?state=all&labels={LABEL}") if "pull_request" not in i]

    def approved_by(self, number):
        """Who added the current 'approved' label, according to GitHub's own event history."""
        events = [e for e in self._pages(f"/issues/{number}/events")
                  if e["event"] == "labeled" and e["label"]["name"] == APPROVED]
        return events[-1]["actor"]["login"] if events else None

    def create(self, title, body, labels):
        """Open an issue. After a GitHub server error (5xx), wait and try again, up to 3 tries in all."""
        for attempt in range(1, TRIES + 1):
            try:
                return self._call("POST", "/issues", {"title": title, "body": body, "labels": labels})["number"]
            except urllib.error.HTTPError as error:
                if error.code < 500 or attempt == TRIES:      # our mistake, or GitHub is really down: stop
                    raise
            time.sleep(5 * attempt)
            # GitHub may have created the issue before it failed. Look first, so a retry cannot duplicate it.
            for issue in self.monitor_issues():
                if issue["state"] == "open" and fingerprint_in(issue["body"]) == fingerprint_in(body):
                    return issue["number"]

    def comment(self, number, text):
        self._call("POST", f"/issues/{number}/comments", {"body": text})

    def close_fixed(self, number):
        self._call("POST", f"/issues/{number}/labels", {"labels": [FIXED]})
        self._call("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})


class DryRun:
    """Stands in for GitHub: keeps issues in memory and prints them. Used by --dry-run and the tests."""

    def __init__(self, quiet=False):
        self.issues, self.comments, self.approvers, self.quiet = {}, {}, {}, quiet

    def ensure_labels(self):
        pass

    def monitor_issues(self):
        return list(self.issues.values())

    def approved_by(self, number):
        return self.approvers.get(number)

    def create(self, title, body, labels):
        number = len(self.issues) + 1
        self.issues[number] = {"number": number, "title": title, "body": body, "state": "open", "closed_at": None,
                               "labels": list(labels)}
        if not self.quiet:
            print(f"\n--- would open issue: {title}\n{body}")
        return number

    def comment(self, number, text):
        self.comments.setdefault(number, []).append(text)
        if not self.quiet:
            print(f"\n--- would comment on issue {number}: {text}")

    def close_fixed(self, number):
        self.issues[number]["state"] = "closed"
        self.issues[number]["labels"].append(FIXED)


# ---------------------------------------------------------------- the issue text
def fingerprint_in(body):
    found = re.search(r"<!-- monitor-fingerprint: (.+?) -->", body)
    return found.group(1) if found else None


def title_for(problem):
    market = "all markets" if problem["market"] == "ALL" else problem["market"]
    if problem["family"] == "duplicate":
        what = f"{problem['extra_rows']} duplicate purchase(s) in {market}"
    elif problem["family"] == "utm":
        what = f"Broken UTM in {market}: {problem['problem']}"
    elif problem["check"] == "01_missing_events":
        what = f"No {problem['event']} events in {market}"
    else:
        period = "over 7 days" if problem["check"] == "03_seven_day_drops" else "in one day"
        what = f"{problem['event']} down {1 - problem['actual'] / problem['expected']:.0%} {period} in {market}"
    return f"[Simulated] {what} ({problem['date']})"


def evidence_for(problem):
    if problem["family"] == "duplicate":
        ids = problem["transaction_ids"]
        rows = [("Extra purchase rows", problem["extra_rows"]),
                ("Order value counted twice (gross, incl. VAT)", f"EUR {problem['extra_value_eur']:,.0f}"),
                ("Transaction IDs", ", ".join(f"`{i}`" for i in ids[:10]) + (f" and {len(ids) - 10} more" if len(ids) > 10 else ""))]
    elif problem["family"] == "utm":
        rows = [("Rule broken", problem["problem"]), ("Events affected", problem["rows_affected"])]
        rows += [(f"`utm_{k}`", f"`{v}`" if v else "(empty)") for k, v in zip(("source", "medium", "campaign"), problem["utm"])]
    else:
        rows = [("Event", f"`{problem['event']}`"), ("Days compared", problem["days"]),
                ("Events received", f"{problem['actual']:,}"), ("Events expected (median)", f"{problem['expected']:,.0f}"),
                ("Change", f"{problem['actual'] / problem['expected'] - 1:.0%}")]
    rows = [("Date", problem["date"]), ("Market", problem["market"])] + rows
    return "| Evidence | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows)


def body_for(problem, key):
    fix = suggest_fix(problem)
    approve = ("\n\nTo approve, the repository owner adds the label `approved`. Nothing changes before that. "
               "To reject, close the issue: the same problem then stays quiet for 7 days." if fix else "")
    return (f"> **All data is simulated.** Fictional brand, planted faults, no real customers.\n\n{evidence_for(problem)}\n\n"
            f"**Found by:** `monitor/sql/{problem['check']}.sql`\n\n"
            f"**Check at the source:** {WHAT_TO_CHECK[problem['check']]}\n\n"
            f"**Suggested fix in the data:** {describe_fix(fix)}{approve}\n\n"
            f"<!-- monitor-fingerprint: {key} -->")
