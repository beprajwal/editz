"""The spec's agent evals, on demand (they spend real money): Scout and Director on a project whose analysis
is done (candidates + keyframes), repeated `runs` times. Nothing in the project is overwritten: Scout's file
and every plan go to runs/<ts>/eval/.

Checks per Director plan (spec "Agent evals"): schema valid, length within target ± [agents]
length_tolerance_s (25-35 s for 30 s), every cut within ±1 frame of a beat, hook over by 2.5 s. Each call's
first-session acceptance is reported too: the Director's own checks enforce the same bar, so "accepted on
the first try" is the honest quality number."""
from dataclasses import asdict

from editz.agents.context import RunContext
from editz.agents.cuts import check_reel
from editz.agents.director import PlanChecker, allowed_tracks, run_director
from editz.agents.runner import AgentFailed
from editz.agents.scout import run_scout
from editz.edit import save_model
from editz.fsutil import write_json


def run_evals(ctx: RunContext, runs: int = 1, reels: int = 1, roles: bool = False) -> dict:
    out_dir = ctx.run_dir / "eval"
    scout = run_scout(ctx, out_dir / "scout.json")
    report = {"scout": {"candidates": len(scout.items), "schema_ok": True}, "director": []}
    tracks = allowed_tracks(ctx)
    checker = PlanChecker(ctx, tracks, list(range(1, reels + 1)), {}, len(scout.items))
    for k in range(runs):
        before = len(ctx.ledger.data.calls)
        entry = {"run": k + 1}
        try:
            plans = run_director(ctx, scout, list(range(1, reels + 1)), {})
            entry["schema_ok"] = True
        except AgentFailed as e:
            entry.update(schema_ok=False, error=str(e))
            plans = {}
        calls = ctx.ledger.data.calls[before:]
        entry["first_try"] = bool(calls) and calls[0].accepted
        entry["reels"] = []
        for r, plan in plans.items():
            save_model(out_dir / f"run-{k + 1}" / f"plan-{r}.json", plan)
            rc = check_reel(plan, checker.beats(plan.music.track), checker.sources, ctx.cfg, ctx.opts.length_s,
                            ctx.cap_s)
            entry["reels"].append({"reel": r, **asdict(rc), "ok": rc.ok})
        report["director"].append(entry)
        if roles and plans and "roles" not in report:  # the seed roles on the first valid plans (#110)
            from editz.agents.roles import run_evals as role_evals
            report["roles"] = role_evals(ctx, plans)
    d = report["director"]
    report["summary"] = {
        "director_runs": len(d),
        "schema_ok": sum(e["schema_ok"] for e in d),
        "first_try": sum(e["first_try"] for e in d),
        "reels_ok": sum(r["ok"] for e in d for r in e["reels"]),
        "reels": sum(len(e["reels"]) for e in d),
        "usd": ctx.ledger.spent,
        **({"roles_accepted": sum(r["accepted"] for r in report["roles"]), "role_calls": len(report["roles"]),
            "roles_first_try": sum(r["first_try"] for r in report["roles"])} if "roles" in report else {}),
    }
    write_json(out_dir / "eval.json", report)
    return report
