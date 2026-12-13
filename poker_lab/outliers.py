"""Find the outliers (docs/OUTLIERS_SPEC.md): more cuts of the Win rate figures, a guided walk through five of them, and saved views.

Every figure is a count or a sum from the stored hand records (`hand_facts`), worked out by SQL over the same filters as the rest of the page. Nothing here says how anyone should play.
"Stands out" is a stated statistical rule, not a judgement, and it compares a row only with the person's OWN other rows. The site holds no outside standard and invents none.

The rule (`compare`, `judge`; the page prints it, see RULE):
* A row is marked when its bb per 100 hands differs from the bb per 100 hands of ALL THE OTHER ROWS COMBINED (every hand of the current filters that is not in the row) by more than
  two standard errors (two-sample z from the standard deviation of one hand's result in big blinds, taken from the stored hands, for the row and for the rest; approximate), and the
  difference is at least 3 bb per 100 hands.
* The row needs at least 300 hands (a row of a frequency, such as the continuation bet: at least 100 chances and at least 30 hands taken), and the other rows combined at least 300
  hands, and the current filters at least 1,000 hands. A row that passes the two-standard-error test and the 3 bb test but not the floors says "too few hands to tell".
* About one row in twenty is marked by chance when nothing differs. The page says so.
* A frequency (VPIP, continuation bet) has no right value: the page shows the person's figure and how it runs across their own positions, nothing else.

The cuts, in the checklist's order: stack size, position, in or out of position after the flop, pre-flop action, flop action (with the turn's second barrel).
"""
import json
import math
import re
import secrets
from datetime import datetime, timezone

from . import lines as lines_module
from . import omahagroups
from . import winrate as wr

WALK_MIN = 1000                 # hands in the current filters before any row can be marked
ROW_FLOOR = 300                 # hands in a row
FREQ_CHANCES = 100              # chances of a frequency row (then at least FREQ_HANDS hands taken)
FREQ_HANDS = 30
REST_FLOOR = 300                # hands in all the other rows together
Z_LIMIT = 2.0
MIN_DIFF = 3.0                  # bb per 100 hands
SPREAD_MIN_CHANCES = 30         # a position joins the spread of a frequency with at least this many chances
SPREAD_MIN_HANDS = 100          # a row joins the spread of VPIP and PFR with at least this many hands that had a pre-flop decision
VIEW_KEY = "winrate.views"
VIEWS_MAX = 50
NAME_MAX = 60
SUMMARY_MAX = 12

STEPS = (("stack", "Stack size", "Your results by your stack at the start of the hand, in big blinds."),
         ("position", "Position", "Your results by seat at the table."),
         ("ip", "In or out of position", "Your results by whether you acted last after the flop, or never saw one."),
         ("preflop", "Pre-flop action", "What you did before the flop, and what followed."),
         ("flop", "Flop action", "What you did on the flop, and the turn bet that can follow a continuation bet."))

RULE = [
    "A row is marked \"stands out\" when its bb per 100 hands is different from the bb per 100 hands of all the other rows of the same table together (every hand in the current "
    "filters that is not in the row) by more than two standard errors, and by at least 3 bb per 100 hands.",
    "The standard error comes from how much one hand's result in big blinds varies, in the row and in the rest (a two-sample z; approximate, because poker results are not evenly "
    "spread).",
    f"A row needs at least {ROW_FLOOR} hands, a row of a frequency (such as the continuation bet) at least {FREQ_CHANCES} chances and {FREQ_HANDS} hands taken, and the other rows "
    f"together at least {REST_FLOOR} hands. The current filters need at least {WALK_MIN:,} hands before anything is marked.",
    "A row that passes the two tests but not the hand counts says \"too few hands to tell\".",
    "Rows that end the hand without a decision to compare (a fold, a walk, the big blind's free check) are shown but not marked, and in the table of position after the flop the hands that "
    "never reached a flop are not compared: in position is compared with out of position.",
    "Only your own other rows are used. No outside figure, average or standard is used or known to this page.",
    "Even when nothing differs, about one row in twenty is marked by chance, and the more rows there are the more of them are marked by chance. A mark is a place to look at hands, not a finding.",
]
NOTES = [
    "Frequencies (VPIP, PFR, how often a line is taken) have no right value: the page shows your figure and how it runs across your own positions.",
    "A hand can be in more than one row of the pre-flop and flop tables (it can be a 3-bet and a call of a 4-bet, for example). The rows of one table are not shares of one whole.",
]


