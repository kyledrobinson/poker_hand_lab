"""ROI summaries of the tournament log (docs/TOURNEY_IMPORT_SPEC.md, section 2): the user's own entries grouped by buy-in band, by site, by month and by format tag.

Every figure is a sum or a count over the person's own entries (dicts as `tracker.entry_of` makes them) of ONE currency: entries, re-entries (bullets beyond the first), total cost
(bullets x (buy-in + fee)), total returned (prizes + bounties), profit, ROI, in-the-money share (entries with a cash; a bounty alone is not a cash), the average finish as a share
of the field where the place and the field are both known, and the biggest cash. Nothing is converted between currencies and nothing here says what to do.

A range of the true ROI is shown only from 30 entries (`MIN_ENTRIES`), labelled with its method:

* the model of `tvariance.py` when it applies: every entry of the row belongs to one logged event whose field size and payout table are known, costs what the event costs, and no
  bounty is in the row (the model has none). The row's measured ROI is used as the stated ROI, so the range is the model's 95 percent range around it
  (plus or minus 1.96 x sd / sqrt(bullets), the same formula as the variance page).
* otherwise a bootstrap over the person's own entries: the entries are drawn again with replacement, the ROI of each draw is worked out, and the 2.5th and 97.5th percentiles
  are the range. Seeded (a fixed seed, so the same log gives the same numbers) and labelled with its resample count.

Under 30 entries a row shows its ROI and no range.
"""
import math
import random

from . import tvariance

MIN_ENTRIES = 30
BANDS = 8                       # more distinct total buy-ins than this are grouped into bands
BOOT_SEED = 1
BOOT_MAX = 2000
BOOT_MIN = 200
BOOT_WORK = 2_000_000           # resamples x entries in one row: keeps a request quick
SEED_MAX = 2 ** 31 - 1
FORMAT_TAGS = ("bounty", "freezeout", "re-entry")
STANDING = ("The ranges are arithmetic on your own record, labelled with their method. They are not a prediction and not financial advice. "
            "Money is in the currency you typed; nothing is converted between currencies.")
TOO_FEW = "too few to say"


def _cost(r):
    return r["paid"]


def row_figures(entries):
    """The figures of one row (no range yet). `entries` is a non-empty list of entry dicts of one currency."""
    n = len(entries)
    paid = sum(r["paid"] for r in entries)
    cashed = sum(r["cashed"] for r in entries)
    bounty = sum(r["bounty"] for r in entries)
    returned = cashed + bounty
    cashes = sum(1 for r in entries if r["cashed"] > 0)
    known = [r["place"] / r["field"] for r in entries if r["place"] is not None and r["field"]]
    best = max((r["cashed"] for r in entries), default=0)
    return {"entries": n, "bullets": sum(r["bullets"] for r in entries), "reentries": sum(r["bullets"] - 1 for r in entries), "cost": paid, "returned": returned, "cashed": cashed,
            "bounty": bounty, "profit": returned - paid, "roi": (returned / paid - 1) if paid > 0 else None, "cashes": cashes, "itm": cashes / n if n else None,
            "avg_finish": (sum(known) / len(known)) if known else None, "avg_finish_n": len(known), "biggest_cash": best or None,
            "enough": n >= MIN_ENTRIES, "range": None, "note": None if n >= MIN_ENTRIES else TOO_FEW}


