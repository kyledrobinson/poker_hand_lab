"""Tournament variance (docs/ROI_SIM_SPEC.md): "how many entries does it take to know?", answered with arithmetic on a stated model.

The model, in one paragraph. A field of N entrants finishes in places 1..N. The chance of finishing in place i is proportional to exp(-theta * u(i)) with
u(i) = (i - 1) / (N - 1), so theta = 0 gives every place the same chance, a positive theta tilts the chances towards the top places and a negative one towards the
bottom. One number, theta, is found by bisection so that the expected return per entry equals the stated ROI. Real finishing places are not distributed like this:
it is a model, and every figure below is a figure of the model. Each figure is labelled exact (worked out in closed form, no randomness), simulated (with its run
count and seed) or approximate (a normal approximation).

Nothing here says whether to play, at what stake or with how much. The standing line (`STANDING`) says so on the page. Pure functions, standard library only;
`tracker.TrackerService` carries the routes and the one optional piece of storage (the saved assumptions, a small JSON in the account's `meta` table).
"""
import math
import random
import re
from bisect import bisect_right
from itertools import accumulate, repeat
from operator import mul

from . import tourney
from .hands import HandError

ENTRY_COUNTS = (100, 250, 500, 1000, 2500)
MAX_FIELD = 100_000
MAX_PLACES = 20_000                   # places in a payout table
MAX_CENTS = 100_000_000
MAX_ACTUAL_ENTRIES = 10_000
MIN_ENTRIES_FOR_RANGE = 30            # fewer entries than this: no range of the true ROI, only "too few to say"
ROI_LOW, ROI_HIGH = -50.0, 200.0
THETA_LIMIT = 300.0
MAX_RUNS = 20_000
MIN_RUNS = 500
WORK_BUDGET = 3_000_000               # cash events simulated in one request (measured: about 0.9 seconds of one core, see tests)
DEFAULT_SEED = 1
SEED_MAX = 2 ** 31 - 1
Z95 = 1.959964
CURRENCIES = ("CAD", "USD", "EUR", "GBP")
STANDING = "This is arithmetic on an assumed model. It is not a prediction, and it is not financial advice."
MODEL_TEXT = ("The model: a finishing place's chance is proportional to exp(-theta x (place - 1) / (field - 1)). Theta = 0 makes every place equally likely; a positive theta "
              "tilts the chances towards the top places and a negative one towards the bottom. Theta is found by bisection so that the expected return per entry equals the ROI "
              "you stated. Real finishing places are not distributed like this, so every figure below is a figure of this model and not of any player.")
LABELS = {"exact": "exact", "simulated": "simulated", "approximate": "approximate"}


class VarianceError(HandError):
    pass


# ---------- checking what the page sends ----------
def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise VarianceError(f"{name} must be a whole number from {low:,} to {high:,}")
    return value


def _cents_of(text, name, decimals=2):
    """'23', '23.5' or '$23.00' as whole cents (text) or a number of cents; None for blank."""
    t = text.strip().lstrip("$£€").strip()
    m = re.fullmatch(r"(\d{1,9})(?:\.(\d{1,%d}))?" % decimals, t)
    if not m:
        raise VarianceError(f"{name} must be an amount like 421 or 421.50")
    return m.group(1), (m.group(2) or "")


def parse_payouts(text, unit, buy_in, field):
    """A payout table from text like "1: 421, 2: 280, 3: 190" or "421, 280, 190" or "5-8: 60" (places given are checked; ranges repeat the amount), separated by commas, semicolons
    or new lines. `unit` is "amounts" (money, up to two decimals) or "multiples" (multiples of the buy-in, up to four decimals). Returns prizes in cents (floats for multiples),
    first place first. Raises VarianceError with a plain sentence."""
    if type(text) is not str:
        raise VarianceError("The payout table must be text")
    if unit not in ("amounts", "multiples"):
        raise VarianceError("The payouts are either amounts or multiples of the buy-in")
    if len(text) > 400_000:
        raise VarianceError("The payout table is too long")
    items = [p.strip() for p in re.split(r"[,;\n]+", text) if p.strip()]
    if not items:
        raise VarianceError("Write the payout table first, like 1: 421, 2: 280, 3: 190")
    if unit == "multiples" and buy_in <= 0:
        raise VarianceError("Multiples of the buy-in need a buy-in above 0")
    prizes = []
    for item in items:
        m = re.fullmatch(r"(?:(\d+)(?:\s*-\s*(\d+))?\s*[:=]\s*)?(.+)", item)
        first = last = None
        if m.group(1) is not None:
            first = int(m.group(1))
            last = int(m.group(2)) if m.group(2) else first
        want = len(prizes) + 1
        if first is not None and (first != want or last < first):
            raise VarianceError(f"Place {first}{'-' + str(last) if last != first else ''} is out of order: the next place in the table is {want}")
        whole, frac = _cents_of(m.group(3), f"The payout for place {want}", 2 if unit == "amounts" else 4)
        if unit == "amounts":
            value = int(whole) * 100 + int((frac or "0").ljust(2, "0"))
        else:
            value = buy_in * (int(whole) + int((frac or "0").ljust(4, "0")) / 10_000)
        if value <= 0:
            raise VarianceError(f"The payout for place {want} must be above 0")
        if value > MAX_CENTS * 100:
            raise VarianceError(f"The payout for place {want} is too large")
        repeat_for = (last - first + 1) if first is not None else 1
        if len(prizes) + repeat_for > MAX_PLACES:
            raise VarianceError(f"The table can have up to {MAX_PLACES:,} places")
        prizes.extend([value] * repeat_for)
    if len(prizes) > field:
        raise VarianceError(f"The table pays {len(prizes):,} places but the field is {field:,}")
    for i in range(len(prizes) - 1):
        if prizes[i] < prizes[i + 1]:
            raise VarianceError(f"The payout for place {i + 2} is larger than the one for place {i + 1}")
    return prizes


