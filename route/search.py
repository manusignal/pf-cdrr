"""Bounded KiCad searches from one immutable input, ranked on verified output."""
from collections import Counter
from math import dist, fsum
from subprocess import TimeoutExpired
from time import monotonic
import board

LIMIT = 8


def metrics(report):
    changes = report["changes"].values()
    added = fsum(c["added"] for c in changes)
    removed = fsum(c["removed"] for c in changes)
    vias = sum(c["vias"] for c in changes)
    pulled = len(report["geometry"]["removed"]["vias"])
    delta = added - removed
    return dict(nets=len(changes), added=added, removed=removed, via_removals=pulled,
                vias=vias, delta=delta, score=delta + 10 * vias + .25 * removed)


def totals(scene):
    return dict(length=fsum(dist(t[4:6], t[6:8]) for t in scene["tracks"]) / board.NM,
                vias=len(scene["vias"]), drc=scene["drc"])


def order(m, goal):
    disruption = (m["nets"], m["removed"], m["via_removals"])
    if goal == "minimal":
        return (*disruption, m["delta"], m["vias"])
    if goal == "length":
        return (m["delta"], m["vias"], *disruption)
    if goal == "vias":
        return (m["vias"], m["delta"], *disruption)
    return (m["score"], *disruption, m["vias"], m["delta"])


def plan(scene, names):
    """Editable is a ceiling. First repair open nets while freezing more neighbors."""
    selected = set(names)
    if not selected or not selected <= set(scene["nets"]) - set(scene["locked"]):
        raise ValueError("Choose unlocked nets present on this board.")
    found = scene.get("native") or {}
    required = set(scene.get("open_nets", [])) | set(found.get("nets", []))
    if required - selected:
        raise ValueError("Include every net with an open connection or a short. Missing " +
                         ", ".join(sorted(required - selected)))
    # A selected net whose tracks take part in a violation is rerouted in every search.
    required |= set(found.get("suggested", [])) & selected
    lengths = Counter()
    vias = Counter(t[0] for t in scene["vias"])
    for t in scene["tracks"]:
        lengths[t[0]] += dist(t[4:6], t[6:8])
    optional = sorted(selected - required)
    small = required or {min(optional, key=lambda n: (lengths[n], vias[n]))}
    # Explore shortening an existing single-layer detour and removing via-heavy runs.
    short = required | ({max(optional, key=lambda n: (not vias[n], lengths[n]))} if optional else set())
    few = required | ({max(optional, key=lambda n: (vias[n], lengths[n]))} if optional else set())
    attempts = [(small, "balanced"), (short, "length"), (few, "vias"),
                (selected, "length"), (selected, "vias"), (selected, "balanced")]
    return list(dict.fromkeys((tuple(sorted(scope)), goal) for scope, goal in attempts))


class NoRepair(ValueError):
    """Nothing passed. ``attempts`` holds the outcome of every search."""

    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


def over(m, limits):
    """Name the first reviewer limit a measured repair exceeds."""
    for key, field in (("vias", "vias"), ("length_mm", "delta")):
        if key in (limits or {}) and m[field] > limits[key] + 1e-9:
            return key
    return None


