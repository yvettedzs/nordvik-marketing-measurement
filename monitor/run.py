"""
The monitor from start to finish. Run from the repository root:

  python -m monitor.run daily --dry-run                       one day, issues printed instead of opened
  python -m monitor.run demo --fault broken_utm --dry-run     one chosen fault, for a live demo
  python -m monitor.run approve                               apply the fixes the owner has approved (GitHub only)
  python -m monitor.run backtest --days 365                   how well do the checks work over a year?

ALL DATA IS SIMULATED.
"""
import argparse
import csv
import json
import os
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from monitor import feed, score
from monitor.checks import run_checks, write_feed
from monitor.fixes import describe_fix, merge_fix, suggest_fix
from monitor.issues import APPROVED, DEMO, FIXED, LABEL, DryRun, GitHub, body_for, fingerprint_in, title_for

QUIET_DAYS = 7         # a rejected problem stays quiet this long
KEEP_DETECTIONS = 30   # days of flagged problems kept for scoring
CATCH_UP_DAYS = 7      # the most days one run checks, if earlier runs were late or skipped
LOG_COLUMNS = ["run_date", "checked_at", "trigger", "problems_flagged", "issues_opened", "faults_active", "caught", "missed", "false_alarms",
               "data_origin"]
DEMO_COLUMNS = ["run_at_utc", "fault", "caught", "false_alarms", "data_origin"]


