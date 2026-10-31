"""Crafter: replay-safe authoring, controller-owned visual QA, and explicit fallbacks."""
from __future__ import annotations

import fcntl
import hashlib
import math
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from editz.agents.asset_review import review_asset
from editz.agents.binding import Binding, Bound, binder
from editz.agents.interactive import AwaitingAgent, AwaitingCheckpoint
from editz.agents.library_tools import AUTHORING, authoring_tools, session_for
from editz.agents.prompting import task, untrusted
from editz.agents.runner import AgentFailed, scrub
from editz.agents.usage import BudgetExceeded, UsageFile
from editz.assetlib.authoring import DraftId
from editz.assetlib.canonical import canonical_json
from editz.assetlib.models import AssetRef, STRICT, parse_ref, resolve_params
from editz.assetlib.plan import AssetRequest, RequestId, asset_uses
from editz.assetlib.store import LibraryError, _directory, _json, _mkdir, _read, _regular, _write_json
from editz.reel import reel_dir

KINDS = ("transition", "effect", "filter", "graphic", "sound")
SUBMIT_HELP = "Submit {results:[{reel,request_id,ref OR draft_id OR failed:true,reason?}],notes?}; exactly one result per request."


class CrafterResult(BaseModel):
    model_config = STRICT
    reel: int = Field(ge=1, le=100000)
    request_id: RequestId
    ref: AssetRef | None = None
    draft_id: DraftId | None = None
    failed: bool = False
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _choice(self):
        if sum((self.ref is not None, self.draft_id is not None, self.failed)) != 1:
            raise ValueError("choose exactly one existing ref, saved draft_id, or failed=true")
        if self.failed and not self.reason.strip():
            raise ValueError("failed requests require an explicit reason")
        return self


class CrafterOutput(BaseModel):
    model_config = STRICT
    results: list[CrafterResult] = Field(max_length=160)
    notes: str = Field(default="", max_length=2000)


class _Request(BaseModel):
    model_config = STRICT
    reel: int = Field(ge=1, le=100000)
    request: AssetRequest


class _Binding(BaseModel):
    model_config = STRICT
    scope_id: str = Field(min_length=1, max_length=500)
    call_id: Annotated[str, StringConstraints(pattern=r"^crafter:[0-9a-f]{32}$")]
    invention: Literal["off", "low", "normal", "bold"]
    requests: list[_Request] = Field(min_length=1, max_length=160)


def request_key(plan) -> str:
    """Only authored asset intent and placement; never stitched paths or later edit decoration."""
    value = {"reel": plan.reel, "requests": [r.model_dump(mode="json") for r in plan.asset_requests],
             "uses": [{"kind": kind, "where": where, "use": use.model_dump(mode="json")}
                      for kind, use, where in asset_uses(plan)
                      if use.ref.startswith("new:") and use.ref[4:] in {r.id for r in plan.asset_requests}]}
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _session(ctx, params):
    args = _Binding.model_validate(params)
    return session_for(ctx, args.scope_id, call_id=args.call_id, invention=args.invention, kinds=KINDS)


def _controller_dir(session, call_id):
    folder = session.session_dir / "controller" / call_id.partition(":")[2]
    _mkdir(folder)
    return folder


@contextmanager
def _lock(folder, name):
    _mkdir(folder)
    parent = _directory(folder)
    try:
        try:
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        except OSError as exc:
            raise LibraryError("unsafe authoring controller lock") from exc
        try:
            _regular(os.fstat(fd), name)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    finally:
        os.close(parent)


class AuthoringShareExceeded(Exception):
    """The authoring share is spent; this is never permission to skip global-budget QA."""


class AuthoringInterrupted(Exception):
    """A paid call may have completed before a crash; do not launch it again."""