def quick_payouts(field, buy_in, top_percent=None):
    """The site's table for a field, as cents: `tourney.default_payouts` (about 15% of the field paid, share proportional to 1/(place + 1); 50/30/20 up to 10 entrants), or,
    when `top_percent` is given, the same shape with that percentage of the field paid. `buy_in` is the prize-pool part of one entry, in cents."""
    _whole(field, "field", 2, MAX_FIELD)
    if buy_in <= 0:
        raise VarianceError("The quick fill needs a buy-in above 0")
    if top_percent is None:
        bps = tourney.default_payouts(field)
    else:
        if type(top_percent) not in (int, float) or top_percent != top_percent or not 0 < top_percent <= 100:
            raise VarianceError("The percentage of the field that is paid must be above 0 and at most 100")
        paid = max(1, min(field, MAX_PLACES, int(round(top_percent / 100 * field))))
        bps = [10000] if paid == 1 else tourney.bps_of([1 / (k + 1) for k in range(1, paid + 1)])
    return sorted(tourney.prize_amounts(bps, buy_in * field), reverse=True)


def prize_text(prizes, unit="amounts", buy_in=None, limit=MAX_PLACES):
    """A payout table as the text the form takes."""
    shown = prizes[:limit]
    if unit == "amounts":
        return ", ".join(f"{i}: {int(round(p)) // 100}.{int(round(p)) % 100:02d}" for i, p in enumerate(shown, 1))
    return ", ".join(f"{i}: {p / buy_in:.4f}".rstrip("0").rstrip(".") for i, p in enumerate(shown, 1))


# ---------- the model ----------
def _weights(a, k):
    """exp(a * j) for j = 0..k-1, by repeated multiplication (it never overflows within THETA_LIMIT)."""
    return list(accumulate(repeat(math.exp(a), k - 1), mul, initial=1.0))


def _total(a, field):
    """The sum of exp(a * j) for j = 0..field-1."""
    return float(field) if a == 0 else math.expm1(a * field) / math.expm1(a)


class Model:
    """The finishing-place model for one field and one payout table, at one theta. `x` are the prizes in units of the cost of one entry (buy-in plus fee)."""

    def __init__(self, field, prizes_cents, cost, theta):
        self.field, self.cost, self.theta = field, cost, theta
        self.x = [p / cost for p in prizes_cents]
        self.k = len(self.x)
        self.a = -theta / (field - 1)
        self.w = _weights(self.a, self.k)                    # unnormalised chance of place 1..k
        self.z = _total(self.a, field)
        self.cash = sum(self.w) / self.z                       # chance of finishing in a paid place
        self.mean = sum(map(mul, self.w, self.x)) / self.z     # expected return per entry, in costs
        self.second = sum(map(mul, map(mul, self.w, self.x), self.x)) / self.z
        self.sd = math.sqrt(max(0.0, self.second - self.mean ** 2))
        self.top3 = sum(math.exp(self.a * j) for j in range(min(3, field))) / self.z       # places 1 to 3, paid or not
        self.first = self.w[0] / self.z

    @property
    def roi(self):
        return self.mean - 1.0


def _mean_return(field, x, theta):
    """The expected return per entry (in costs) at `theta`: the cheap part of Model, used by the bisection."""
    a = -theta / (field - 1)
    return sum(map(mul, _weights(a, len(x)), x)) / _total(a, field)