# The sums the stack, position and in-or-out-of-position tables read (`wr._cell` and `_stat_cell`): the same expressions as `wr.AGG`, in the same
# order, without the ones only the summary page uses (showdown and adjusted-result splits, unit counts), so each scan does less per hand.
STEP_AGG = ("COUNT(*) AS n, COALESCE(SUM(pf_action <> 'none'), 0) AS decided, COALESCE(SUM(CASE WHEN pf_action <> 'none' THEN vpip END), 0) AS vpip, COALESCE(SUM(CASE WHEN pf_action <> 'none' THEN pfr END), 0) AS pfr, COALESCE(SUM(three_bet_chance), 0) AS tbc,"
            " COALESCE(SUM(three_bet), 0) AS tb, COALESCE(SUM(saw_flop), 0) AS saw, COALESCE(SUM(went_sd), 0) AS sd, COALESCE(SUM(won_sd), 0) AS wsd,"
            " COALESCE(SUM(result_chips), 0) AS chips, COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_bb * result_bb), 0) AS bb2,"
            " COALESCE(SUM(adj_bb), 0) AS adj_bb")


def _pct(count, total):
    return round(count * 100 / total, 1) if total else None


def _fmt(x, digits=1):
    return f"{abs(x):,.{digits}f}"


def _verb(x):
    return "won" if x >= 0 else "lost"


# ---------------------------------------------------------------- the rule
def compare(n, bb, bb2, total_n, total_bb, total_bb2):
    """The row (n hands, sum bb, sum of squares) against everything else in the filters: {z, diff100, row100, rest100, rest_n} or None when either side has under two hands or no spread."""
    rn, rbb, rbb2 = total_n - n, total_bb - bb, total_bb2 - bb2
    if n < 2 or rn < 2:
        return None
    v1 = max(0.0, (bb2 - bb * bb / n) / (n - 1))
    v2 = max(0.0, (rbb2 - rbb * rbb / rn) / (rn - 1))
    se = math.sqrt(v1 / n + v2 / rn)
    if se <= 0:
        return None
    m1, m2 = bb / n, rbb / rn
    return {"z": (m1 - m2) / se, "diff100": 100 * (m1 - m2), "row100": 100 * m1, "rest100": 100 * m2, "rest_n": rn}


def judge(cmp, n, chances, frequency, total_n):
    """'higher', 'lower', 'too_few' or None for a comparison. Nothing is marked under WALK_MIN hands in all."""
    if cmp is None or total_n < WALK_MIN or abs(cmp["z"]) <= Z_LIMIT or abs(cmp["diff100"]) < MIN_DIFF:
        return None
    floor = (chances >= FREQ_CHANCES and n >= FREQ_HANDS) if frequency else n >= ROW_FLOOR
    if not (floor and cmp["rest_n"] >= REST_FLOOR):
        return "too_few"
    return "higher" if cmp["diff100"] > 0 else "lower"


TAGS = {"higher": "stands out: higher", "lower": "stands out: lower", "too_few": "too few hands to tell"}


def mark_row(row, base, frequency, gate_n):
    """Add the mark to a row built with `raw` (n, bb, bb2): {state, tag, sentence, ...} or None. `base` is the set of hands the row is compared inside (the current filters, or for the
    position-after-the-flop table the two flop rows), `gate_n` the hands in the current filters."""
    raw = row["raw"]
    if base is None or not row.get("compare", True):
        row["mark"] = None
        return
    cmp = compare(raw["n"], raw["bb"], raw["bb2"], base["n"], base["bb"], base["bb2"])
    state = judge(cmp, raw["n"], row.get("opp", 0), frequency, gate_n)
    if state is None:
        row["mark"] = None
        return
    sentence = (f"{row['phrase']} you {_verb(cmp['row100'])} {_fmt(cmp['row100'])} bb/100 over {raw['n']:,} hands; in {row['others']} together you {_verb(cmp['rest100'])} "
                f"{_fmt(cmp['rest100'])} over {cmp['rest_n']:,} hands.")
    row["mark"] = {"state": state, "tag": TAGS[state], "sentence": sentence, "diff_bb100": round(cmp["diff100"], 1), "rest_bb100": round(cmp["rest100"], 1), "rest_hands": cmp["rest_n"],
                   "z": round(cmp["z"], 2), "contribution_bb": round(cmp["diff100"] * raw["n"] / 100, 1)}
    if state == "too_few":
        row["mark"]["sentence"] = (f"{row['phrase']} you {_verb(cmp['row100'])} {_fmt(cmp['row100'])} bb/100 over {raw['n']:,} hands, and in {row['others']} together you "
                                   f"{_verb(cmp['rest100'])} {_fmt(cmp['rest100'])}: too few hands to tell.")
        row["mark"]["contribution_bb"] = None


