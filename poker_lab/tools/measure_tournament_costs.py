"""Measure what one hand at one full table costs for each playable game, with the real bots and with the quick bots.

    python -m poker_lab.tools.measure_tournament_costs [--hands N] [--json] [--general]
    python -m poker_lab.tools.measure_tournament_costs --save [--short] [--out DATA_FOLDER]

The numbers go into `COSTS` in tourneyplay.py and docs/TOURNAMENT_TIMINGS.md, and set how many tables a multi-table event may have
(so that the wait between the hero's hands stays under about 1.5 seconds). Each game is dealt at its largest table (at most nine
seats), stacks 40 big blinds, mixed bot styles, fixed seeds. Single process, no multiprocessing.

`--save` runs the calibration of tourneycalib.py instead (a bounded run of about a minute, `--short` a few seconds) and stores it in the data folder
(`--out`, default `research-output`, the folder `python -m poker_lab.web` uses), where the site reads it: the field limits then come from this computer.
"""
import argparse
import json
import platform
import sys

from .. import ringplay, table_agents, tourneycalib
from ..tourneycalib import one_game
from ..variants import VARIANTS


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--hands", type=int, default=8)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--general", action="store_true", help="use the general PokerKit equity code instead of the fast one (the 'before' column)")
    parser.add_argument("--save", action="store_true", help="measure for about a minute and store the table in the data folder, where the site reads it")
    parser.add_argument("--short", action="store_true", help="with --save: a few seconds, less exact")
    parser.add_argument("--out", default="research-output", help="with --save: the data folder (the same as the site's --out)")
    args = parser.parse_args(argv)
    table_agents.FAST_SHARES = not args.general
    if args.save:
        return save_run(args)
    rows = {}
    for key, v in VARIANTS.items():
        if not ringplay.playable(v):
            continue
        hands = args.hands * 5 if v.key in ("nlhe", "lhe") else args.hands
        same = one_game(key, 40, hands)
        quick = one_game(key, 6, hands)
        rows[key] = {"name": v.name, "seats": same["seats"], "same_ms": round(same["ms"], 1), "quick_ms": round(quick["ms"], 1),
                     "actions": round(same["actions"], 1)}
        print(f"{key:8s} {same['seats']} seats  same {same['ms']:8.1f} ms  quick {quick['ms']:8.1f} ms", file=sys.stderr, flush=True)
    if args.json:
        print(json.dumps(rows, indent=1))
        return
    print(f"Measured on {platform.platform()} with Python {platform.python_version()}, {args.hands} hands per game (five times that for Hold'em).\n")
    print("| Game | Seats | Real bots, ms per hand | Quick bots, ms per hand |")
    print("| --- | --- | --- | --- |")
    for key, r in rows.items():
        print(f"| {r['name']} | {r['seats']} | {r['same_ms']:.0f} | {r['quick_ms']:.0f} |")
    print("\nCOSTS = {" + ", ".join(f'"{k}": ({r["same_ms"]}, {r["quick_ms"]})' for k, r in rows.items()) + "}")


def save_run(args):
    """The calibration, run in this process and stored in the data folder."""
    from .. import tourneyplay
    games = tourneyplay.playable_games()
    job = tourneycalib.Calibration(args.out, games, tourneyplay.measure_hands)
    job.start(short=args.short)
    shown = None
    while True:
        state = job.status()
        line = f"measuring {state['game'] or ''} ({state['percent']}%)"
        if line != shown:
            print(line, file=sys.stderr, flush=True)
            shown = line
        if not state["running"]:
            break
        import time
        time.sleep(0.5)
    if state["error"]:
        print(state["error"], file=sys.stderr)
        return 1
    costs, status = tourneycalib.load(args.out, games)
    print(status["text"])
    for key in games:
        print(f"{key:8s} real {costs[key][0]:8.1f} ms  quick {costs[key][1]:8.1f} ms  tables allowed {tourneyplay.max_tables([key], 'same', costs)}")
    return 0


if __name__ == "__main__":
    main()
