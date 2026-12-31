"""
Step 5: compare what the checks flagged with what was really planted. The only file that uses the answers.

Rules
  caught       a matching problem was flagged between the fault's first and last day
  missed       the fault ended and nothing matching was flagged
  false alarm  a flagged problem with no matching fault, counted on the first day it appears
A fault is judged once, on its last day, because the 7-day check needs time.
"""
from datetime import date, timedelta

FAMILY = {"missing": "volume", "drop": "volume", "slow_drop": "volume", "duplicate": "duplicate", "utm": "utm"}
TAIL_DAYS = 6      # a finished fault stays inside the 7-day window for 6 more days


def matches(problem, fault):
    if problem["family"] != FAMILY[fault.kind]:
        return False
    if fault.kind == "utm":
        return problem["market"] == fault.market and list(problem["utm"]) == list(fault.broken_utm)
    return problem["event"] == fault.event and ("ALL" in (problem["market"], fault.market) or problem["market"] == fault.market)


def judge_faults(faults, detections, run_date, first_date, already_judged=(), fixes=()):
    """Judge every fault that has ended and was fully inside the monitored period."""
    judged = []
    for f in faults:
        if f.fault_id in already_judged or f.end > run_date or f.start < first_date:
            continue
        caught = any(matches(d, f) and f.start <= date.fromisoformat(d["date"]) <= f.end for d in detections)
        mapped = f.kind == "utm" and any(x["type"] == "map_utm" and x["market"] == f.market and
                                         list(x["old"]) == list(f.broken_utm) for x in fixes)
        result = "caught" if caught else "already fixed" if mapped else "missed"
        judged.append({"judged_on": run_date.isoformat(), "fault_id": f.fault_id, "kind": f.kind, "market": f.market,
                       "event": f.event, "start": f.start.isoformat(), "end": f.end.isoformat(),
                       "severity": f.severity, "result": result})
    return judged


def false_alarms(problems, faults, earlier_detections, run_date):
    week_ago = (run_date - timedelta(days=7)).isoformat()
    recent = {d["fingerprint"] for d in earlier_detections if week_ago <= d["date"] < run_date.isoformat()}
    return [p for p in problems if p["fingerprint"] not in recent and
            not any(matches(p, f) and f.start <= run_date <= f.end + timedelta(days=TAIL_DAYS) for f in faults)]