class AuthoringSpend:
    """One persisted USD share for every authoring role in a semantic run.

    run(key, cap, callback) supplies the actual allowed cap to callback. Successful
    JSON results are cached. AwaitingAgent/Checkpoint retain the reservation and
    resume the same operation; an unknown interruption is conservatively charged.
    """
    def __init__(self, ctx, scope_id):
        if ctx.ledger is None:
            raise ValueError("authoring spend belongs to the controller, not reopened MCP contexts")
        self.ctx = ctx
        self.scope = scope_id
        self.limit = round(min(ctx.cfg.agents.max_usd_per_run, ctx.ledger.data.max_usd) *
                           ctx.cfg.library.budget.max_usd_share, 6)
        self.folder = ctx.project.root / "authoring" / "spend" / hashlib.sha256(scope_id.encode()).hexdigest()[:32]
        self.path = self.folder / "spend.json"
        with _lock(self.folder, ".lock"):
            if not self.path.exists():
                _write_json(self.path, {"version": 1, "scope": scope_id, "limit": self.limit, "operations": {}})
            self._load()

    def _load(self):
        state = _json(self.path)
        if (set(state) != {"version", "scope", "limit", "operations"} or state["version"] != 1 or
                state["scope"] != self.scope or state["limit"] != self.limit or not isinstance(state["operations"], dict)):
            raise LibraryError("authoring spending state or scope limit changed")
        for item in state["operations"].values():
            if (item.get("status") not in {"running", "suspended", "complete", "failed"} or
                    type(item.get("cap")) not in (int, float) or not math.isfinite(item["cap"]) or item["cap"] < 0 or
                    item.get("cost") is not None and (type(item["cost"]) not in (int, float) or
                    not math.isfinite(item["cost"]) or item["cost"] < 0)):
                raise LibraryError("corrupt authoring spending record")
        return state

    @staticmethod
    def _is_authoring(row):
        return (row.agent == "crafter" or row.stage == "asset-review" or
                bool(set(row.tool_calls) & {"asset_draft", "asset_save", "asset_fork"}))

    def _remaining(self, state):
        spent = sum(item["cost"] if item["cost"] is not None else item["cap"] for item in state["operations"].values())
        charged = {tuple(pair) for item in state["operations"].values() for pair in item.get("charges", [])}
        ledger = self.ctx.ledger
        for row in ledger.data.calls:
            if self._is_authoring(row) and (str(ledger.path), row.n) not in charged:
                spent += row.cost_usd
        # Preserve externally accumulated authoring totals if an older ledger omitted call rows.
        spent += max(0., ledger.data.by_agent.get("crafter", 0.) -
                     sum(row.cost_usd for row in ledger.data.calls if row.agent == "crafter"))
        return max(0., round(self.limit - spent, 6))

    def remaining(self):
        with _lock(self.folder, ".lock"):
            return self._remaining(self._load())

    def budget_exhausted(self, key):
        """Verify a global stop against the original persisted ledger, including after resume."""
        with _lock(self.folder, ".lock"):
            operation = self._load()["operations"].get(key)
            if operation is None:
                return False
            for attempt in operation["attempts"]:
                path = Path(attempt["ledger"])
                if not path.is_relative_to(self.ctx.project.root / "runs") or ".." in path.parts:
                    raise LibraryError("authoring spending ledger path escaped the project")
                ledger = UsageFile.model_validate(_json(path))
                tokens = ledger.max_tokens is not None and ledger.total_tokens >= ledger.max_tokens
                dollars = ledger.max_usd - ledger.total_usd < max(.01, ledger.max_usd * .05)
                if ledger.stopped is not None and (tokens or dollars):
                    return True
            return False

    def _account(self, operation):
        seen, total = set(), 0.
        for attempt in operation["attempts"]:
            path = Path(attempt["ledger"])
            if not path.is_relative_to(self.ctx.project.root / "runs") or ".." in path.parts:
                raise LibraryError("authoring spending ledger path escaped the project")
            ledger = UsageFile.model_validate(_json(path))
            for row in ledger.calls[attempt["start"]:attempt.get("end")]:
                identity = (str(path), row.n)
                if identity not in seen:
                    seen.add(identity)
                    total += row.cost_usd
        return round(total, 6), [list(pair) for pair in sorted(seen)]

    def run(self, key, cap, callback, *, recover=None):
        if not isinstance(key, str) or not 1 <= len(key) <= 300 or not math.isfinite(cap) or cap <= 0:
            raise ValueError("authoring operation key and cap must be bounded")
        with _lock(self.folder, ".lock"):
            state = self._load()
            operation = state["operations"].get(key)
            if operation and operation["status"] == "complete":
                return operation["result"]
            if operation and operation["status"] == "failed":
                raise AuthoringInterrupted(operation.get("error", "authoring operation previously failed"))
            if operation and operation["status"] == "running":
                result = recover() if recover is not None else None
                cost, charges = self._account(operation)
                operation.update(cost=cost if charges else operation["cap"], charges=charges)
                if result is not None:
                    canonical_json(result)
                    operation.update(status="complete", result=result)
                    _write_json(self.path, state)
                    return result
                operation.update(status="failed", error="interrupted authoring operation; reserved cost retained")
                _write_json(self.path, state)
                raise AuthoringInterrupted(operation["error"])
            if operation is None:
                allowance = min(float(cap), self._remaining(state))
                if allowance < .0001:
                    raise AuthoringShareExceeded("authoring USD share exhausted")
                operation = {"status": "running", "cap": math.floor(allowance * 10000) / 10000, "cost": None,
                             "charges": [], "attempts": [], "result": None}
                state["operations"][key] = operation
            operation["status"] = "running"
            attempt = {"ledger": str(self.ctx.ledger.path), "start": len(self.ctx.ledger.data.calls)}
            operation["attempts"].append(attempt)
            _write_json(self.path, state)
            try:
                result = callback(operation["cap"])
                canonical_json(result)
            except (AwaitingAgent, AwaitingCheckpoint):
                attempt["end"] = len(self.ctx.ledger.data.calls)
                operation["status"] = "suspended"
                _write_json(self.path, state)
                raise
            except Exception as exc:
                attempt["end"] = len(self.ctx.ledger.data.calls)
                cost, charges = self._account(operation)
                trustworthy_zero = isinstance(exc, BudgetExceeded) and self.ctx.ledger.data.stopped is not None
                operation.update(status="failed", cost=cost if charges or trustworthy_zero else operation["cap"],
                                 charges=charges, error=scrub(str(exc), limit=600))
                _write_json(self.path, state)
                raise
            attempt["end"] = len(self.ctx.ledger.data.calls)
            cost, charges = self._account(operation)
            operation.update(status="complete", cost=cost, charges=charges, result=result)
            _write_json(self.path, state)
            return result