def _boot_runs(n):
    return max(BOOT_MIN, min(BOOT_MAX, BOOT_WORK // max(1, n)))


def bootstrap(entries, seed=BOOT_SEED):
    """(low, high, resamples) of the ROI by drawing the entries again with replacement (seeded). The ROI of a draw is its returned over its cost, less one."""
    n = len(entries)
    rng = random.Random(seed)
    pairs = [(r["paid"], r["cashed"] + r["bounty"]) for r in entries]
    runs = _boot_runs(n)
    out = []
    for _ in range(runs):
        paid = returned = 0
        for k in rng.choices(pairs, k=n):
            paid += k[0]
            returned += k[1]
        out.append(returned / paid - 1 if paid > 0 else 0.0)
    out.sort()
    return tvariance.quantile(out, 0.025), tvariance.quantile(out, 0.975), runs


def model_range(entries, events, roi):
    """The model's range when it applies, else None. `events` maps an event id to its dict (field, payouts, buy-in, fee, currency)."""
    ids = {r["event_id"] for r in entries}
    if len(ids) != 1 or None in ids:
        return None
    ev = events.get(next(iter(ids)))
    if ev is None or not ev["field"] or not ev["payouts"]:
        return None
    if any(r["bounty"] for r in entries):
        return None
    cost = ev["buy_in"] + ev["fee"]
    if cost <= 0 or any(r["buy_in"] + r["fee"] != cost or r["currency"] != ev["currency"] for r in entries):
        return None
    try:
        from . import tourney
        values = ev["payouts"]["values"]
        prizes = tourney.prize_amounts(values, ev["buy_in"] * ev["field"]) if ev["payouts"]["kind"] == "percent" else list(values)
        if len(prizes) > ev["field"]:
            return None
        theta = tvariance.fit_tilt(ev["field"], prizes, cost, roi * 100)
        model = tvariance.Model(ev["field"], prizes, cost, theta)
    except (tvariance.VarianceError, ValueError, ZeroDivisionError, OverflowError):
        return None
    bullets = sum(r["bullets"] for r in entries)
    half = tvariance.Z95 * model.sd / math.sqrt(bullets)
    return {"low": roi - half, "high": roi + half, "method": "model", "label": "model",
            "text": f"model range (the finishing-place model of the Variance section, field {ev['field']:,}, {len(prizes)} places paid, at the measured ROI): "
                    f"{(roi - half) * 100:.0f}% to {(roi + half) * 100:.0f}%, 95% (approximate)"}


def with_range(row, entries, events, seed=BOOT_SEED):
    if not row["enough"] or row["roi"] is None:
        return row
    got = model_range(entries, events, row["roi"])
    if got is None:
        low, high, runs = bootstrap(entries, seed)
        got = {"low": low, "high": high, "method": "bootstrap", "label": "bootstrap", "resamples": runs, "seed": seed,
               "text": f"bootstrap range over your own {len(entries)} entries ({runs:,} resamples, seed {seed}): {low * 100:.0f}% to {high * 100:.0f}%, 95%"}
    row["range"] = got
    return row


# ---------- the groupings ----------
def bands_of(entries):
    """[(label, low, high, [entries])]: one band per distinct total buy-in (buy-in plus fee of one bullet), or at most BANDS bands of whole buy-in values when there are more."""
    cost = lambda r: r["buy_in"] + r["fee"]
    values = sorted({cost(r) for r in entries})
    if not values:
        return []
    count = {}
    for r in entries:
        count[cost(r)] = count.get(cost(r), 0) + 1
    groups = []
    if len(values) <= BANDS:
        groups = [[v] for v in values]
    else:
        need = math.ceil(len(entries) / BANDS)
        cur, have = [], 0
        for v in values:
            cur.append(v)
            have += count[v]
            if have >= need:
                groups.append(cur)
                cur, have = [], 0
        if cur:
            groups.append(cur)
    out = []
    for g in groups:
        lo, hi = g[0], g[-1]
        out.append((lo, hi, [r for r in entries if lo <= cost(r) <= hi]))
    return out


def site_key(r):
    return (r["site"] or "").strip().lower()


def format_tags(r):
    return [t.lower() for t in r["tags"] if t.lower() in FORMAT_TAGS]


def tables(entries, events, money, seed=BOOT_SEED):
    """The summary tables for the entries of one currency (`money` writes cents as text). Each row: label, key and the figures; sections that have nothing to show are empty lists."""
    entries = sorted(entries, key=lambda r: (r["day"], r["created"], r.get("_rowid", 0)))
    out = {"all": None, "by_band": [], "by_site": [], "by_month": [], "by_format": [], "format_note": None}
    if not entries:
        return out
    make = lambda label, group, **extra: with_range({"label": label, **row_figures(group), **extra}, group, events, seed)
    out["all"] = make("All entries", entries)
    for lo, hi, group in bands_of(entries):
        label = money(lo) if lo == hi else f"{money(lo)} to {money(hi)}"
        out["by_band"].append(make(label, group, low=lo, high=hi))
    sites = {}
    for r in entries:
        sites.setdefault(site_key(r), []).append(r)
    names = {}
    for r in entries:
        names.setdefault(site_key(r), r["site"].strip())
    for key in sorted(sites, key=lambda k: (k == "", k)):
        out["by_site"].append(make(names[key] or "(no site written)", sites[key], key=key))
    months = {}
    for r in entries:
        months.setdefault(r["day"][:7], []).append(r)
    for key in sorted(months):
        out["by_month"].append(make(key, months[key], key=key))
    tagged = {t: [r for r in entries if t in format_tags(r)] for t in FORMAT_TAGS}
    if any(tagged.values()):
        for t in FORMAT_TAGS:
            if tagged[t]:
                out["by_format"].append(make(t, tagged[t], key=t))
        rest = [r for r in entries if not format_tags(r)]
        if rest:
            out["by_format"].append(make("no format tag", rest, key=""))
        out["format_note"] = "An entry with more than one format tag is counted in each of them, so these rows can add up to more than the whole."
    return out
