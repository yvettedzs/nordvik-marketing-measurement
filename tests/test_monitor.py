"""Tests for the tracking monitor (monitor/). GitHub is replaced by an in-memory stand-in: nothing is sent anywhere."""
import urllib.error
from datetime import date, timedelta
from pathlib import Path

import pytest

from monitor import feed, run, score
from monitor.checks import run_checks, write_feed
from monitor.fixes import corrected_utm, suggest_fix
from monitor.issues import DryRun, GitHub, body_for, fingerprint_in

DAY = date(2026, 5, 13)
OWNER = "owner"
MONITOR = Path(run.__file__).parent


def check(tmp_path, faults, day=DAY, fixes=()):
    path = tmp_path / "events.parquet"
    write_feed(feed.build_feed(day, faults), path)
    return run_checks(path, day, fixes)


@pytest.fixture
def store(tmp_path):
    return run.Store(tmp_path / "state")


@pytest.fixture
def github():
    return DryRun(quiet=True)


# ---------------------------------------------------------------- feed
def test_feed_is_reproducible_and_labelled_simulated():
    feed.clean_day.cache_clear()
    first = feed.clean_day(DAY)
    feed.clean_day.cache_clear()
    assert first.equals(feed.clean_day(DAY))
    assert set(first.data_origin) == {"simulated"}
    assert set(first.event_name) == set(feed.EVENTS_PER_PURCHASE)
    assert first.transaction_id.dropna().is_unique


def test_order_volume_matches_the_assumptions():
    """About 32,000 orders a year (docs/assumptions.md)."""
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(0, 365, 5)]
    purchases = sum((feed.clean_day(d).event_name == "purchase").sum() for d in days) * 5
    assert purchases == pytest.approx(32_000, rel=0.05)


def test_two_faults_never_hit_the_same_market_and_event():
    faults = feed.faults_between(date(2026, 1, 1), date(2026, 12, 31))
    assert 80 < len(faults) < 140                                   # about 1 day in 3
    for i, a in enumerate(faults):
        for b in faults[i + 1:]:
            same = a.event == b.event and (a.market == b.market or "ALL" in (a.market, b.market))
            assert not (same and b.start <= a.end)


# ---------------------------------------------------------------- checks
def test_clean_feed_is_not_flagged(tmp_path):
    assert check(tmp_path, []) == []


@pytest.mark.parametrize("name", feed.DEMO_FAULTS)
@pytest.mark.parametrize("day", [DAY, date(2026, 8, 20), date(2026, 12, 30)])
def test_large_faults_are_caught(tmp_path, name, day):
    fault = feed.demo_fault(name, day)
    hits = [p for p in check(tmp_path, [fault], day) if score.matches(p, fault)]
    assert len(hits) == 1                                           # caught, and as one problem


def test_fault_in_all_markets_is_one_problem(tmp_path):
    problems = check(tmp_path, [feed.demo_fault("missing_all_markets", DAY)])
    assert [(p["market"], p["event"]) for p in problems] == [("ALL", "add_to_cart")]


def test_small_market_drop_needs_the_seven_day_check(tmp_path):
    day = date(2026, 12, 30)
    problems = check(tmp_path, [feed.demo_fault("slow_drop_small_market", day)], day)
    assert [p["check"] for p in problems if p["market"] == "SE"] == ["03_seven_day_drops"]


def test_daily_drop_check_keeps_the_rule_of_the_weekly_check():
    weekly = (MONITOR.parent / "sql" / "02_weekly_volume_anomalies.sql").read_text(encoding="utf-8")
    daily = (MONITOR / "sql" / "02_sudden_drops.sql").read_text(encoding="utf-8")
    assert "- 1 < -0.25" in weekly and "- 1 < -0.25" in daily
    assert "- 3 * SQRT(" in weekly and "- 3 * SQRT(" in daily


def test_misspelt_campaign_is_a_known_blind_spot(tmp_path):
    typo = feed.broken_utm("Meta", "DE", "typo")
    fault = feed.Fault("F", "utm", "DE", "*", DAY, DAY, 1.0, "Meta", typo)
    assert check(tmp_path, [fault]) == []


# ---------------------------------------------------------------- the answers stay hidden from the checks
def test_checks_cannot_see_the_answers(tmp_path):
    for path in [MONITOR / "checks.py", MONITOR / "fixes.py", MONITOR / "issues.py"]:
        code = path.read_text(encoding="utf-8")
        assert "monitor.feed" not in code and "import feed" not in code and "score" not in code.replace("daily score", "")
        assert "answers" not in code and "faults.csv" not in code
    for path in (MONITOR / "sql").glob("*.sql"):
        assert "read_csv" not in path.read_text(encoding="utf-8")
    feed_path, faults = run.prepare_day(DAY, tmp_path, demo="missing_events")
    before = run_checks(feed_path, DAY)
    answers = tmp_path / "answers" / "faults.csv"
    assert answers.exists()
    answers.unlink()                                                # same result without the answer file
    assert before and run_checks(feed_path, DAY) == before
    assert not {"fault_id", "kind", "severity"} & set(feed.build_feed(DAY, faults).columns)