def _check_output(session, expected, output):
    errors, seen = [], set()
    for item in output.results:
        key = (item.reel, item.request_id)
        if key not in expected:
            errors.append(f"unknown request {item.reel}:{item.request_id}")
            continue
        if key in seen:
            errors.append(f"duplicate result for {item.reel}:{item.request_id}")
            continue
        seen.add(key)
        request = expected[key]
        try:
            if item.ref:
                asset = session.library.get(item.ref, kind=request.kind)
                if asset.manifest.kind != request.kind:
                    raise LibraryError("asset kind does not match the request")
            elif item.draft_id:
                info = session.draft_info(item.draft_id)
                if info["manifest"].kind != request.kind:
                    raise LibraryError("draft kind does not match the request")
                if info["status"] not in {"pending_qa", "publishing", "published", "reused"}:
                    raise LibraryError("asset_save must queue the draft before submitting its id")
        except (ValueError, OSError) as exc:
            errors.append(f"{item.reel}:{item.request_id}: {scrub(str(exc), limit=300)}")
    missing = set(expected) - seen
    if missing:
        errors.append("missing requests: " + ", ".join(f"{r}:{name}" for r, name in sorted(missing)))
    return errors


@binder("crafter", "crafter", CrafterOutput, AUTHORING)
def bind_crafter(ctx, tctx, params):
    args = _Binding.model_validate(params)
    session = _session(ctx, params)
    expected = {(row.reel, row.request.id): row.request for row in args.requests}
    if len(expected) != len(args.requests) or any(r.kind not in KINDS for r in expected.values()):
        raise ValueError("invalid or ambiguous Crafter requests")
    output_file = _controller_dir(session, args.call_id) / "accepted.json"
    def check(output):
        errors = _check_output(session, expected, output)
        if errors:
            return errors
        result = output.model_dump(mode="json")
        if output_file.exists() and _json(output_file) != result:
            return ["a different result already completed this Crafter call"]
        _write_json(output_file, result)
        return []
    return Bound(CrafterOutput, authoring_tools(session, tctx), check=check, state=session)