# ---------------------------------------------------------------- tallies
FIELDS = ("n", "bb", "bb2", "adj", "sd", "wsd", "nosd")


def tally(groups, test=None):
    out = dict.fromkeys(FIELDS, 0)
    for g in groups:
        if test is None or test(g):
            for f in FIELDS:
                out[f] += g[f]
    return out


def family_groups(conn, where, args, family):
    cols = lines_module.FAMILY_COLUMNS[family]
    dims = ["position"] + (["ip", "(fl_players > 2) AS multi"] if family == "fl" else [])
    by = list(cols) + ["position"] + (["ip", "multi"] if family == "fl" else [])
    sql = (f"SELECT {', '.join(cols)}, {', '.join(dims)}, COUNT(*) AS n, COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_bb * result_bb), 0) AS bb2, COALESCE(SUM(adj_bb), 0) AS adj,"
           f" COALESCE(SUM(went_sd), 0) AS sd, COALESCE(SUM(won_sd), 0) AS wsd, COALESCE(SUM(went_sd = 0 AND result_chips > 0), 0) AS nosd FROM hand_facts WHERE {where} GROUP BY {', '.join(by)}")
    return [dict(r) for r in conn.execute(sql, args)]


def _line_cell(opp, got):
    n = got["n"]
    return {"opp": opp["n"], "hands": n, "freq": _pct(n, opp["n"]), "won_bb": round(got["bb"], 2), "bb100": round(got["bb"] * 100 / n, 1) if n >= wr.NO_RATE_BELOW else None,
            "adj_bb100": round(got["adj"] * 100 / n, 1) if n >= wr.NO_RATE_BELOW else None, "won_nosd": _pct(got["nosd"], n), "went_sd": _pct(got["sd"], n), "won_sd": _pct(got["wsd"], got["sd"]),
            "small_sample": n < wr.THIN_CELL, "no_rate": n < wr.NO_RATE_BELOW}


SPLITS = (("all", "All hands", None), ("hu", "Heads-up to the flop", lambda g: not g["multi"]), ("multi", "Multiway to the flop", lambda g: bool(g["multi"])),
          ("ip", "In position", lambda g: g["ip"] == 1), ("oop", "Out of position", lambda g: g["ip"] == 0))


def _accumulate(into, g):
    for f in FIELDS:
        into[f] += g[f]


def line_rows(groups, family):
    """The rows of one family from its grouped counts: figures for all hands and, for the flop, the split by heads-up or multiway and by in or out of position (one pass over the groups
    per row, and only groups where the chance came up are looked at again)."""
    out = []
    keys = [k for k, _, _ in SPLITS] if family == "fl" else ["all"]
    for spec in (s for s in lines_module.ROWS if s["family"] == family):
        opp = {k: dict.fromkeys(FIELDS, 0) for k in keys}
        got = {k: dict.fromkeys(FIELDS, 0) for k in keys}
        seats = {}
        chance, taken = spec["chance"], spec["taken"]
        for g in groups:
            if not chance(g):
                continue
            hit = taken(g)
            which = ["all"]
            if family == "fl":
                which += ["multi" if g["multi"] else "hu"] + (["ip"] if g["ip"] == 1 else ["oop"] if g["ip"] == 0 else [])
            for k in which:
                _accumulate(opp[k], g)
                if hit:
                    _accumulate(got[k], g)
            if g["position"]:
                slot = seats.setdefault(g["position"], [0, 0])
                slot[0] += g["n"]
                slot[1] += g["n"] if hit else 0
        row = {"id": spec["id"], "label": spec["label"], "group": spec["group"], "family": family, "filter": {"line": spec["id"]}, "phrase": spec["phrase"], "others": spec["others"],
               "frequency": True, "compare": spec["id"] not in lines_module.NOT_COMPARED}
        row.update(_line_cell(opp["all"], got["all"]))
        row["raw"] = {"n": got["all"]["n"], "bb": got["all"]["bb"], "bb2": got["all"]["bb2"]}
        if family == "fl":
            row["splits"] = {k: {**_line_cell(opp[k], got[k]), "filter": {"line": spec["id"], **({"pot": k} if k in ("hu", "multi") else {"ip": k} if k in ("ip", "oop") else {})}} for k in keys}
        row["spread"] = _position_spread(seats)
        out.append(row)
    return out