# ---------------------------------------------------------------- issues
def test_issue_has_label_evidence_fix_and_fingerprint(tmp_path):
    problem = check(tmp_path, [feed.demo_fault("duplicate_transactions", DAY)])[0]
    body = body_for(problem, problem["fingerprint"])
    assert "All data is simulated" in body and "Evidence" in body and "Suggested fix" in body
    assert fingerprint_in(body) == "duplicate:purchase:DE"


def test_same_problem_opens_one_issue(github, store):
    for _ in range(3):
        run.run_demo("broken_utm", DAY, github, store)
    run.run_demo("broken_utm", DAY + timedelta(days=1), github, store)
    assert len(github.issues) == 1
    assert len(github.comments[1]) == 1                             # one comment for the new day, none for repeats


def test_rejected_problem_stays_quiet_then_returns(github, store, tmp_path):
    problems = check(tmp_path, [feed.demo_fault("sudden_drop", DAY)])
    run.report_problems(problems, github, store)
    github.issues[1].update(state="closed", closed_at=run.datetime.now(run.timezone.utc).isoformat())
    assert run.report_problems(problems, github, store) == []
    github.issues[1]["closed_at"] = "2020-01-01T00:00:00Z"
    assert run.report_problems(problems, github, store) == [2]


@pytest.mark.parametrize("errors, created_anyway, tries, outcome", [
    ([500], False, 2, "opened"),                # a short error: the second try works
    ([500], True, 1, "opened"),                 # GitHub created it despite the error: no second issue
    ([500, 502, 503], False, 3, "error"),       # GitHub is really down: stop after 3 tries
    ([403], False, 1, "error"),                 # not a server error: trying again would not help
])
def test_retry_after_a_github_error_never_duplicates(monkeypatch, errors, created_anyway, tries, outcome):
    issues, posts, errors = [], [], list(errors)

    def fake_call(self, method, path, body=None):
        if method == "GET":
            return issues
        posts.append(path)
        code = errors.pop(0) if errors else None
        if code is None or created_anyway:
            issues.append({"number": 7, "body": body["body"], "state": "open", "closed_at": None, "labels": []})
        if code:
            raise urllib.error.HTTPError(path, code, "error", None, None)
        return issues[-1]

    monkeypatch.setattr(GitHub, "_call", fake_call)
    monkeypatch.setattr("monitor.issues.time.sleep", lambda seconds: None)
    body = "<!-- monitor-fingerprint: demo:utm:DE -->"
    if outcome == "error":
        with pytest.raises(urllib.error.HTTPError):
            GitHub("owner/repo", "token").create("title", body, [])
    else:
        assert GitHub("owner/repo", "token").create("title", body, []) == 7
        assert len(issues) == 1
    assert len(posts) == tries


# ---------------------------------------------------------------- approval
@pytest.mark.parametrize("name", feed.DEMO_FAULTS)
def test_fix_is_applied_only_after_the_owner_approves(github, store, name):
    run.run_demo(name, DAY, github, store)
    assert run.apply_approvals(github, store, OWNER) == []          # no label
    github.issues[1]["labels"].append("approved")
    github.approvers[1] = "somebody-else"
    assert run.apply_approvals(github, store, OWNER) == []          # wrong person
    assert run.apply_approvals(github, store, OWNER) == []
    assert github.issues[1]["state"] == "open" and len(github.comments[1]) == 1
    github.approvers[1] = OWNER
    assert run.apply_approvals(github, store, OWNER) == [1]
    assert github.issues[1]["state"] == "closed" and "fixed" in github.issues[1]["labels"]
    assert run.apply_approvals(github, store, OWNER) == []          # not applied twice


def test_demo_fixes_do_not_touch_the_daily_data(github, store):
    run.run_demo("broken_utm", DAY, github, store)
    github.issues[1]["labels"].append("approved")
    github.approvers[1] = OWNER
    run.apply_approvals(github, store, OWNER)
    assert store.state["fixes"] == [] and store.rows("run_log.csv") == []


def test_fixes_repair_the_data(tmp_path):
    for name in ("duplicate_transactions", "broken_utm", "missing_events"):
        faults = [feed.demo_fault(name, DAY)]
        problems = check(tmp_path, faults)
        assert problems and check(tmp_path, faults, fixes=[suggest_fix(p) for p in problems]) == []


def test_utm_correction_follows_the_tracking_plan():
    assert corrected_utm(["Meta", None, "spring sale"], "DE") == ["meta", "paid_social", "spring_sale_de"]
    assert corrected_utm(["unknown", "cpc", "x_de"], "DE") is None  # a person has to decide


