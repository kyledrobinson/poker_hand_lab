"""Command line for the offline research lab: python -m poker_lab <command>."""
import argparse
import json
import sys
from random import Random
from .agents import HumanAgent, KuhnRuleAgent, RandomAgent, TabularPolicyAgent
from .cfr import CFRTrainer, VARIANTS, exploitability, policy_value
from .events import log_digest, replay_log
from .kuhn import KuhnGame
from .rulesets import KUHN
from .simulation import MatchConfig, derive_seed, play_hand, run_match, run_tournament
from .store import ExperimentStore, read_events


def make_agent(spec: str):
    if spec == "random":
        return RandomAgent()
    if spec == "rule":
        return KuhnRuleAgent()
    if spec.startswith("policy:"):
        with open(spec[7:], encoding="utf-8") as handle:
            return TabularPolicyAgent(json.load(handle), name=spec)
    raise SystemExit(f"Unknown agent {spec!r}; use random, rule, or policy:<path to policy.json>")


def show(data) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_train(args):
    if args.iterations < 1 or args.checkpoint_every < 1:
        raise ValueError("iterations and checkpoint-every must be positive")
    KUHN.require_executable()
    game, store = KuhnGame(), ExperimentStore(args.out)
    config = {"kind": "cfr-training", "game": game.name, "ruleset_digest": KUHN.digest,
              "variant": args.algo, "iterations": args.iterations,
              "checkpoint_every": args.checkpoint_every,
              "seed": None, "seed_note": "full-tree CFR is deterministic; no sampling"}
    experiment = store.create(f"kuhn-{args.algo.replace('+', 'plus')}", config)
    saved = store.latest_checkpoint(experiment)
    trainer = CFRTrainer.from_dict(game, saved) if saved else CFRTrainer(game, args.algo)
    curve = []
    while trainer.iteration < args.iterations:
        step = min(args.checkpoint_every, args.iterations - trainer.iteration)
        trainer.train(step)
        store.save_checkpoint(experiment, trainer.iteration, trainer.to_dict())
        curve.append({"iteration": trainer.iteration,
                      "exploitability": exploitability(game, trainer.average_policy())})
    policy = trainer.average_policy()
    results = {"iterations": trainer.iteration,
               "exploitability_chips_per_hand": exploitability(game, policy),
               "self_play_value_player0": policy_value(game, policy),
               "known_equilibrium_value_player0": -1 / 18,
               "curve_this_run": curve}
    store.save_json(experiment, "policy", policy)
    store.save_json(experiment, "results", results)
    show({"experiment": experiment, "directory": str(store.root / experiment), **results})


def cmd_match(args):
    KUHN.require_executable()
    game, store = KuhnGame(), ExperimentStore(args.out)
    config = MatchConfig(game.name, args.hands, args.seed, not args.no_duplicate)
    outcome = run_match(game, make_agent(args.a), make_agent(args.b), config)
    full_config = {"kind": "match", "ruleset_digest": KUHN.digest, "agents": [args.a, args.b],
                   **config.to_dict()}
    experiment = store.create("kuhn-match", full_config)
    store.save_events(experiment, outcome["events"])
    results = {**outcome["result"], "event_log_sha256": log_digest(outcome["events"])}
    store.save_json(experiment, "results", results)
    show({"experiment": experiment, "directory": str(store.root / experiment), **results})


def cmd_tournament(args):
    KUHN.require_executable()
    game, store = KuhnGame(), ExperimentStore(args.out)
    config = MatchConfig(game.name, args.hands, args.seed, True)
    outcome = run_tournament(game, [make_agent(s) for s in args.agents], config)
    experiment = store.create("kuhn-tournament", {"kind": "tournament", "agents": args.agents,
                                                  "ruleset_digest": KUHN.digest, **config.to_dict()})
    store.save_json(experiment, "results", outcome)
    show({"experiment": experiment, "standings": outcome["standings"]})


def cmd_replay(args):
    events = read_events(args.events)
    hands = replay_log(KuhnGame(), events)
    show({"hands_replayed": hands, "event_log_sha256": log_digest(events), "status": "verified"})


def cmd_play(args):
    game, opponent, human, total = KuhnGame(), make_agent(args.opponent), HumanAgent(), 0
    print("Kuhn poker: ante 1, one bet of 1. Cards J < Q < K.")
    for hand in range(args.hands):
        seat = hand % 2
        seats = (human, opponent) if seat == 0 else (opponent, human)
        print(f"\nHand {hand + 1}: you act {'first' if seat == 0 else 'second'}.")
        events = play_hand(game, seats, hand, derive_seed(args.seed, "deal", hand),
                           (derive_seed(args.seed, "agent", 0, hand),
                            derive_seed(args.seed, "agent", 1, hand)))
        for event in events:
            if event["type"] == "action" and event["player"] != seat:
                print(f"Opponent: {event['action']}")
        result = events[-1]["payoffs"][seat]
        total += result
        print(f"Cards were {events[1]['cards']}. You {'win' if result > 0 else 'lose'} "
              f"{abs(result)}. Running total: {total:+d}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="poker_lab", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    out = {"default": "research-output", "help": "experiment store directory"}

    p = sub.add_parser("train-kuhn", help="run CFR or CFR+ on Kuhn poker (resumes from checkpoints)")
    p.add_argument("--algo", choices=VARIANTS, default="cfr+")
    p.add_argument("--iterations", type=int, default=2000)
    p.add_argument("--checkpoint-every", type=int, default=500)
    p.add_argument("--out", **out)
    p.set_defaults(run=cmd_train)

    p = sub.add_parser("match", help="agent-versus-agent Kuhn match")
    p.add_argument("--a", required=True)
    p.add_argument("--b", required=True)
    p.add_argument("--hands", type=int, default=10000)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--no-duplicate", action="store_true", help="independent deals instead of seat-swapped pairs")
    p.add_argument("--out", **out)
    p.set_defaults(run=cmd_match)

    p = sub.add_parser("tournament", help="round robin between agents")
    p.add_argument("agents", nargs="+")
    p.add_argument("--hands", type=int, default=10000)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--out", **out)
    p.set_defaults(run=cmd_tournament)

    p = sub.add_parser("replay", help="re-run an events.jsonl log through the engine and verify it")
    p.add_argument("events")
    p.set_defaults(run=cmd_replay)

    p = sub.add_parser("play", help="human-versus-agent Kuhn in the terminal")
    p.add_argument("--opponent", default="rule")
    p.add_argument("--hands", type=int, default=10)
    p.add_argument("--seed", type=int, default=Random().randrange(2 ** 32))
    p.set_defaults(run=cmd_play)

    args = parser.parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    sys.exit(main())
