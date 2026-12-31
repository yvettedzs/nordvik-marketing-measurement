"""
Step 4: suggest a fix for each problem. Fixed rules, no AI.

A fix is only a small record. It changes nothing until the owner approves the issue; then monitor/run.py
stores it and 00_apply_fixes.sql uses it. The raw feed is never edited.
"""
MEDIUM_OF_SOURCE = {"google": "cpc", "meta": "paid_social", "tiktok": "paid_social", "newsletter": "email",
                    "gardenblog": "affiliate"}


def corrected_utm(utm, market):
    """The right UTM values under the tracking plan, or None if the rules cannot tell."""
    source, medium, campaign = [v.strip().lower().replace(" ", "_") if v else None for v in utm]
    if source not in MEDIUM_OF_SOURCE or not campaign:
        return None
    if not campaign.endswith(f"_{market.lower()}"):
        campaign += f"_{market.lower()}"
    return [source, MEDIUM_OF_SOURCE[source], campaign]


def suggest_fix(problem):
    """Return the fix record for a problem, or None when a person has to decide."""
    if problem["family"] == "duplicate":
        return {"type": "remove_duplicates", "transaction_ids": problem["transaction_ids"]}
    if problem["family"] == "volume":
        return {"type": "mark_outage", "market": problem["market"], "event": problem["event"],
                "start": problem["start"], "end": problem["date"]}
    new = corrected_utm(problem["utm"], problem["market"])
    return {"type": "map_utm", "market": problem["market"], "old": problem["utm"], "new": new} if new else None


def merge_fix(old, new):
    """The same problem was seen again: widen the stored fix to cover the new day as well."""
    if not old or not new or old["type"] != new["type"]:
        return new or old
    if new["type"] == "remove_duplicates":
        return {**new, "transaction_ids": sorted(set(old["transaction_ids"]) | set(new["transaction_ids"]))}
    if new["type"] == "mark_outage":
        return {**new, "start": min(old["start"], new["start"]), "end": max(old["end"], new["end"])}
    return new


def describe_fix(fix):
    if fix is None:
        return "No automatic fix: the rules cannot tell what the right values are. Please decide and close the issue."
    if fix["type"] == "remove_duplicates":
        return f"Keep the first row and ignore the extra copies of {len(fix['transaction_ids'])} transaction ID(s)."
    if fix["type"] == "mark_outage":
        return (f"Mark `{fix['event']}` in {fix['market']} as an outage from {fix['start']} to {fix['end']} and leave those "
                "days out of the baselines. **Lost events cannot be recovered.**")
    show = lambda utm: " / ".join(f"`{v}`" if v else "(empty)" for v in utm)
    return f"In reporting, map {show(fix['old'])} to {show(fix['new'])} for {fix['market']}."