def _position_spread(seats):
    usable = [(p, c[0], c[1]) for p, c in seats.items() if c[0] >= SPREAD_MIN_CHANCES]
    if len(usable) < 2:
        return None
    usable.sort(key=lambda t: (t[2] / t[1], t[0]))
    lo, hi = usable[0], usable[-1]
    entry = lambda t: {"position": t[0], "chances": t[1], "taken": t[2], "pct": _pct(t[2], t[1])}
    return {"low": entry(lo), "high": entry(hi), "positions": len(usable)}


def spread_sentence(row):
    s = row.get("spread")
    if not s or row["opp"] < FREQ_CHANCES:
        return None
    return (f"{row['label']}: {row['freq']:.1f}% ({row['hands']:,} of {row['opp']:,} chances). Across your own seats (those with at least {SPREAD_MIN_CHANCES} chances) it runs from "
            f"{s['low']['pct']:.1f}% ({s['low']['position']}, {s['low']['chances']:,} chances) to {s['high']['pct']:.1f}% ({s['high']['position']}, {s['high']['chances']:,} chances).")


# ---------------------------------------------------------------- the service
class Outliers:
    """The cuts (`winrate/cuts`), the walk (`winrate/walk`) and the saved views (`winrate/views`, `view-save`, `view-rename`, `view-delete`) of one account."""

    def __init__(self, service):
        self.service = service
        self.history = service.history

    def handle(self, name, data):
        if name == "cuts":
            return self.service._cached("cuts", wr.check_filters(data), self._cuts)
        if name == "walk":
            return self.service._cached("walk", wr.check_filters(data), self._walk)
        if name == "views":
            return self.views()
        if name == "view-save":
            return self.save_view(data)
        if name == "view-rename":
            return self.rename_view(data)
        return self.delete_view(data)

    # ---- the tables of the first four steps and the line tables
    def _total(self, conn, where, args):
        r = conn.execute(f"SELECT COUNT(*) AS n, COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_bb * result_bb), 0) AS bb2 FROM hand_facts WHERE {where}", args).fetchone()
        return {"n": r["n"], "bb": r["bb"], "bb2": r["bb2"]}

    @staticmethod
    def _stat_cell(label, r, extra):
        cell = wr._cell(label, r, extra)
        cell["raw"] = {"n": r["n"], "bb": r["bb"], "bb2": r["bb2"]}
        cell["saw_flop"] = _pct(r["saw"], r["n"])
        cell["won_sd"] = _pct(r["wsd"], r["sd"])
        cell["pfr_of"], cell["vpip_of"] = r["pfr"], r["vpip"]
        cell["decided"] = r["decided"]
        return cell

    @staticmethod
    def _stack_word(i):
        lo = wr.BUCKET_EDGES[i]
        return f"{lo} or more" if i == len(wr.BUCKET_EDGES) - 1 else f"{lo} to {wr.BUCKET_EDGES[i + 1]}"

    def _step_tables(self, conn, where, args, want=("stack", "position", "ip")):
        """The stack, position and in/out-of-position tables; only those named in `want` are read (the others come back as []): each is a scan of every hand in the filters."""
        rows_stack = rows_pos = rows_ip = []
        if "stack" in want:
            rows_stack = self._stack_rows(conn, where, args)
        if "position" in want:
            rows_pos = self._position_rows(conn, where, args)
        if "ip" in want:
            rows_ip = self._ip_rows(conn, where, args)
        return rows_stack, rows_pos, rows_ip

    def _stack_rows(self, conn, where, args):
        stack = {r["bucket"]: r for r in conn.execute(f"SELECT bucket, {STEP_AGG} FROM hand_facts WHERE {where} GROUP BY bucket", args)}
        rows_stack = [self._stat_cell(wr.BUCKET_LABELS[i] + " bb", stack[i], {"id": i, "filter": {"stack": i}, "phrase": f"In {self._stack_word(i)} big blinds", "others": "all other depths",
                                                                                "frequency": False}) for i in range(len(wr.BUCKET_LABELS)) if i in stack]
        return rows_stack

    def _position_rows(self, conn, where, args):
        pos = {r["position"]: r for r in conn.execute(f"SELECT position, {STEP_AGG} FROM hand_facts WHERE {where} GROUP BY position", args)}
        order = sorted(pos, key=lambda p: (wr.POSITION_ORDER.index(p) if p in wr.POSITION_ORDER else len(wr.POSITION_ORDER), p))
        rows_pos = [self._stat_cell(p or "Unknown", pos[p], {"id": p, "filter": {"position": p} if p else {}, "phrase": f"From the {p or 'unknown'} seat", "others": "all other seats",
                                                              "frequency": False}) for p in order]
        return rows_pos

    def _ip_rows(self, conn, where, args):
        ip = {r["k"]: r for r in conn.execute("SELECT CASE WHEN ip = 1 THEN 'ip' WHEN ip = 0 THEN 'oop' ELSE 'none' END AS k, " + STEP_AGG + f" FROM hand_facts WHERE {where} GROUP BY k", args)}
        names = {"ip": ("In position after the flop", {"ip": "ip"}, "In the hands where you were in position after the flop"),
                 "oop": ("Out of position after the flop", {"ip": "oop"}, "In the hands where you were out of position after the flop"),
                 "none": ("No flop", {"saw_flop": "no"}, "In the hands that never reached a flop with you in it")}
        rows_ip = [self._stat_cell(names[k][0], ip[k], {"id": k, "filter": names[k][1], "phrase": names[k][2], "others": "all your other hands", "frequency": False}) for k in ("ip", "oop", "none") if k in ip]
        return rows_ip

    def _lost(self, conn, where, args):
        names = {"preflop": "Before the flop", "flop": "On the flop", "turn": "On the turn", "river": "On the river", "": "No chips put in on purpose (a blind or ante only)"}
        got = {r["last_in"]: r for r in conn.execute(f"SELECT last_in, COUNT(*) AS n, COALESCE(SUM(result_bb), 0) AS bb FROM hand_facts WHERE {where} AND result_chips < 0 GROUP BY last_in", args)}
        total = sum(r["n"] for r in got.values())
        rows = [{"id": k or "none", "label": names[k], "hands": got[k]["n"], "pct": _pct(got[k]["n"], total), "lost_bb": round(got[k]["bb"], 2)} for k in ("preflop", "flop", "turn", "river", "") if k in got]
        text = ("No lost hands in these filters." if not total else
                f"Of the {total:,} hands you lost, the last chips you put in went in " + "; ".join(f"{r['label'].lower() if r['id'] != 'none' else 'with ' + r['label'].lower()}: {r['hands']:,} ({r['pct']:.1f}%)" for r in rows) + ".")
        return {"hands": total, "rows": rows, "text": text}

    def _omaha_group_rows(self, conn, where, args):
        """The starting-hand groups table of step 4 for Omaha, as rows that are marked by the same rule as every other row: a group against the hands in the current filters that are not in it
        (a hand can be in several groups, so the rows are not shares of one whole). [] unless every hand in the filters is an Omaha hand by the Omaha rule."""
        gsql, gargs = wr.WinrateService._game_sql("omaha")
        if conn.execute(f"SELECT 1 FROM hand_facts WHERE {where} AND NOT ({gsql}) LIMIT 1", [*args, *gargs]).fetchone():                     # one hand that is not Omaha is enough: stop there
            return []
        rows = conn.execute(f"SELECT omaha_groups, COUNT(*) AS n, COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_bb * result_bb), 0) AS bb2, COALESCE(SUM(adj_bb), 0) AS adj,"
                            f" COALESCE(SUM(went_sd), 0) AS sd, COALESCE(SUM(won_sd), 0) AS wsd, COALESCE(SUM(went_sd = 0 AND result_chips > 0), 0) AS nosd"
                            f" FROM hand_facts WHERE {where} GROUP BY omaha_groups", args).fetchall()
        groups = [(set(r["omaha_groups"].split()), {f: r[f] for f in FIELDS}) for r in rows]
        everything = sum(g["n"] for _, g in groups)
        out = []
        for token, section, label, text in omahagroups.ROWS:
            got = tally([g for have, g in groups if token in have])
            if not got["n"]:
                continue
            cell = _line_cell({"n": everything}, got)
            cell["share"] = cell.pop("freq")
            cell.pop("opp", None)
            out.append({"id": token, "label": label, "group": section, "family": "omaha", "filter": {"group": token}, "phrase": f"In the {label} hands", "others": "all your other Omaha hands",
                        "frequency": False, "compare": True, "definition": text, "raw": {"n": got["n"], "bb": got["bb"], "bb2": got["bb2"]}, **cell})
        return out

    def _build(self, conn, flt, full=True):
        """Every table the walk uses; with full=False (the cuts view) the stack and position tables and the Omaha groups, which that view does not show, are not read."""
        where, args = wr.where_of(flt)
        conn.execute("PRAGMA cache_size = -65536")                  # this connection lives for one request and scans the table once per query: 64 MB of cache keeps the pages for the next scan (measured: about 14% less time)
        total = self._total(conn, where, args)
        stack, position, ip = self._step_tables(conn, where, args, ("stack", "position", "ip") if full else ("ip",))
        pre = line_rows(family_groups(conn, where, args, "pf"), "pf")
        flop = line_rows(family_groups(conn, where, args, "fl"), "fl")
        return {"where": where, "args": args, "total": total, "stack": stack, "position": position, "ip": ip, "preflop": pre, "flop": flop, "lost": self._lost(conn, where, args),
                "omaha_groups": self._omaha_group_rows(conn, where, args) if full else []}

    DEFINITIONS = [
        ("In or out of position", "In position: after the flop you act last among the players who saw it. Out of position: someone who saw it acts after you. No flop: the hand ended before a flop with you in it."),
        ("Saw the flop, went to showdown, won at showdown", "Shares of the hands in the row. Won at showdown is the share of the showdowns you went to where you won chips."),
        ("Chances, hands taken, frequency", "Chances are the hands where that decision came up; hands taken are those where you made that choice; frequency is hands taken as a share of chances."),
        ("Won without showdown, went to showdown, won at showdown (line tables)", "Of the hands taken: the share where you won chips and your hand was not shown down, the share where it was shown down, and, of those, the share where you won chips."),
        ("bb per 100", "The sum of your results in the hands taken, in big blinds, times 100, divided by those hands. Shown from 50 hands; under 200 hands the row is marked as a small sample."),
        ("Heads-up and multiway", "Heads-up to the flop: two players saw the flop. Multiway: three or more."),
        ("Where hands were lost", "A hand is lost when your result in chips is below zero. The street is where you last put chips in on purpose (a call, a bet, a raise or an all in); a hand where you only posted blinds or antes has none."),
    ]

    def _cuts(self, conn, flt):
        out = {"title": "More cuts", "filters": flt, "empty": True, "ip": {"rows": []}, "preflop": {"rows": [], "groups": []}, "flop": {"rows": [], "groups": [], "splits": [{"id": k, "label": t} for k, t, _ in SPLITS]},
               "lost": {"hands": 0, "rows": [], "text": ""}, "notes": NOTES, "definitions": self._definitions()}
        if conn is None:
            return out
        b = self._build(conn, flt, full=False)
        out["empty"] = b["total"]["n"] == 0
        out["ip"] = {"rows": [self._public(r) for r in b["ip"]]}
        for key in ("preflop", "flop"):
            out[key]["rows"] = [self._public(r) for r in b[key]]
            out[key]["groups"] = list(dict.fromkeys(r["group"] for r in b[key]))
        out["lost"] = b["lost"]
        return out

    def _definitions(self):
        return [{"term": t, "text": x} for t, x in self.DEFINITIONS] + [{"term": s["label"] + f" ({lines_module.FAMILY_TITLE[s['family']].lower()})", "text": s["text"]} for s in lines_module.ROWS]

    @staticmethod
    def _public(row):
        return {k: v for k, v in row.items() if k not in ("raw", "phrase", "others", "mark")}

    # ---- the walk
    def _spread_lines(self, rows, noun):
        """VPIP and PFR across the rows of one table (with enough hands that had a pre-flop decision): the person's own figures only."""
        out = []
        usable = [r for r in rows if r["decided"] >= SPREAD_MIN_HANDS]
        total_decided = sum(r["decided"] for r in rows)
        if len(usable) < 2:
            return out
        for name, key, count in (("VPIP", "vpip", "vpip_of"), ("PFR", "pfr", "pfr_of")):
            done = sum(r[count] for r in rows)
            ranked = sorted(usable, key=lambda r: (r[count] / r["decided"], r["label"]))
            lo, hi = ranked[0], ranked[-1]
            out.append(f"{name}: {_pct(done, total_decided):.1f}% over all rows. Across your own {noun} (those with at least {SPREAD_MIN_HANDS} hands with a pre-flop decision) it runs from "
                       f"{_pct(lo[count], lo['decided']):.1f}% ({lo['label']}, {lo['decided']:,} hands) to {_pct(hi[count], hi['decided']):.1f}% ({hi['label']}, {hi['decided']:,} hands).")
        return out

    def _walk(self, conn, flt):
        out = {"title": "Find the outliers", "filters": flt, "hands": 0, "enough": False, "needed": WALK_MIN, "rule": RULE, "notes": NOTES, "steps": [], "summary": [],
               "min_hands": WALK_MIN, "definitions": self._definitions()}
        if conn is None:
            out["steps"] = [{"step": i + 1, "id": s[0], "title": s[1], "intro": s[2], "rows": [], "groups": [], "figures": []} for i, s in enumerate(STEPS)]
            out["status"] = self._status(0)
            return out
        b = self._build(conn, flt)
        total = b["total"]
        out["hands"] = total["n"]
        out["enough"] = total["n"] >= WALK_MIN
        out["needed"] = max(0, WALK_MIN - total["n"])
        out["status"] = self._status(total["n"])
        tables = {"stack": b["stack"], "position": b["position"], "ip": b["ip"], "preflop": b["preflop"], "flop": b["flop"]}
        nouns = {"stack": "depths", "position": "seats"}
        marked = []
        for i, (sid, title, intro) in enumerate(STEPS, 1):
            rows = tables[sid]
            base = total
            if sid == "ip":                                     # in position against out of position; the hands with no flop are not compared (they are the folds before it)
                flop_rows = [r for r in rows if r["id"] in ("ip", "oop")]
                base = {k: sum(r["raw"][k] for r in flop_rows) for k in ("n", "bb", "bb2")} if len(flop_rows) == 2 else None
                for r in rows:
                    r["compare"] = r["id"] in ("ip", "oop")
                    r["others"] = "the hands where you were out of position" if r["id"] == "ip" else "the hands where you were in position"
            for r in rows:
                mark_row(r, base, r["frequency"], total["n"])
            figures = []
            if sid in ("stack", "position"):
                figures = self._spread_lines(rows, nouns[sid])
            elif sid in ("preflop", "flop"):
                figures = [t for t in (spread_sentence(r) for r in rows) if t]
            step_rows = []
            group_rows = []
            extra = b["omaha_groups"] if sid == "preflop" else []                       # step 4 for an Omaha-only set of hands: the starting-hand groups table
            for r in extra:
                mark_row(r, total, False, total["n"])
            for r in rows + extra:
                public = self._public(r)
                public["mark"] = r["mark"]
                (group_rows if r.get("family") == "omaha" else step_rows).append(public)
                if r["mark"] and r["mark"]["state"] in ("higher", "lower"):
                    marked.append({"step": i, "step_title": title, "label": r["label"], "tag": r["mark"]["tag"], "sentence": r["mark"]["sentence"], "contribution_bb": r["mark"]["contribution_bb"],
                                   "filters": {**flt, **r["filter"]}, "row_filter": r["filter"]})
            step = {"step": i, "id": sid, "title": title, "intro": intro, "rows": step_rows, "figures": figures, "groups": list(dict.fromkeys(r.get("group", "") for r in rows if r.get("group")))}
            if sid == "preflop":
                step["group_rows"] = group_rows
                step["group_note"] = (("Omaha starting-hand groups (every hand in these filters is an Omaha hand). " + omahagroups.NOTES[0]) if group_rows else "")
            if sid == "ip":
                step["lost"] = b["lost"]
            out["steps"].append(step)
        marked.sort(key=lambda m: (-abs(m["contribution_bb"]), m["step"], m["label"]))
        out["summary"] = marked[:SUMMARY_MAX]
        out["marked_total"] = len(marked)
        return out

    @staticmethod
    def _status(n):
        if n >= WALK_MIN:
            return f"{n:,} hands in the current filters: rows can be marked."
        return f"{n:,} hands in the current filters. Rows are marked from {WALK_MIN:,} hands, so {WALK_MIN - n:,} more are needed before any row can be marked; the tables below are shown as they are."

    # ---- saved views, in the meta table of the account's played.db
    def _load(self, conn):
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (VIEW_KEY,)).fetchone()
        if row is None:
            return []
        try:
            got = json.loads(row[0])
        except ValueError:
            return []
        out = []
        for v in got if isinstance(got, list) else []:
            if isinstance(v, dict) and isinstance(v.get("id"), str) and isinstance(v.get("name"), str) and isinstance(v.get("filters"), dict):
                try:
                    out.append({"id": v["id"], "name": v["name"], "filters": wr.check_filters(v["filters"]), "created": str(v.get("created", ""))})
                except wr.WinrateError:
                    continue
        return out

    def views(self):
        conn = self.history.connect(create=False)
        if conn is None:
            return {"views": [], "max": VIEWS_MAX}
        try:
            return {"views": self._load(conn), "max": VIEWS_MAX}
        finally:
            conn.close()

    @staticmethod
    def _name(value):
        if type(value) is not str:
            raise wr.WinrateError("A name is needed")
        name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", value)).strip()
        if not name:
            raise wr.WinrateError("A name is needed")
        return name[:NAME_MAX]

    def _write(self, change):
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    views = self._load(conn)
                    result = change(views)
                    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (VIEW_KEY, json.dumps(views, sort_keys=True)))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        return result

    def save_view(self, data):
        flt = wr.check_filters(data.get("filters"))
        if not flt:
            raise wr.WinrateError("A saved view needs at least one filter")
        name = self._name(data.get("name") or "Saved view")
        stamp = self.history.clock().astimezone(timezone.utc).strftime(wr.STAMP)

        def change(views):
            same = next((v for v in views if v["filters"] == flt), None)
            if same is not None:
                return {"existing": True, "id": same["id"]}
            if len(views) >= VIEWS_MAX:
                raise wr.WinrateError(f"There are already {VIEWS_MAX} saved views: delete one first")
            view = {"id": secrets.token_hex(4), "name": name, "filters": flt, "created": stamp}
            views.append(view)
            return {"existing": False, "id": view["id"]}
        got = self._write(change)
        return {**self.views(), **got}

    def _find(self, views, vid):
        view = next((v for v in views if v["id"] == vid), None) if type(vid) is str else None
        if view is None:
            raise wr.WinrateError("That saved view is not there")
        return view

    def rename_view(self, data):
        name = self._name(data.get("name"))
        self._write(lambda views: self._find(views, data.get("id")).update(name=name))
        return self.views()

    def delete_view(self, data):
        def change(views):
            views.remove(self._find(views, data.get("id")))
        self._write(change)
        return self.views()

    def plan_views(self, limit=3):
        """The newest saved views that still hold hands, with the number of hands each holds now: [{id, name, hands, filters}] for the planner."""
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            if not wr.has_table(conn):
                return []
            out = []
            for v in reversed(self._load(conn)):
                where, args = wr.where_of(v["filters"])
                n = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where}", args).fetchone()[0]
                if n > 0:
                    out.append({"id": v["id"], "name": v["name"], "hands": n, "filters": v["filters"]})
                if len(out) >= limit:
                    break
            return out
        finally:
            conn.close()