def cached_review(cache_dir, content_sha256):
    """Recover a completed paid QA result without starting another model call."""
    from editz.agents.asset_review import AssetReviewOutput
    root = Path(cache_dir)
    if not root.exists():
        return None
    parent = _directory(root)
    try:
        names = sorted(os.listdir(parent))
    finally:
        os.close(parent)
    if len(names) > 1000:
        raise LibraryError("asset review cache file count exceeded")
    matches = []
    for name in names:
        if not re.fullmatch(r"[0-9a-f]{24}\.json", name):
            continue
        result = _json(root / name)
        if result.get("content_sha256") != content_sha256:
            continue
        if result.get("request_key") != name[:-5]:
            raise LibraryError("asset review recovery identity mismatch")
        AssetReviewOutput.model_validate({k: result[k] for k in ("passed", "reason", "near_copy")})
        matches.append(result)
    if len(matches) > 1:
        raise LibraryError("ambiguous completed visual QA recovery")
    return matches[0] if matches else None


def _fallback(request, reason):
    return {"request_id": request.id, "status": "fallback", "ref": request.fallback_ref,
            "reason": scrub(reason, limit=500)}


def _compatible(plan, request, asset):
    for _, use, location in asset_uses(plan):
        if use.ref != f"new:{request.id}":
            continue
        resolve_params(asset.manifest.params, use.params)
        if asset.manifest.tier == 2 and (not location.startswith("clip:") or ":effect:" not in location
                                         or use.keyframes):
            raise LibraryError(f"{location}: a reel takes Tier 2 assets only as unkeyframed clip effects/filters")
        for keyframe in use.keyframes:
            resolve_params(asset.manifest.params, keyframe.params)
            if any(not asset.manifest.params[name].animatable for name in keyframe.params):
                raise LibraryError(f"{location}: asset cannot animate the requested parameters")
        if request.kind == "transition":
            cid = location.split(":")[1]
            index = next(i for i, clip in enumerate(plan.clips) if clip.id == cid)
            if asset.manifest.constraints.same_source and index and \
                    plan.clips[index - 1].source != plan.clips[index].source:
                raise LibraryError(f"{location}: asset requires the same source")
            frames = plan.clips[index].transition.frames
            bounds = asset.manifest.constraints
            if frames is not None and ((bounds.min_frames is not None and frames < bounds.min_frames) or
                                       (bounds.max_frames is not None and frames > bounds.max_frames)):
                raise LibraryError(f"{location}: asset frame constraints do not fit")


def _write_outcomes(ctx, plans, details):
    results = {}
    for plan in plans:
        rows = [details[f"{plan.reel}:{r.id}"] for r in plan.asset_requests]
        outcomes = {row["request_id"]: row["ref"] for row in rows}
        _write_json(reel_dir(ctx.project, plan.reel) / "asset-outcomes.json",
                    {"version": 1, "request_key": request_key(plan), "outcomes": outcomes, "details": rows})
        results[plan.reel] = outcomes
    return results


def fallback_outcomes(ctx, plan, reason, request_ids=None):
    """Persist a failed placement's fallbacks without another authoring call."""
    path = reel_dir(ctx.project, plan.reel) / "asset-outcomes.json"
    saved = _json(path)
    expected = {request.id for request in plan.asset_requests}
    if (saved.get("version") != 1 or saved.get("request_key") != request_key(plan) or
            set(saved.get("outcomes", {})) != expected):
        raise LibraryError("cannot replace stale Crafter outcomes")
    selected = expected if request_ids is None else set(request_ids)
    if not selected <= expected:
        raise LibraryError("unknown asset request fallback")
    prior = {row["request_id"]: row for row in saved["details"]}
    details = {f"{plan.reel}:{request.id}":
               _fallback(request, reason) if request.id in selected else prior[request.id]
               for request in plan.asset_requests}
    return _write_outcomes(ctx, [plan], details)[plan.reel]


