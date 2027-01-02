# Tracking monitor

> **All data is simulated.** The brand is fictional, the events are generated, and the faults are planted on purpose. Nothing here comes from a real shop or a real customer.

A small automation that checks yesterday's tracking data every morning, opens a GitHub issue for each problem, and applies a fix only after a person approves it.

## How it works

| Step | What happens | File |
|---|---|---|
| 1. Feed | Builds one day of events (`view_item`, `add_to_cart`, `begin_checkout`, `purchase`, `quote_request`) for six markets, from a fixed seed and the date. A new fault starts on about 1 day in 3 | `feed.py` |
| 2. Checks | Five DuckDB SQL checks compare the day with its recent past | `checks.py`, `sql/` |
| 3. Issues | One GitHub issue per problem, with evidence and a suggested fix. If the problem already has an open issue, it adds a comment there | `issues.py` |
| 4. Approval | The repository owner adds the label `approved`. The fix is tested, applied and the issue closed | `fixes.py`, `run.py` |
| 5. Score | Compares the flags with the planted faults: caught, missed, false alarms | `score.py` |

The planted faults go to a separate answer file. The checks receive only the path of the feed, and a test confirms they give the same result when the answer file is deleted.

## The checks

| File | Flags | Rule |
|---|---|---|
| `01_missing_events.sql` | An event stopped completely | 0 events when at least 7 were expected, over 1 day (2 days for small series) |
| `02_sudden_drops.sql` | A sharp fall in one day | More than 25% **and** more than 3 standard errors below the median of the previous 28 days. Same logic as `sql/02_weekly_volume_anomalies.sql` |
| `03_seven_day_drops.sql` | A fall in a small market | The same rule on 7-day totals |
| `04_duplicate_transactions.sql` | A `transaction_id` counted twice | Seen more than once in 28 days |
| `05_broken_utms.sql` | UTMs that break the tracking plan | Missing tag, capital letter or space, wrong source/medium pair, wrong market ending |

**Why two drop checks?** Sweden has about 5 purchases a day in winter. One day is too little to separate a fault from a quiet day: with a median of 9 or less, check 02 can never flag. Seven days together give enough events, but the fault has to last most of a week.

## What a fix does

The raw feed is never edited. An approved fix is a record that `sql/00_apply_fixes.sql` uses to build corrected views.

- **Duplicates:** keep the first row for each ID.
- **Broken UTMs:** map the broken values to the right ones, for future days too.
- **Missing events and drops:** mark the days as an outage and leave them out of the baselines. **Lost events cannot be recovered.**

The suggestions come from fixed rules. No AI is used when the monitor runs. The cause still has to be corrected at the source (GTM, the shop or the ad platform).

## How well it works

Backtest on 365 simulated days (31 Dec 2025 to 30 Dec 2026), without any fixes:

| Planted fault | Caught |
|---|---|
| Missing events | 21 of 21 |
| Drop of 30-80%, 1-3 days | 10 of 18 |
| Drop of 30-80%, 7 days | 22 of 23 |
| Duplicate transactions | 24 of 24 |
| Broken UTMs | 14 of 23 |
| **All** | **91 of 109 (83%)** |

There were **24 false alarms, about one every 15 days**. 15 of them fell in October and November, when demand falls with the season and the 28-day baseline is still too high. All 9 missed UTM faults are misspelt campaign names that follow the naming rules.

These numbers show how the rules behave on this simulation. They do not predict results on real data.

## Run it

```
pip install -r monitor/requirements.txt
python -m monitor.run daily --dry-run                      # yesterday; prints issues instead of opening them
python -m monitor.run demo --fault broken_utm --dry-run    # one chosen fault
python -m monitor.run backtest --date 2026-12-30           # the table above (about 2 minutes)
python -m pytest tests/test_monitor.py
```

**On GitHub** (`.github/workflows/tracking-monitor.yml`): every day at 06:17 Budapest time, or by hand under **Actions > Tracking monitor > Run workflow**. Choose `daily`, or a fault for a live demo. Demo issues carry the label `demo` and stay out of the score.

The log is saved on the `monitor-log` branch: `run_log.csv` (one row per day, with the time it was first checked), `scored_faults.csv`, `demo_log.csv` and `state.json`.

## Limits

- Simulated data. Real traffic has bots, campaigns, holidays and late events that this feed does not have.
- The person who planted the faults also chose the checks, so the score is kinder than a real test would be.
- A flag means "look at this", not "tracking is broken". The checks cannot tell a fault from a real fall in demand.
- Small drops in small markets, and misspelt campaign names, are not caught.
- An outage found by the 7-day check is marked for the whole 7 days, which can include healthy days.
- If an old issue stays open, a new fault on the same market and event is added to it as a comment.
- The answers can be worked out from the public code. They are hidden from the checks, not from people.
- GitHub can start a scheduled run hours late, or skip it. The next run catches up on up to 7 days; longer gaps stay unchecked. In a public repository GitHub also switches schedules off after 60 days without activity.

## Credit

Built with [Claude Code](https://claude.com/claude-code), which wrote the code, tests and documentation from a brief by Yvette Dezső. She set the requirements and approved the plan before the build.