class Store:
    """The monitor's memory between runs. In GitHub Actions this folder is the monitor-log branch."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / "state.json"
        self.state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
            "first_date": None, "records": {}, "fixes": [], "detections": []}

    def save(self):
        (self.folder / "state.json").write_text(json.dumps(self.state, indent=1, ensure_ascii=False), encoding="utf-8")

    def rows(self, name):
        path = self.folder / name
        if not path.exists():
            return []
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def write_rows(self, name, rows, columns):
        with (self.folder / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


def prepare_day(run_date, folder, demo=None):
    """Write the feed and the answer file to separate folders. Returns the feed path and the planted faults."""
    first = run_date - timedelta(days=feed.HISTORY_DAYS + 7)
    faults = [feed.demo_fault(demo, run_date)] if demo else feed.faults_between(first, run_date)
    feed_path, answers_path = Path(folder) / "feed" / "events.parquet", Path(folder) / "answers" / "faults.csv"
    feed_path.parent.mkdir(parents=True, exist_ok=True)
    answers_path.parent.mkdir(parents=True, exist_ok=True)
    write_feed(feed.build_feed(run_date, faults), feed_path)
    feed.answer_table(faults).to_csv(answers_path, index=False)
    return feed_path, faults


def report_problems(problems, github, store, demo=None):
    """Open an issue for each new problem. If one is already open, add a comment there instead."""
    existing = [(fingerprint_in(i["body"]), i) for i in github.monitor_issues()]
    records, opened = store.state["records"], []
    for p in problems:
        prefix = "demo:" if demo else ""
        key = prefix + p["fingerprint"]
        same = {key, f"{prefix}volume:{p['event']}:ALL"} if p["family"] == "volume" else {key}
        still_open = [i for fingerprint, i in existing if fingerprint in same and i["state"] == "open"]
        if still_open:
            number = str(still_open[0]["number"])
            record = records.setdefault(number, {"fingerprint": key, "status": "open", "demo": demo,
                                                 "opened_for": None, "last_seen": None, "fix": None})
            if (record["last_seen"] or "") < p["date"]:
                github.comment(int(number), f"Still seen on {p['date']}. (Simulated data.)")
            if fingerprint_in(still_open[0]["body"]) == key:
                record["fix"] = merge_fix(record["fix"], suggest_fix(p))
            record["last_seen"] = max(record["last_seen"] or "", p["date"])
            continue
        quiet_from = (datetime.now(timezone.utc) - timedelta(days=QUIET_DAYS)).isoformat()
        if not demo and any(fingerprint == key and i["state"] == "closed" and FIXED not in i["labels"]
                            and (i["closed_at"] or "") > quiet_from for fingerprint, i in existing):
            continue
        number = github.create(title_for(p), body_for(p, key), [LABEL, DEMO] if demo else [LABEL])
        records[str(number)] = {"fingerprint": key, "status": "open", "demo": demo, "opened_for": p["date"],
                                "last_seen": p["date"], "fix": suggest_fix(p)}
        opened.append(number)
    return opened


def apply_approvals(github, store, owner):
    """Apply the stored fix of every open issue that the repository owner has labelled 'approved'."""
    applied = []
    for issue in github.monitor_issues():
        if issue["state"] != "open" or APPROVED not in issue["labels"]:
            continue
        number, record = issue["number"], store.state["records"].get(str(issue["number"]))
        approver = github.approved_by(number)

        def refuse(reason):
            if record is None or record.get("refused") != reason:      # say it once, not on every run
                github.comment(number, reason)
            if record is not None:
                record["refused"] = reason

        if not approver or approver.lower() != owner.lower():
            refuse("Not applied: only the repository owner can approve a fix.")
        elif record is None:
            refuse("Not applied: the monitor has no stored fix for this issue.")
        elif record["fix"] is None:
            refuse("Not applied: this problem has no automatic fix.")
        else:
            demo, day, key = record["demo"], date.fromisoformat(record["last_seen"]), record["fingerprint"].removeprefix("demo:")
            earlier = [] if demo else store.state["fixes"]
            with tempfile.TemporaryDirectory() as folder:
                feed_path, _ = prepare_day(day, folder, demo)
                still_flagged = key in {p["fingerprint"] for p in run_checks(feed_path, day, earlier + [record["fix"]])}
            if still_flagged:
                refuse("Not applied: with this fix the check still flags the problem.")
                continue
            if not demo:
                store.state["fixes"].append(record["fix"])
            record["status"] = "fixed"
            github.comment(number, f"Approved by the owner and applied. {describe_fix(record['fix'])}\n\n"
                                   f"| Check on {day} | |\n|---|---|\n| Before the fix | flagged |\n| After the fix | not flagged |\n\n"
                                   "The raw feed is unchanged. All data is simulated.")
            github.close_fixed(number)
            applied.append(number)
    return applied


def days_to_check(store, run_date):
    """From the last day in the log up to the run date, so a late or skipped run leaves no gap.
    Days logged by the first version of the monitor (no check time) are checked again once."""
    log = store.rows("run_log.csv")
    last = max((r["run_date"] for r in log), default=run_date.isoformat())
    start = date.fromisoformat(min([last] + [r["run_date"] for r in log if not r.get("checked_at")]))
    first = max(min(start, run_date), run_date - timedelta(days=CATCH_UP_DAYS - 1))
    return [first + timedelta(days=i) for i in range((run_date - first).days + 1)]


def flagged_earlier(state, day):
    """Problems already flagged for this day. An approved fix hides a problem from a later run of the same day,
    but it was still found, so it must stay in the score."""
    found = {d["fingerprint"]: d for d in state["detections"] if d["date"] == day}
    for record in state["records"].values():
        if record["demo"] or record["last_seen"] != day or record["fingerprint"] in found:
            continue
        family, second, rest = record["fingerprint"].split(":", 2)
        found[record["fingerprint"]] = {
            "date": day, "fingerprint": record["fingerprint"], "family": family,
            "market": second if family == "utm" else rest, "event": "*" if family == "utm" else second,
            "utm": [None if v == "(empty)" else v for v in rest.split("|")] if family == "utm" else None}
    return found


def run_daily(run_date, github, store, owner):
    apply_approvals(github, store, owner)
    state, day = store.state, run_date.isoformat()
    state["first_date"] = min(state["first_date"] or day, day)
    with tempfile.TemporaryDirectory() as folder:
        feed_path, faults = prepare_day(run_date, folder)
        problems = run_checks(feed_path, run_date, state["fixes"])          # the checks never see `faults`
    found = flagged_earlier(state, day)
    opened = report_problems(problems, github, store)

    # Scoring starts here. Running the same day again can add to its result, but never take anything away.
    found |= {p["fingerprint"]: {k: p.get(k) for k in ("date", "fingerprint", "family", "market", "event", "utm")}
              for p in problems}
    keep_from = (run_date - timedelta(days=KEEP_DETECTIONS)).isoformat()
    earlier = [d for d in state["detections"] if keep_from <= d["date"] and d["date"] != day]
    state["detections"] = earlier + list(found.values())
    judged_before = [r for r in store.rows("scored_faults.csv") if r["judged_on"] != day]
    judged = score.judge_faults(faults, state["detections"], run_date, date.fromisoformat(state["first_date"]),
                                {r["fault_id"] for r in judged_before}, state["fixes"])
    alarms = score.false_alarms(list(found.values()), faults, earlier, run_date)
    results = Counter(j["result"] for j in judged)
    log = store.rows("run_log.csv")
    previous = next((r for r in log if r["run_date"] == day), None)
    if previous:                                   # keep the time and trigger of the first check of this day
        checked_at, trigger = previous.get("checked_at") or "not recorded", previous.get("trigger") or "not recorded"
    else:
        checked_at = f"{datetime.now(ZoneInfo('Europe/Budapest')):%Y-%m-%d %H:%M}"
        trigger = {"schedule": "schedule", "workflow_dispatch": "manual"}.get(os.environ.get("GITHUB_EVENT_NAME"), "local")
    row = {"run_date": day, "checked_at": checked_at, "trigger": trigger, "problems_flagged": len(found),
           "issues_opened": sum(not r["demo"] and r.get("opened_for", r["last_seen"]) == day
                                for r in state["records"].values()),
           "faults_active": sum(f.active(run_date) for f in faults), "caught": results["caught"],
           "missed": results["missed"], "false_alarms": len(alarms), "data_origin": "simulated"}
    log = sorted([r for r in log if r["run_date"] != day] + [row], key=lambda r: r["run_date"])
    store.write_rows("run_log.csv", log, LOG_COLUMNS)
    store.write_rows("scored_faults.csv", judged_before + judged,
                     ["judged_on", "fault_id", "kind", "market", "event", "start", "end", "severity", "result"])
    total = {k: sum(int(r[k]) for r in log) for k in ("caught", "missed", "false_alarms")}
    (store.folder / "README.md").write_text(
        "# Tracking monitor log\n\n> **All data is simulated.** Written by the monitor workflow on the `main` branch.\n\n"
        f"Days checked: {len(log)}. Last day: {log[-1]['run_date']}, checked at {log[-1].get('checked_at') or 'not recorded'} (Budapest time).\n\n"
        f"**Faults caught: {total['caught']}. Missed: {total['missed']}. False alarms: {total['false_alarms']}.**\n\n"
        "- `run_log.csv`: one row per day, with the time it was first checked\n- `scored_faults.csv`: every "
        "finished fault and its result\n- `demo_log.csv`: live demo runs, not part of the score\n- `state.json`: open problems "
        "and approved fixes\n", encoding="utf-8")
    store.save()
    return row, problems, opened


def run_demo(name, run_date, github, store):
    """A clean feed with one chosen fault. Kept out of the daily score."""
    with tempfile.TemporaryDirectory() as folder:
        feed_path, faults = prepare_day(run_date, folder, demo=name)
        problems = run_checks(feed_path, run_date)
    opened = report_problems(problems, github, store, demo=name)
    row = {"run_at_utc": f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M}", "fault": name,
           "caught": int(any(score.matches(p, faults[0]) for p in problems)),
           "false_alarms": len(score.false_alarms(problems, faults, [], run_date)), "data_origin": "simulated"}
    store.write_rows("demo_log.csv", store.rows("demo_log.csv") + [row], DEMO_COLUMNS)
    store.save()
    return row, problems, opened


def backtest(last_date, days):
    """Run the checks on many past days, without issues or fixes, and score them by fault type."""
    first, detections, alarms = last_date - timedelta(days=days - 1), [], 0
    faults = feed.faults_between(first - timedelta(days=feed.HISTORY_DAYS + 7), last_date)
    with tempfile.TemporaryDirectory() as folder:
        for i in range(days):
            day = first + timedelta(days=i)
            path = Path(folder) / "events.parquet"
            write_feed(feed.build_feed(day, faults), path)
            problems = run_checks(path, day)
            alarms += len(score.false_alarms(problems, faults, detections, day))
            detections += problems
    return score.judge_faults(faults, detections, last_date, first), alarms


def summary(title, row, opened):
    text = (f"## {title}\n\n**All data is simulated.**\n\n| | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in row.items())
            + f"\n\nNew issues: {', '.join(f'#{n}' for n in opened) or 'none'}\n")
    print("\n" + text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m monitor.run", description="Nordvik tracking monitor (simulated data)")
    parser.add_argument("command", choices=["daily", "demo", "approve", "backtest"])
    parser.add_argument("--fault", choices=feed.DEMO_FAULTS, default="missing_events")
    parser.add_argument("--date", type=date.fromisoformat, help="day to check, default: yesterday in Budapest")
    parser.add_argument("--days", type=int, default=365, help="backtest only")
    parser.add_argument("--state-dir", default=str(Path(tempfile.gettempdir()) / "nordvik-monitor"))
    parser.add_argument("--dry-run", action="store_true", help="print issues instead of opening them")
    args = parser.parse_args(argv)
    run_date = args.date or datetime.now(ZoneInfo("Europe/Budapest")).date() - timedelta(days=1)

    if args.command == "backtest":
        judged, alarms = backtest(run_date, args.days)
        print(f"SIMULATED DATA. {args.days} days up to {run_date}")
        for kind in ["missing", "drop", "slow_drop", "duplicate", "utm"]:
            results = [j["result"] for j in judged if j["kind"] == kind]
            print(f"  {kind:10} caught {results.count('caught'):3} of {len(results)}")
        print(f"  {'all':10} caught {sum(j['result'] == 'caught' for j in judged):3} of {len(judged)}\n  false alarms {alarms}")
        return

    if args.dry_run:
        if args.command == "approve":
            parser.error("approve needs GitHub: there are no real labels in a dry run")
        github, owner, store = DryRun(), "", Store(tempfile.mkdtemp(prefix="nordvik-monitor-"))
    else:
        repo = os.environ["GITHUB_REPOSITORY"]
        github, owner, store = GitHub(repo, os.environ["GITHUB_TOKEN"]), repo.split("/")[0], Store(args.state_dir)
        github.ensure_labels()

    try:
        if args.command == "approve":
            print("Fixes applied to issues:", apply_approvals(github, store, owner) or "none")
        elif args.command == "demo":
            row, _, opened = run_demo(args.fault, run_date, github, store)
            summary(f"Live demo: {args.fault}", row, opened)
        else:
            for day in [run_date] if args.date else days_to_check(store, run_date):
                row, _, opened = run_daily(day, github, store, owner)
                summary(f"Daily run for {day}", row, opened)
    finally:
        store.save()       # if a step fails halfway, remember the issues that were already opened


if __name__ == "__main__":
    main()