def run_crafter(ctx, plans):
    """Reuse per-reel completion when a later stage redoes only part of a batch."""
    plans = sorted(plans, key=lambda plan: plan.reel)
    if len(plans) > 20 or len({p.reel for p in plans}) != len(plans):
        raise ValueError("Crafter requires at most twenty distinct reels")
    if not any(plan.asset_requests for plan in plans):
        return _write_outcomes(ctx, plans, {})
    identity = hashlib.sha256(canonical_json([request_key(p) for p in plans])).hexdigest()[:32]
    session_root = ctx.project.root / "authoring" / hashlib.sha256(ctx.authoring_scope_id.encode()).hexdigest()[:32]
    if (session_root / "controller" / identity / "controller.json").exists():
        return _run_crafter(ctx, plans)
    from editz.agents.library_tools import library_for
    from editz.assetlib.expand import AssetLock
    completed, pending = {}, []
    library = None
    for plan in plans:
        folder = reel_dir(ctx.project, plan.reel)
        path = folder / "asset-outcomes.json"
        saved = _json(path) if path.exists() else {}
        expected = {r.id for r in plan.asset_requests}
        if (saved.get("version") != 1 or saved.get("request_key") != request_key(plan) or
                set(saved.get("outcomes", {})) != expected):
            pending.append(plan)
            continue
        if not expected:
            completed[plan.reel] = {}
            continue
        library = library or library_for(ctx)
        lock_path = folder / "assets.lock.json"
        lock = AssetLock.model_validate(_json(lock_path)) if lock_path.exists() else AssetLock()
        details = {}
        for request in plan.asset_requests:
            ref = saved["outcomes"][request.id]
            try:
                parsed = parse_ref(ref)
                asset = library.get(ref, kind=request.kind,
                                    allow_deleted=parsed.hash_prefix in lock.assets.values(),
                                    locked_dependencies=lock.dependencies)
                _compatible(plan, request, asset)
                details[f"{plan.reel}:{request.id}"] = {
                    "request_id": request.id, "status": "reused", "ref": asset.ref, "reason": "completed reel"}
            except (ValueError, OSError) as exc:
                details[f"{plan.reel}:{request.id}"] = _fallback(request, str(exc))
        completed.update(_write_outcomes(ctx, [plan], details))
    if pending:
        completed.update(_run_crafter(ctx, pending))
    return dict(sorted(completed.items()))