# ---------------------------------------------------------------- scoring and log
def test_scoring_counts_caught_missed_and_false_alarms(tmp_path):
    caught = feed.demo_fault("sudden_drop", DAY)
    missed = feed.Fault("F2", "utm", "SE", "*", DAY, DAY, 1.0, "Meta", feed.broken_utm("Meta", "SE", "typo"))
    problems = check(tmp_path, [caught, missed])
    judged = score.judge_faults([caught, missed], problems, DAY, DAY)
    assert [j["result"] for j in judged] == ["caught", "missed"]
    assert score.false_alarms(problems, [caught, missed], [], DAY) == []
    assert score.false_alarms(problems, [missed], [], DAY) == problems


def test_daily_log_has_one_row_per_day(github, store):
    first = date(2026, 6, 1)
    for i in [0, 1, 2, 3, 4, 4]:                                    # the last day runs twice
        run.run_daily(first + timedelta(days=i), github, store, OWNER)
    log = store.rows("run_log.csv")
    assert [r["run_date"] for r in log] == [str(first + timedelta(days=i)) for i in range(5)]
    assert {r["data_origin"] for r in log} == {"simulated"}
    ids = [r["fault_id"] for r in store.rows("scored_faults.csv")]
    assert len(ids) == len(set(ids)) == sum(int(r["caught"]) + int(r["missed"]) for r in log)
    fingerprints = [fingerprint_in(i["body"]) for i in github.issues.values() if i["state"] == "open"]
    assert len(fingerprints) == len(set(fingerprints))
    assert run.Store(store.folder).state == store.state             # the memory survives a restart


def duplicate_day():
    """A day in the schedule with a duplicate fault, and that fault."""
    return next(f for f in feed.faults_between(date(2026, 3, 1), date(2026, 8, 1)) if f.kind == "duplicate")


def approve_all(github):
    for number, issue in github.issues.items():
        if issue["state"] == "open":
            issue["labels"].append("approved")
            github.approvers[number] = OWNER


@pytest.mark.parametrize("forget_detections", [False, True])
def test_late_rerun_after_a_fix_keeps_the_fault_as_caught(github, store, forget_detections):
    """Happened on 1 January 2027: a run 8 hours late re-checked a day that was already fixed and logged a miss."""
    fault = duplicate_day()
    run.run_daily(fault.start, github, store, OWNER)
    before = store.rows("run_log.csv")
    assert before[0]["caught"] == "1"
    approve_all(github)
    run.apply_approvals(github, store, OWNER)
    if forget_detections:                                           # the state the old version left behind
        store.state["detections"] = []
    run.run_daily(fault.start, github, store, OWNER)
    assert store.rows("run_log.csv") == before
    assert [r["result"] for r in store.rows("scored_faults.csv") if r["fault_id"] == fault.fault_id] == ["caught"]


def test_log_written_by_the_old_version_is_corrected(github, store):
    fault = duplicate_day()
    run.run_daily(fault.start, github, store, OWNER)
    approve_all(github)
    run.apply_approvals(github, store, OWNER)
    store.state["detections"] = []
    for record in store.state["records"].values():
        del record["opened_for"]
    old_columns = [c for c in run.LOG_COLUMNS if c not in ("checked_at", "trigger")]
    row = {k: v for k, v in store.rows("run_log.csv")[0].items() if k in old_columns}
    next_day = fault.start + timedelta(days=1)                      # the old version logged one more day after the error
    store.write_rows("run_log.csv", [row | {"problems_flagged": 0, "issues_opened": 0, "caught": 0, "missed": 1},
                                     row | {"run_date": str(next_day)}], old_columns)
    assert run.days_to_check(store, next_day) == [fault.start, next_day]
    for day in run.days_to_check(store, next_day):
        run.run_daily(day, github, store, OWNER)
    first = store.rows("run_log.csv")[0]
    assert (first["caught"], first["missed"], first["checked_at"]) == ("1", "0", "not recorded")
    assert int(first["problems_flagged"]) >= 1 and int(first["issues_opened"]) >= 1
    assert run.days_to_check(store, next_day) == [next_day]         # corrected once, not on every run


def test_missed_days_are_caught_up(github, store):
    first = date(2026, 6, 1)
    assert run.days_to_check(store, first) == [first]               # nothing logged yet
    run.run_daily(first, github, store, OWNER)
    days = run.days_to_check(store, first + timedelta(days=3))
    assert days == [first + timedelta(days=i) for i in range(4)]    # starts at the last logged day
    for day in days:
        run.run_daily(day, github, store, OWNER)
    assert len(store.rows("run_log.csv")) == 4
    assert len(run.days_to_check(store, first + timedelta(days=60))) == run.CATCH_UP_DAYS


# ---------------------------------------------------------------- workflow
def test_workflow_settings():
    text = (MONITOR.parent / ".github" / "workflows" / "tracking-monitor.yml").read_text(encoding="utf-8")
    minute = text.split('cron: "')[1].split()[0]
    assert minute not in ("0", "00")
    assert "workflow_dispatch" in text and "github.repository_owner" in text
    for name in feed.DEMO_FAULTS:
        assert f"- {name}\n" in text