def generate(pcb, project, before, names, dru=None, limits=None, prefer=None, guide=None):
    pool, attempts = [], []
    queue = [(scope, goal, frozenset()) for scope, goal in plan(before, names)]
    guide = board.guidance(guide, before, names) if guide else None
    found = before.get("native") or {}
    if found.get("pad_shorts"):
        raise NoRepair(f"KiCad reports {found['pad_shorts']} short(s) between pads, with no track involved. Routing cannot "
                       "remove them. Correct the footprint or mark it as a net tie in KiCad first.", [])
    if "keys" in found and (before.get("open_nets") or found.get("nets") or set(found.get("suggested", [])) & set(names)):
        # Something is broken. First reconnect it from the copper that is still good.
        queue.insert(0, (*queue[0][:2], frozenset({"keep"})))
        if {z[2] for z in before.get("zones", []) if not z[4]} & set(queue[0][0]):
            # A net with a pour needs no track from pad to pad. Remove only what is in the way and let the
            # pour connect the rest. KiCad refills it and rejects the result if anything is left open.
            queue.insert(0, (*queue[0][:2], frozenset({"keep", "poured"})))
    if guide:
        # Guidance is about every selected net, so no search may leave one out. Good copper can
        # stay only when all of them are broken, since nothing else would be rerouted.
        whole = tuple(sorted(set(names)))
        broken = set(before.get("open_nets", [])) | set(found.get("nets", [])) | set(found.get("suggested", []))
        first = [(whole, "balanced", frozenset({"keep"}))] if queue[0][2] and set(names) <= broken else []
        queue = first + [(whole, goal, frozenset()) for goal in ("balanced", "length", "vias")]
    protect = frozenset()
    # When nothing fits on the wanted layers alone, allow longer pieces elsewhere. The report states the share.
    wider = [5.0, 12.0] if guide and guide["layers"] else []
    while len(pool) < 3 and len(attempts) < LIMIT:
        if not queue:
            if pool or not wider:
                break
            guide = dict(guide, reach=wider.pop(0))
            queue = [(whole, goal, frozenset()) for goal in ("balanced", "length")]
        scope, goal, aids = queue.pop(0)
        aids = aids | protect
        record = dict(scope=list(scope), guide=goal)
        if guide and "reach" in guide:
            record["reach"] = guide["reach"]
        attempts.append(record)
        started = monotonic()
        try:
            extra = {} if dru is None else {"dru": dru}
            if guide:
                extra["guide"] = guide
            for aid in sorted(aids):
                extra[aid] = record[aid] = True
            data, scene, report = board.repair(pcb, project, before, list(scope), goal, **extra)
            if not board.verified(scene, report["audit"], before, names):
                raise ValueError("Unverified repair")
            diff = board.compare(before, scene, scope)
            if any(report.get(k) != v for k, v in diff.items()) or not diff["changes"]:
                raise ValueError("Invalid change set")
        except (ValueError, RuntimeError, TimeoutExpired) as exc:
            record["seconds"] = round(monotonic() - started, 1)
            record["result"] = ("unchanged" if "reproduced the existing" in str(exc)
                                else "timeout" if isinstance(exc, TimeoutExpired)
                                else "native" if "KiCad checks failed" in str(exc) else "failed")
            if isinstance(exc, board.Rejected):
                record["rejected"] = exc.kinds
            elif record["result"] == "failed":
                record["why"] = ("unrouted" if "PNS could not" in str(exc) else
                                 "session" if "Candidate failed" in str(exc) else str(exc).strip().splitlines()[-1][:120])
            if record["result"] == "native":
                # KiCad rejected the finished board. Repeat this search once with the router
                # steered away from what KiCad objected to, before moving to other scopes.
                kinds = set(getattr(exc, "kinds", {}))
                wanted = set()
                if "solder_mask_bridge" in kinds and before.get("mask"):
                    wanted.add("mask")
                if before.get("fills") and kinds != {"solder_mask_bridge"}:
                    wanted.add("spokes")
                if wanted - aids:
                    queue.insert(0, (scope, goal, aids | wanted))
            continue
        record["seconds"] = round(monotonic() - started, 1)
        # Compare spans directly so a split, reordered or reversed trace is a duplicate.
        if any(not board.compare(existing, scene, names)["changes"] for _, existing, _ in pool):
            record["result"] = "duplicate"
            continue
        # Once an aid rescued a search on this board, later searches start with it.
        protect = aids - {"keep", "poured"}
        if over(metrics(report), limits):
            record["result"] = "over_limit"
            continue
        record["result"] = "verified"
        report.update(guide=goal, metrics=metrics(report), goals=[], attempt=len(attempts))
        pool.append((data, scene, report))
    if not pool:
        if all(a["result"] == "unchanged" for a in attempts):
            raise NoRepair("All searches reproduced the working board. No changes needed.", attempts)
        if guide:
            raise NoRepair(f"No verified repair follows the guidance in {len(attempts)} attempts. Allow another layer or a "
                           "smaller area to avoid, or select fewer nets.", attempts)
        if any(a["result"] == "over_limit" for a in attempts):
            raise NoRepair(f"No verified repair within the stated limits in {len(attempts)} attempts.", attempts)
        raise NoRepair(f"No distinct verified repair in {len(attempts)} attempts. Check the editable nets and design rules.",
                       attempts)
    # A differential pair that a repair pulled apart passes KiCad's standard check. Prefer a candidate that kept it.
    hurt = lambda c: sum(p["damaged"] for p in c[2].get("pairs", []))
    for goal in ("minimal", "length", "vias"):
        winner = min(pool, key=lambda c: order(c[2]["metrics"], goal))
        winner[2]["goals"].append(goal)
    # When a repair could keep the good copper, the smallest change is the default choice.
    rule = prefer or ("minimal" if any(c[2].get("kept") for c in pool) else "balanced")
    best = min(pool, key=lambda c: (hurt(c), *order(c[2]["metrics"], rule)))
    clean = board.clean(before)
    keep = clean and best[2]["metrics"]["score"] >= 0
    for item in pool:
        item[2].update(requested=names, attempts=attempts, baseline=totals(before),
                       recommended=item is best and not keep, keep=keep, ranked_by=rule)
        if limits:
            item[2]["limits"] = limits
        if prefer:
            item[2]["prefer"] = prefer
    return pool