def _run_crafter(ctx, plans):
    """Return {reel: {request_id: pinned_ref_or_authored_fallback}}, preserving authored plans."""
    plans = sorted(plans, key=lambda plan: plan.reel)
    if len(plans) > 20 or len({p.reel for p in plans}) != len(plans):
        raise ValueError("Crafter requires at most twenty distinct reels")
    all_requests = {(p.reel, r.id): r for p in plans for r in p.asset_requests}
    by_reel = {p.reel: p for p in plans}
    if not all_requests:
        return _write_outcomes(ctx, plans, {})
    identity = hashlib.sha256(canonical_json([request_key(p) for p in plans])).hexdigest()[:32]
    call_id = "crafter:" + identity
    scope = ctx.authoring_scope_id
    invention = ctx.authoring_invention
    expected = {key: request for key, request in all_requests.items() if request.kind in KINDS}
    # The shared session applies the same global invention quotas as other authoring roles.
    session = session_for(ctx, scope, call_id=call_id, kinds=KINDS, invention=invention)
    folder = _controller_dir(session, call_id)
    params = {"scope_id": scope, "call_id": call_id, "invention": invention,
              "requests": [{"reel": reel, "request": request.model_dump(mode="json")}
                           for (reel, _), request in sorted(expected.items())]}
    with _lock(folder, ".controller.lock"):
        state_path = folder / "controller.json"
        if state_path.exists():
            state = _json(state_path)
            if state.get("identity") != identity or state.get("scope") != scope:
                raise LibraryError("Crafter controller state identity mismatch")
        else:
            state = {"version": 1, "identity": identity, "scope": scope, "details": {}}
            _write_json(state_path, state)
        # A later placement check or owner review can replace a completed result.
        # Keep that persisted fallback authoritative across batch and process resumes.
        for plan in plans:
            path = reel_dir(ctx.project, plan.reel) / "asset-outcomes.json"
            saved = _json(path) if path.exists() else {}
            if (saved.get("version") == 1 and saved.get("request_key") == request_key(plan) and
                    set(saved.get("outcomes", {})) == {r.id for r in plan.asset_requests}):
                for row in saved.get("details", []):
                    if row.get("status") == "fallback" and row.get("request_id") in saved["outcomes"]:
                        state["details"][f"{plan.reel}:{row['request_id']}"] = row
        for (reel, rid), request in all_requests.items():
            key = f"{reel}:{rid}"
            detail = state["details"].get(key)
            if detail and detail["status"] != "fallback":
                try:
                    from editz.assetlib.expand import AssetLock
                    lock_path = reel_dir(ctx.project, reel) / "assets.lock.json"
                    lock = AssetLock.model_validate(_json(lock_path)) if lock_path.exists() else AssetLock()
                    asset = session.library.get(
                        detail["ref"], kind=request.kind,
                        allow_deleted=parse_ref(detail["ref"]).hash_prefix in lock.assets.values(),
                        locked_dependencies=lock.dependencies)
                    _compatible(by_reel[reel], request, asset)
                except (ValueError, OSError) as exc:
                    state["details"][key] = _fallback(request, str(exc))
        if set(state["details"]) == {f"{reel}:{rid}" for reel, rid in all_requests}:
            _write_json(state_path, state)
            return _write_outcomes(ctx, plans, state["details"])
        for key, request in all_requests.items():
            if request.kind not in KINDS:
                state["details"][f"{key[0]}:{key[1]}"] = _fallback(request, "request kind is not owned by the v0.7 Crafter")
        if not expected or invention == "off":
            for (reel, rid), request in expected.items():
                state["details"][f"{reel}:{rid}"] = _fallback(request, "invention is off; use the requested fallback")
            _write_json(state_path, state)
            return _write_outcomes(ctx, plans, state["details"])
        spend = AuthoringSpend(ctx, scope)
        digest = session.snapshot_digest(call_id, kinds=sorted({r.kind for r in expected.values()}),
                                         text=ctx.opts.brief)
        content = [task("Fulfil every listed asset request. Prefer offered assets; otherwise fork, validate, and save a draft. "
                        "Return pending draft IDs for controller visual QA, or an explicit failure. Never claim to publish or review an asset."),
                   untrusted("asset_requests", params["requests"]), untrusted("library_digest", digest),
                   untrusted("authoring_limits", session.limits)]
        if session.tier2:
            content.append(task("Tier 2 is enabled for this run: engine python runs a NumPy/OpenCV processor in a "
                                "network-less sandbox. Use it only when no Tier 1 graph or expression can express a "
                                "request (pixel sorting, datamosh-style smears, particles), give tier2_reason, and read "
                                "asset_schema with engine python first. It counts double against the budget."))
        req, bound = ctx.bound("crafter", "crafter", "crafter", None, content, Binding("crafter", params), SUBMIT_HELP)
        req.max_sessions = 1  # a second paid session cannot spend beyond the reserved operation cap
        accepted = folder / "accepted.json"
        def recover():
            return _json(accepted) if accepted.exists() else None
        def author(cap):
            req.max_usd = min(req.max_usd, cap)
            # Interactive replay clears its inbox and accounts tool/image usage without calling another model.
            if accepted.exists() and getattr(ctx.runner, "name", None) != "interactive":
                return recover()
            return ctx.call(req).model_dump(mode="json")
        try:
            raw = spend.run(call_id, ctx.agent("crafter").max_usd, author, recover=recover)
            output = CrafterOutput.model_validate(raw)
        except (AwaitingAgent, AwaitingCheckpoint):
            raise
        except (AgentFailed, BudgetExceeded, AuthoringShareExceeded, AuthoringInterrupted, ValueError, OSError) as exc:
            for (reel, rid), request in expected.items():
                state["details"].setdefault(f"{reel}:{rid}", _fallback(request, str(exc)))
            _write_json(state_path, state)
            return _write_outcomes(ctx, plans, state["details"])
        by_key = {(row.reel, row.request_id): row for row in output.results}
        for (reel, rid), request in sorted(expected.items()):
            key = f"{reel}:{rid}"
            if key in state["details"]:
                continue
            row = by_key.get((reel, rid))
            try:
                if row is None:
                    raise LibraryError("Crafter omitted the request")
                if row.failed:
                    raise LibraryError(row.reason)
                if row.ref:
                    asset = session.library.get(row.ref, kind=request.kind)
                    _compatible(by_reel[reel], request, asset)
                    detail = {"request_id": rid, "status": "reused", "ref": asset.ref, "reason": row.reason}
                else:
                    info = session.draft_info(row.draft_id)
                    if info["manifest"].kind != request.kind:
                        raise LibraryError("draft kind does not match request")
                    queued = session.save(row.draft_id, request_id=rid)
                    if queued["status"] in {"published", "reused"}:
                        result = queued
                    elif queued["status"] == "pending_qa" and info["manifest"].kind == "sound":
                        # G10 reviews frames; a sound's safety and length are its numeric G8 (decision: v0.9)
                        result = session.finalize(row.draft_id, {"passed": True, "status": "passed", "reason":
                                                                 "sound: gated numerically (G0/G1/G7/G8/G9)"})
                    elif queued["status"] == "pending_qa":
                        if info["preview"] is None:
                            raise LibraryError("saved draft has no verified visual QA preview")
                        def review(cap):
                            return review_asset(ctx, info["manifest"], info["preview"], info["validation"],
                                                library=session.library, cache_dir=folder / "qa", reel=reel, max_usd=cap)
                        review_key = "asset-review:" + info["manifest"].content_sha256
                        qa = spend.run(review_key, min(.05, ctx.cfg.agents.asset_qa.max_usd), review,
                                       recover=lambda: cached_review(folder / "qa", info["manifest"].content_sha256))
                        if qa.get("content_sha256") != info["manifest"].content_sha256:
                            raise LibraryError("visual QA verdict does not match the frozen draft hash")
                        if qa.get("near_copy") and qa.get("passed") is True:
                            raise LibraryError("a near-copy visual verdict cannot pass")
                        verdict = {"passed": qa.get("passed"), "reason": qa.get("reason", "")}
                        token = None
                        if qa.get("skipped"):
                            if (qa["skipped"] != "budget" or qa.get("budget_exhausted") is not True or
                                    not spend.budget_exhausted(review_key)):
                                raise LibraryError("visual QA skip lacks a verified exhausted global ledger")
                            verdict["skipped"] = "budget"
                            token = object()
                            # This controller capability proves the original ledger stop; MCP never sees it.
                            session.budget_authorizer = lambda candidate: candidate is token
                        result = session.finalize(row.draft_id, verdict, budget_token=token)
                    else:
                        raise LibraryError("draft did not pass numeric validation")
                    if result["status"] not in {"published", "reused"}:
                        raise LibraryError("visual QA rejected the draft")
                    asset = session.library.get(result["ref"], kind=request.kind)
                    _compatible(by_reel[reel], request, asset)
                    detail = {"request_id": rid, "status": result["status"], "ref": asset.ref,
                              "draft_id": row.draft_id, "reason": row.reason}
            except (AwaitingAgent, AwaitingCheckpoint):
                raise
            except (AgentFailed, BudgetExceeded, AuthoringShareExceeded, AuthoringInterrupted, ValueError, OSError) as exc:
                detail = _fallback(request, str(exc))
            state["details"][key] = detail
            _write_json(state_path, state)
        return _write_outcomes(ctx, plans, state["details"])