def fit_tilt(field, prizes_cents, cost, roi_percent):
    """Theta such that the model's expected return per entry is cost x (1 + roi). Raises VarianceError when this table cannot give that ROI at any theta in range."""
    if not ROI_LOW <= roi_percent <= ROI_HIGH:
        raise VarianceError(f"The ROI must be from {ROI_LOW:.0f} to {ROI_HIGH:+.0f} percent")
    target = 1.0 + roi_percent / 100.0
    lo, hi = -THETA_LIMIT, THETA_LIMIT
    x = [p / cost for p in prizes_cents]
    low_roi, high_roi = (_mean_return(field, x, lo) - 1) * 100, (_mean_return(field, x, hi) - 1) * 100
    if not low_roi <= roi_percent <= high_roi:
        raise VarianceError(f"With this field and payout table the model can give an ROI from {low_roi:.1f}% to {high_roi:.1f}%; {roi_percent:g}% is outside that")
    for _ in range(50):
        mid = (lo + hi) / 2
        if _mean_return(field, x, mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def longest_dry(pc, counts, quantiles=(0.5, 0.95)):
    """Exact: for each entry count n, the smallest m such that the longest run of entries without a cash within n entries is at most m with chance at least each quantile.
    Entries are independent with chance `pc` of a cash (the model's). Uses P(no run of L misses in t) = P(t-1) - pc q^L P(t-L-1), found by bisection on m."""
    nmax = max(counts)
    q = 1.0 - pc

    def none_longer(length):                                   # P(no run of `length` misses within t entries), t = 0..nmax
        arr = [1.0] * (nmax + 1)
        if length <= nmax:
            qL = q ** length
            arr[length] = 1.0 - qL
            c = pc * qL
            for t in range(length + 1, nmax + 1):
                arr[t] = arr[t - 1] - c * arr[t - length - 1]
        return arr
    out = {}
    cache = {}
    for n in counts:
        row = []
        for quant in quantiles:
            lo, hi = 0, n                                       # the longest run is at most n
            while lo < hi:
                mid = (lo + hi) // 2
                if mid + 1 not in cache:
                    cache[mid + 1] = none_longer(mid + 1)
                if cache[mid + 1][n] >= quant:
                    hi = mid
                else:
                    lo = mid + 1
            row.append(lo)
        out[n] = row
    return out


# ---------- the simulation ----------
def run_count(entries_max, pc):
    """Runs for one request: up to MAX_RUNS, fewer when the work (about entries x chance of a cash events per run) would pass WORK_BUDGET, never fewer than MIN_RUNS."""
    return int(min(MAX_RUNS, max(MIN_RUNS, WORK_BUDGET // (entries_max * pc + 25))))


def simulate(model, counts, runs, seed):
    """Seeded: `runs` runs of max(counts) entries each, read at every count. Returns {n: (profits, lows)} where profits (in costs, sorted) are the profit after n entries and
    lows (sorted) the lowest running profit seen within those n entries (at most 0). Only the cashes are drawn: the entries between two cashes come from a geometric draw and
    the paid place from the model's chances among the paid places, which is the same model as drawing every entry."""
    rng = random.Random(seed)
    rnd = rng.random
    cps = sorted(set(counts))
    ncp = len(cps)
    pc = model.cash
    lq = math.log(1.0 - pc) if pc < 1.0 else None
    k, a = model.k, model.a
    last = k - 1
    span = math.expm1(a * k) if abs(a) > 1e-9 else 0.0       # the paid place is drawn from chances proportional to exp(a j), j = 0..k-1, by inverting their cumulative sum
    log1p = math.log1p
    vals = model.x
    log = math.log
    profits = {n: [] for n in cps}
    lows = {n: [] for n in cps}
    for _ in range(runs):
        t = 0
        s = 0.0
        low = 0.0
        ci = 0
        while True:
            gap = int(log(1.0 - rnd()) / lq) if lq is not None else 0
            nxt = t + gap + 1
            while ci < ncp and cps[ci] < nxt:                   # a count inside this stretch of misses
                c = cps[ci]
                profits[c].append(s - c)
                lows[c].append(min(low, s - c))
                ci += 1
            if ci == ncp:
                break
            before = s - (nxt - 1)
            if before < low:
                low = before
            i = int(log1p(rnd() * span) / a) if span else int(rnd() * k)
            s += vals[i if i < last else last]
            t = nxt
    for n in cps:
        profits[n].sort()
        lows[n].sort()
    return {n: (profits[n], lows[n]) for n in cps}


def quantile(sorted_values, q):
    """The value at fraction q of a sorted list (nearest rank, so it is a value that was simulated)."""
    n = len(sorted_values)
    return sorted_values[min(n - 1, max(0, int(math.ceil(q * n)) - 1))]


def percentile_of(sorted_values, value):
    """Where `value` falls in a sorted list, 0 to 100 (ties count half)."""
    below = bisect_right(sorted_values, value - 1e-9)
    upto = bisect_right(sorted_values, value + 1e-9)
    return 100.0 * (below + upto) / (2 * len(sorted_values))


def entries_to_tell(sd, points):
    """Approximate (normal approximation): the entries at which the 95 percent range of the measured ROI is narrower than plus or minus `points`
    (n = (1.96 x sd / (points / 100))^2, rounded up; `sd` is the model's standard deviation of the return per entry in costs, which is also the sd of one entry's ROI)."""
    return int(math.ceil((Z95 * sd / (points / 100.0)) ** 2)) if sd > 0 else 1


# ---------- one request ----------
def clean_request(data):
    """The checked inputs of `run`. Money in whole cents."""
    if type(data) is not dict:
        raise VarianceError("A JSON object is needed")
    buy_in = _whole(data.get("buy_in"), "buy_in", 0, MAX_CENTS)
    fee = _whole(data.get("fee", 0), "fee", 0, MAX_CENTS)
    if buy_in + fee <= 0:
        raise VarianceError("The buy-in or the fee must be above 0")
    field = _whole(data.get("field"), "field", 2, MAX_FIELD)
    currency = data.get("currency", "CAD")
    if currency not in CURRENCIES:
        raise VarianceError("currency must be one of: " + ", ".join(CURRENCIES))
    roi = data.get("roi", 0)
    if type(roi) not in (int, float) or roi != roi or not ROI_LOW <= roi <= ROI_HIGH:
        raise VarianceError(f"The ROI must be a number from {ROI_LOW:.0f} to {ROI_HIGH:+.0f} percent")
    entries = data.get("entries", list(ENTRY_COUNTS))
    if type(entries) is not list or not entries or any(type(n) is not int or n not in ENTRY_COUNTS for n in entries):
        raise VarianceError("entries must be a list chosen from " + ", ".join(str(n) for n in ENTRY_COUNTS))
    entries = sorted(set(entries))
    seed = _whole(data.get("seed", DEFAULT_SEED), "seed", 0, SEED_MAX)
    runs = data.get("runs")
    if runs is not None:
        runs = _whole(runs, "runs", 100, MAX_RUNS)
    if data.get("payouts_text") not in (None, ""):
        prizes = parse_payouts(data["payouts_text"], data.get("unit", "amounts"), buy_in, field)
    else:
        if buy_in <= 0:
            raise VarianceError("Write the payout table, or give a buy-in above 0 so the site's table can be used")
        prizes = quick_payouts(field, buy_in, data.get("top_percent"))
    actual = data.get("actual")
    if actual is not None:
        if type(actual) is not dict:
            raise VarianceError("The results so far must be entries, cashes and the total returned")
        n = _whole(actual.get("entries"), "entries so far", 1, MAX_ACTUAL_ENTRIES)
        cashes = _whole(actual.get("cashes"), "cashes so far", 0, n)
        returned = _whole(actual.get("returned"), "returned so far (cents)", 0, MAX_CENTS * 100)
        paid = actual.get("paid")
        paid = n * (buy_in + fee) if paid is None else _whole(paid, "paid so far (cents)", 1, MAX_CENTS * 100)
        actual = {"entries": n, "cashes": cashes, "returned": returned, "paid": paid}
    return {"buy_in": buy_in, "fee": fee, "field": field, "currency": currency, "roi": float(roi), "entries": entries, "seed": seed, "runs": runs, "prizes": prizes, "actual": actual}


def run(data):
    """The whole answer for one request: exact figures, the simulated ranges, the entries needed, and where the results so far stand."""
    q = clean_request(data)
    cost = q["buy_in"] + q["fee"]
    field, prizes = q["field"], q["prizes"]
    theta = fit_tilt(field, prizes, cost, q["roi"])
    model = Model(field, prizes, cost, theta)
    counts = list(q["entries"])
    actual = q["actual"]
    if actual is not None and actual["entries"] not in counts:
        counts.append(actual["entries"])
    runs = run_count(max(counts), model.cash)
    if q["runs"] is not None:
        runs = min(runs, q["runs"])
    sim = simulate(model, counts, runs, q["seed"])
    dry = longest_dry(model.cash, q["entries"])
    cents = lambda units: int(round(units * cost))
    rows = []
    for n in q["entries"]:
        profits, lows = sim[n]
        bankroll = int(math.floor(-quantile(lows, 0.05))) + 1
        rows.append({"entries": n,
                     "profit": {"p2_5": cents(quantile(profits, 0.025)), "p15": cents(quantile(profits, 0.15)), "p50": cents(quantile(profits, 0.5)),
                                "p85": cents(quantile(profits, 0.85)), "p97_5": cents(quantile(profits, 0.975))},
                     "p_loss": sum(1 for v in profits if v < -1e-9) / len(profits),
                     "dry_median": dry[n][0], "dry_p95": dry[n][1],
                     "ruin_bankroll_costs": bankroll, "ruin_bankroll_amount": bankroll * cost})
    out = {
        "standing": STANDING, "model_text": MODEL_TEXT,
        "inputs": {"buy_in": q["buy_in"], "fee": q["fee"], "cost": cost, "field": field, "currency": q["currency"], "roi_percent": q["roi"], "places_paid": len(prizes),
                   "first_prize": int(round(prizes[0])), "last_prize": int(round(prizes[-1])), "prize_total": int(round(sum(prizes))), "buy_ins_total": q["buy_in"] * field,
                   "payouts_text_shown": prize_text(prizes, "amounts", limit=20)},
        "model": {"theta": theta, "fitted_roi_percent": model.roi * 100, "label": LABELS["exact"], "text": f"theta = {theta:.4f}"},
        "exact": {"label": LABELS["exact"], "expected_return": cents(model.mean), "expected_roi_percent": model.roi * 100, "sd": cents(model.sd), "sd_costs": model.sd,
                  "p_cash": model.cash, "p_top3": model.top3, "p_first": model.first},
        "sim": {"label": LABELS["simulated"], "runs": runs, "runs_ceiling": MAX_RUNS, "seed": q["seed"],
                "text": f"{runs:,} simulated runs of up to {max(q['entries']):,} entries each, seed {q['seed']}. The same inputs and seed give the same numbers."
                        + (f" The run count is below {MAX_RUNS:,} so one request stays quick." if runs < MAX_RUNS else "")},
        "dry": {"label": LABELS["exact"], "text": "Longest stretch of entries in a row without a cash, within that many entries: the median and the 95th percentile (exact for the model, entries independent)."},
        "ruin": {"label": LABELS["simulated"], "text": "Risk-of-ruin style figure from the simulation: the smallest whole number of entry costs (buy-in plus fee) such that, in fewer than 5% of "
                                                        "simulated runs, the running profit fell that far below zero at some point within those entries. A figure of the model, not advice."},
        "rows": rows,
        "tell": {"label": LABELS["approximate"], "text": "Normal approximation: the 95% range of the measured ROI after n entries is about plus or minus 196 x sd / sqrt(n) points, "
                                                           "where sd is the model's standard deviation of one entry's return as a share of its cost.",
                 "sd_costs": model.sd, "points_20": entries_to_tell(model.sd, 20), "points_10": entries_to_tell(model.sd, 10)},
        "actual": None,
    }
    if actual is not None:
        out["actual"] = actual_block(actual, cost, model, sim, runs)
    return out


def actual_block(actual, cost, model, sim, runs):
    n = actual["entries"]
    profit_costs = (actual["returned"] - actual["paid"]) / cost
    roi = actual["returned"] / actual["paid"] - 1
    where = percentile_of(sim[n][0], profit_costs)
    block = {"entries": n, "cashes": actual["cashes"], "returned": actual["returned"], "paid": actual["paid"], "net": actual["returned"] - actual["paid"], "roi_percent": roi * 100,
             "percentile": where, "percentile_label": LABELS["simulated"], "runs": runs,
             "percentile_text": f"Under the stated ROI, {where:.0f}% of {runs:,} simulated runs of {n:,} entries finished below this net result (simulated).",
             "range": None}
    if n < MIN_ENTRIES_FOR_RANGE:
        block["range_text"] = f"Too few to say: {n} entries is under {MIN_ENTRIES_FOR_RANGE}, so no range of the true ROI is shown."
    else:
        half = Z95 * model.sd / math.sqrt(n) * 100
        block["range"] = {"low": roi * 100 - half, "high": roi * 100 + half, "half_width": half, "label": LABELS["approximate"]}
        block["range_text"] = (f"Approximate (normal approximation, using the model's spread at the ROI stated): true ROIs from {roi * 100 - half:.0f}% to {roi * 100 + half:.0f}% "
                               f"are consistent with {n:,} entries returning {roi * 100:+.0f}%, at 95%.")
    return block
