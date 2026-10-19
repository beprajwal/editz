"""Scout: candidates.json + keyframes -> scout.json (score 0-10, tags, best proxy-space yaw/pitch, one line).

Candidates go in batches that fit [agents.scout] max_images (keyframes per candidate: [agents]
scout_keyframes). Each batch must score exactly its own candidates. scout.json records the candidates
fingerprint it was made from, so new or changed candidates re-run Scout."""
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.schemas import ScoutFile, ScoutItem, ScoutOutput
from editz.candidates import Candidate, CandidatesFile, load_candidates
from editz.fsutil import write_json

SUBMIT_HELP = "Submit the scores for every candidate of this batch: {items: [...]}."


def scout_path(ctx: RunContext):
    return ctx.project.root / "scout.json"


def load_scout(ctx: RunContext) -> ScoutFile | None:
    path = scout_path(ctx)
    if not path.is_file():
        return None
    try:
        return ScoutFile.model_validate_json(path.read_bytes())
    except ValueError:
        return None


def is_current(ctx: RunContext, cands: CandidatesFile) -> bool:
    """scout.json was made from these candidates and covers every candidate of the selected sources (--use),
    so a run on a subset neither re-scouts what is scored nor discards what another run scored."""
    scout = load_scout(ctx)
    if scout is None or scout.candidates_fingerprint != cands.fingerprint:
        return False
    return {c.id for c in cands.candidates if c.source in ctx.sources} <= {i.candidate for i in scout.items}


def keyframes(c: Candidate, n: int):
    """The moment keyframes first (they show the action), then the four directions."""
    ordered = sorted(c.keyframes, key=lambda k: (k.kind != "moment", k.t))
    return ordered[:n]


def summary(c: Candidate, n: int) -> dict:
    return {"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s, "peak_s": c.peak_s,
            "telemetry_score": round(c.score, 3), "content_type": c.content_type, "golden_hour": c.golden_hour,
            "signals": {k: round(v, 3) for k, v in c.signals.items()},
            "keyframes": [{"label": f"{c.id} kf{i}", "t": k.t, "yaw": k.yaw, "pitch": k.pitch, "fov": k.fov,
                           "kind": k.kind} for i, k in enumerate(keyframes(c, n))]}


def batches(cands: list[Candidate], per_batch: int) -> list[list[Candidate]]:
    return [cands[i:i + per_batch] for i in range(0, len(cands), per_batch)]


def scout_batch(ctx: RunContext, batch: list[Candidate], index: int, total: int) -> list[ScoutItem]:
    n = ctx.cfg.agents.scout_keyframes
    content = [task(f"Score these {len(batch)} candidates (batch {index} of {total}). Each candidate's keyframes "
                    "follow, labelled '<candidate id> kf<k>'."),
               untrusted("candidates", [summary(c, n) for c in batch])]
    for c in batch:
        for i, k in enumerate(keyframes(c, n)):
            content.append(image(ctx.project.root / k.path, f"{c.id} kf{i}"))
    req, _ = ctx.bound("scout", "scout", "scout", None, content, Binding("scout", {"want": [c.id for c in batch]}),
                       SUBMIT_HELP)
    return ctx.call(req).items


@binder("scout", "scout", ScoutOutput)
def bind_scout(ctx: RunContext, tctx, params: dict) -> Bound:
    """No tools: Scout scores what it sees. The check: exactly this batch's candidates."""
    want = set(params["want"])

    def check(out: ScoutOutput) -> list[str]:
        got = [i.candidate for i in out.items]
        errors = []
        if sorted(got) != sorted(want):
            missing, extra = sorted(want - set(got)), sorted(set(got) - want)
            errors.append(f"score exactly this batch's candidates; missing {missing}, unknown {extra}"
                          + (", duplicates" if len(got) != len(set(got)) else ""))
        return errors

    return Bound(ScoutOutput, [], check)


def run_scout(ctx: RunContext, out: Path | None = None, rescore: bool = False) -> ScoutFile:
    """Score the selected sources' candidates. Scores already in scout.json for the same candidates are reused
    unless `rescore` (a forced `--from scout`) or an explicit `out` (evals) asks for fresh ones."""
    cands = load_candidates(ctx.project)
    pool = [c for c in cands.candidates if c.source in ctx.sources]
    kept: list[ScoutItem] = []
    if out is None and not rescore:  # reuse what scout.json already has for these candidates; score only what is missing
        old = load_scout(ctx)
        if old is not None and old.candidates_fingerprint == cands.fingerprint:
            kept = list(old.items)
            have = {i.candidate for i in kept}
            pool = [c for c in pool if c.id not in have]
    per = max(1, ctx.agent("scout").max_images // ctx.cfg.agents.scout_keyframes)
    groups = batches(pool, per)
    items: list[ScoutItem] = list(kept)
    for i, group in enumerate(groups, 1):
        items.extend(scout_batch(ctx, group, i, len(groups)))
    result = ScoutFile(candidates_fingerprint=cands.fingerprint, model=ctx.agent("scout").model, items=items)
    write_json(out or scout_path(ctx), result.model_dump(mode="json"))
    return result


def ranked(ctx: RunContext, scout: ScoutFile, cands: CandidatesFile) -> list[tuple[Candidate, ScoutItem]]:
    """Candidates of the selected sources, best Scout score first (telemetry rank breaks ties)."""
    pairs = [(c, scout.find(c.id)) for c in cands.candidates if c.source in ctx.sources]
    pairs = [(c, s) for c, s in pairs if s is not None]
    return sorted(pairs, key=lambda p: (-p[1].score, p[0].rank))


def hint_for(ranked_pairs, source: str, in_s: float, out_s: float) -> tuple[float, float]:
    """Proxy-space yaw/pitch of the candidate that overlaps a clip most (0, 0 when none does)."""
    best, best_overlap = (0.0, 0.0), 0.0
    for c, s in ranked_pairs:
        if c.source != source:
            continue
        overlap = min(out_s, c.out_s) - max(in_s, c.in_s)
        if overlap > best_overlap:
            best, best_overlap = (s.yaw, s.pitch), overlap
    return best
