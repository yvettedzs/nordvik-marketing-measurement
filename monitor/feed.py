"""
Step 1: the simulated daily event feed, and the faults planted in it.

ALL DATA IS SIMULATED. Every day is built from a fixed seed plus its date, so the same date always
gives the same events and no large data files need to be stored.

Two separate outputs:
  the feed    -> the only data the checks may read
  the answers -> which faults were planted; only monitor/score.py reads them
"""
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

SEED = 42
HISTORY_DAYS = 36                 # the 7-day check looks back 35 days before the run date

# ---- volumes. Market shares, order volume, conversion and consent loss: docs/assumptions.md
ORDERS_PER_DAY = 32_000 / 365
MARKET_SHARE = {"DE": 0.40, "FR": 0.16, "NL": 0.14, "AT": 0.12, "UK": 0.10, "SE": 0.08}
UNTRACKED = {"DE": 0.30, "AT": 0.30, "FR": 0.20, "NL": 0.20, "UK": 0.15, "SE": 0.10}
# Events per purchase. Purchase (1% of sessions) and quote_request (3%) follow docs/assumptions.md;
# the other three ratios are assumptions made for this monitor.
EVENTS_PER_PURCHASE = {"view_item": 60, "add_to_cart": 5, "begin_checkout": 2, "purchase": 1, "quote_request": 3}
CONSENT_BASED = {"view_item", "add_to_cart", "begin_checkout"}   # orders and quotes are always recorded
# Average orders per month relative to the yearly average, from data/simulated_weekly_data.csv
MONTH_INDEX = [0.73, 0.87, 1.12, 1.19, 1.31, 1.30, 1.25, 1.11, 0.95, 0.81, 0.66, 0.67]
WEEKDAY_INDEX = [1.05, 1.00, 1.00, 0.98, 0.95, 0.95, 1.07]       # assumption, Monday first
DAILY_NOISE = 0.05                                               # assumption, on top of random counts

# ---- UTMs follow docs/tracking_plan.md in the nordvik-tracking-demo repo.
# channel: (share of sessions in the weekly dataset, source, medium, campaign theme)
CHANNELS = {
    "Google": (0.279, "google", "cpc", "brand_search"),
    "Meta": (0.197, "meta", "paid_social", "spring_lookalike"),
    "TikTok": (0.043, "tiktok", "paid_social", "video_test"),
    "Affiliates": (0.056, "gardenblog", "affiliate", "review"),
    "Email": (0.018, "newsletter", "email", "autumn_offer"),
    "Untagged": (0.407, None, None, None),                       # SEO and direct traffic carry no UTMs
}
PRICES = {"outdoor_furniture": (3500.0, 0.85), "summer_house": (9000.0, 0.15)}


@dataclass(frozen=True)
class Fault:
    fault_id: str
    kind: str                     # missing, drop, slow_drop, duplicate, utm
    market: str                   # a market code, or ALL
    event: str                    # an event name, or * for UTM faults
    start: date
    end: date
    severity: float               # share of events lost or duplicated
    channel: str = ""             # UTM faults only
    broken_utm: tuple = ()        # UTM faults only: (source, medium, campaign)

    def active(self, day):
        return self.start <= day <= self.end


# ---------------------------------------------------------------- clean events
def seasonality(day):
    """Monthly index, joined with straight lines between mid-months so there are no jumps."""
    x = [-15.0] + [30.4 * m + 15 for m in range(12)] + [380.0]
    y = [MONTH_INDEX[11]] + MONTH_INDEX + [MONTH_INDEX[0]]
    return float(np.interp(day.timetuple().tm_yday, x, y))


@lru_cache(maxsize=500)
def clean_day(day):
    """All events of one day, before any fault."""
    rng = np.random.default_rng([SEED, day.toordinal()])
    names, shares = list(CHANNELS), np.array([c[0] for c in CHANNELS.values()])
    parts = []
    for market, share in MARKET_SHARE.items():
        orders = ORDERS_PER_DAY * share * seasonality(day) * WEEKDAY_INDEX[day.weekday()]
        for event, ratio in EVENTS_PER_PURCHASE.items():
            tracked = 1 - UNTRACKED[market] if event in CONSENT_BASED else 1
            n = rng.poisson(orders * ratio * tracked * np.exp(rng.normal(0, DAILY_NOISE)))
            channel = rng.choice(names, n, p=shares / shares.sum())
            price = rng.choice([p for p, _ in PRICES.values()], n, p=[s for _, s in PRICES.values()])
            parts.append(pd.DataFrame({
                "event_date": day, "event_name": event, "market": market,
                "transaction_id": [f"T{day:%Y%m%d}-{market}-{i:04d}" for i in range(n)] if event == "purchase" else None,
                "value_eur": np.nan if event == "quote_request" else price,
                "utm_source": [CHANNELS[c][1] for c in channel],
                "utm_medium": [CHANNELS[c][2] for c in channel],
                "utm_campaign": [f"{CHANNELS[c][3]}_{market.lower()}" if CHANNELS[c][3] else None for c in channel],
                "data_origin": "simulated"}))
    return pd.concat(parts, ignore_index=True).astype(
        {c: "object" for c in ("transaction_id", "utm_source", "utm_medium", "utm_campaign")})


# ---------------------------------------------------------------- faults
def broken_utm(channel, market, style):
    _, source, medium, theme = CHANNELS[channel]
    campaign = f"{theme}_{market.lower()}"
    return {"capital": (source.capitalize(), medium, campaign),
            "no_medium": (source, None, campaign),
            "space": (source, medium, campaign.replace("_", " ")),
            # Hard on purpose: a misspelt campaign still follows the naming rules, so no rule can see it.
            "typo": (source, medium, campaign[0] + campaign[2:])}[style]


def scheduled_fault(day):
    """The fault that starts on this day, or None. A new one starts on about 1 day in 3."""
    rng = np.random.default_rng([SEED, 1, day.toordinal()])
    if rng.random() >= 1 / 3:
        return None
    kind = str(rng.choice(["missing", "drop", "slow_drop", "duplicate", "utm"]))
    market = str(rng.choice(list(MARKET_SHARE)))
    event = str(rng.choice(list(EVENTS_PER_PURCHASE)))
    days, severity, channel, utm = int(rng.integers(1, 4)), 1.0, "", ()
    if kind == "missing" and rng.random() < 0.25:
        market = "ALL"
    elif kind == "drop":
        severity = round(float(rng.uniform(0.3, 0.8)), 2)
    elif kind == "slow_drop":
        days, severity = 7, round(float(rng.uniform(0.3, 0.8)), 2)
    elif kind == "duplicate":
        event, days, severity = "purchase", 1, round(float(rng.uniform(0.05, 0.3)), 2)
    elif kind == "utm":
        event = "*"
        channel = str(rng.choice([c for c in CHANNELS if c != "Untagged"]))
        utm = broken_utm(channel, market, str(rng.choice(["capital", "no_medium", "space", "typo"])))
    return Fault(f"F{day:%Y%m%d}", kind, market, event, day, day + timedelta(days=days - 1), severity, channel, utm)


def overlaps_earlier(fault):
    """True if a fault from the 6 days before is still running on the same market and event."""
    earlier = [scheduled_fault(fault.start - timedelta(days=i)) for i in range(1, 7)]
    return any(e and e.end >= fault.start and e.event == fault.event
               and (e.market == fault.market or "ALL" in (e.market, fault.market)) for e in earlier)


def faults_between(first, last):
    """All faults that start in this period. Two faults never hit the same market and event at once."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return [f for f in map(scheduled_fault, days) if f and not overlaps_earlier(f)]


def demo_fault(name, run_date):
    """One large, fixed fault for a live demo, active on the run date."""
    def make(kind, market, event, days, severity, channel="", utm=()):
        return Fault(f"DEMO-{name}", kind, market, event, run_date - timedelta(days=days - 1), run_date,
                     severity, channel, utm)
    return {"missing_events": make("missing", "DE", "purchase", 1, 1.0),
            "missing_all_markets": make("missing", "ALL", "add_to_cart", 1, 1.0),
            "sudden_drop": make("drop", "DE", "add_to_cart", 1, 0.7),
            "slow_drop_small_market": make("slow_drop", "SE", "purchase", 7, 0.8),
            "duplicate_transactions": make("duplicate", "DE", "purchase", 1, 0.25),
            "broken_utm": make("utm", "DE", "*", 1, 1.0, "Meta", broken_utm("Meta", "DE", "no_medium"))}[name]


DEMO_FAULTS = ["missing_events", "missing_all_markets", "sudden_drop", "slow_drop_small_market",
               "duplicate_transactions", "broken_utm"]


def apply_fault(events, fault, day):
    """Damage one day of events. Returns a new table; the clean day is never changed."""
    rng = np.random.default_rng([SEED, 2, day.toordinal(), fault.start.toordinal()])
    in_market = (events.market == fault.market) | (fault.market == "ALL")
    hit = in_market & (events.event_name == fault.event)
    if fault.kind in ("missing", "drop", "slow_drop"):
        return events[~(hit & (rng.random(len(events)) < fault.severity))]
    if fault.kind == "duplicate":
        n = min(int(hit.sum()), max(1, round(fault.severity * hit.sum())))
        return pd.concat([events, events[hit].sample(n, random_state=int(rng.integers(1e9)))], ignore_index=True)
    source, medium, campaign = fault.broken_utm
    rows = in_market & (events.utm_source == CHANNELS[fault.channel][1])
    events = events.copy()
    events.loc[rows, "utm_source"], events.loc[rows, "utm_medium"], events.loc[rows, "utm_campaign"] = source, medium, campaign
    return events


# ---------------------------------------------------------------- the two outputs
def build_feed(run_date, faults):
    """The run date and the days before it, with the given faults applied."""
    days = []
    for back in range(HISTORY_DAYS - 1, -1, -1):
        day = run_date - timedelta(days=back)
        events = clean_day(day)
        for fault in faults:
            if fault.active(day):
                events = apply_fault(events, fault, day)
        days.append(events)
    return pd.concat(days, ignore_index=True)


def answer_table(faults):
    """The answer file: what was really planted. Never passed to the checks."""
    rows = [{**asdict(f), "broken_utm": " | ".join(str(v) for v in f.broken_utm)} for f in faults]
    return pd.DataFrame(rows, columns=list(Fault.__dataclass_fields__))
