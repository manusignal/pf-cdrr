"""Cases and manners for the second round of tuning. Used by write_requests.py --wide.

The first round learned the style of its messages. Here the meaning is drawn from more topics, the
reasons vary, and the writer is told how to speak, often without the usual words.
"""
import re

MANNERS = ["Do not use the words reroute, route or routing in any language.", "Hint at what you want instead of giving an order.", "Use at most ten words apart from the names.",
           "Start with what must not go wrong, then say what you want.", "Be sarcastic.", "Use slang and contractions.", "Write it as a question.", "Use only sentence fragments.",
           "Give a short reason for every wish.", "Tell it as a small story, with the wish hidden in the middle.", "Use shop talk of circuit board designers.", "Write like a ticket title and one line of detail.",
           "Use a figure of speech.", "Correct yourself once in the middle of the message, but end up with exactly the facts above.", "Refer to the names as 'this one' or 'that one' after the first use.",
           "Use unusual verbs.", "Sound worried about a deadline.", "Sound relaxed and brief.", "Put everything in one long sentence.", "Use your own plain words.", "Use your own plain words.", "Use your own plain words."]
WHY_REDO = ["", "", "", " The present track is ugly.", " The present track is too long.", " It failed in a test.", " It was drawn in a hurry.", " Its track was damaged by accident.", " A reviewer complained about it."]
WHY_KEEP = ["", "", " It has been measured and approved.", " A customer signed it off.", " It is matched to another line.", " It took a lot of work.", " It is certified.", " It is already in production.", " It is sensitive."]
WHY_AWAY = ["", "", " It gets warm.", " It is noisy.", " It is an antenna.", " A tool has to reach it.", " A shield goes over it.", " It is sensitive."]
MOVED = ["was moved", "was rotated", "was replaced by another package", "was shifted slightly", "sits in a new place", "was turned around", "has a new footprint", "was pushed aside for the case"]
OTHER = ["move component {p} a bit", "delete net {n}", "make net {n} wider", "add a test point to net {n}", "find a replacement for component {p}", "tell them how long net {n} is", "rename net {n}",
         "rotate component {p}", "connect net {n} to net {m}", "explain what component {p} does", "bring component {p} nearer to the edge", "add a capacitor next to component {p}", "make the text of component {p} smaller",
         "tell them whether net {n} is all right", "split net {n} in two", "order more of component {p}", "raise the current rating of net {n}", "put component {p} on a different footprint"]
# Third batch. The second one always said "must get a new track", and the model took "fix it" for other work.
REDO = ["must be fixed", "must be repaired", "has to change", "must be redone", "needs work", "must be cleaned up", "is to be improved", "must be laid out differently", "has to be corrected", "must be done over",
        "should be changed", "must be reworked", "needs repair", "must take another way", "is wrong and has to be put right"]
RESTORE = ["must be connected again", "needs its wiring repaired", "lost its connections, fix them", "must be hooked up again", "has broken connections that need repair", "needs its nets fixed"]
STAY = ["must stay as it is", "may not be changed", "is finished", "is not to be modified", "is approved and closed for changes", "must survive untouched", "would cause serious trouble if it changed", "is none of their business", "is fixed for good"]
GROUPS = ["the clock lines", "the USB signals", "the power nets", "the memory bus", "the analog part", "all the slow signals", "the motor outputs", "the long ones on the left"]


def invent(scene, rng, verbs=False):
    on = {}
    for pad in scene["pads"]:
        if pad[2]:
            on.setdefault(pad[0], set()).add(pad[2])
    plain = [n for n in scene["nets"] if re.fullmatch(r"[/+\-]?[A-Za-z0-9][A-Za-z0-9_/.+\-]{1,20}", n) and re.search("[A-Za-z]", n) and not n.lower().startswith(("net-", "unconnected"))]
    parts = [p for p in on if re.fullmatch(r"[A-Z]{1,3}\d{1,3}", p) and 2 <= len(on[p]) <= 6 and p not in scene["nets"]]
    rng.shuffle(plain)
    rng.shuffle(parts)
    if len(plain) < 7 or len(parts) < 3:
        return None
    draw = rng.random()
    if verbs:
        draw = .1 if draw < .12 else 1  # Mostly routing work, in other verbs.
    if draw < .2:
        words = rng.choice(OTHER)
        names = [value for key, value in (("{n}", plain[0]), ("{m}", plain[1]), ("{p}", parts[0])) if key in words]
        return dict(want=None, names=names, told=["They want you to " + words.format(n=plain[0], m=plain[1], p=parts[0]) + "." + rng.choice(["", "", "", " They do not ask for new tracks."])])
    if draw < .25:
        # A group nobody named. The answer has to hand the words back.
        group, names = rng.choice(GROUPS), [plain[0]] if rng.random() < .5 else []
        told = [f"The tracks of {group} must be drawn again. Call them just that and do not list any net."] + [f"Net {n} must also get a new track." for n in names]
        return dict(want=None, names=names, told=told, answer=dict(missing=group, roles={n: "reroute" for n in names}))
    if draw < .30:
        # A name this board does not have.
        bad = next(b for b in (plain[0].rstrip("0123456789") + rng.choice("QXZ") + str(rng.randint(2, 9)) for _ in range(99)) if b not in scene["nets"])
        names = [plain[1]] if rng.random() < .5 else []
        return dict(want=None, names=names, extra=bad, told=[f"Net {n} must get a new track." for n in [*names, bad]], answer=dict(missing=bad, roles={n: "reroute" for n in names}))
    if draw < .33:
        n = plain[0]
        return dict(want=None, names=[n], told=[f"Net {n} must get a new track.", f"Net {n} must not be changed at all. Say both, although they contradict each other."], answer=dict(missing=None, roles={n: "unclear"}))
    want, told, names, roles = dict(nets=set(), protected=[], objective=None, limits={}, guide={}), [], [], {}

    def add(name, role):
        names.append(name)
        roles[name] = role

    if rng.random() < .35:
        want["nets"] |= on[parts[0]]
        add(parts[0], "reroute")
        told.append(f"Component {parts[0]} {rng.choice(MOVED)} and " + (rng.choice(RESTORE) if verbs else "its connections must be restored") + ".")
    else:
        for n in plain[:rng.choice([1, 1, 1, 2, 3])]:
            want["nets"].add(n)
            add(n, "reroute")
        told.append(" and ".join(f"Net {n}" for n in names) + " " + (rng.choice(REDO) + ". Use such a verb and do not mention routing or tracks" if verbs else "must get a new track") + "." + rng.choice(WHY_REDO))
    if rng.random() < .45:
        for keep in [n for n in plain[3:] if n not in want["nets"]][:rng.choice([1, 1, 1, 2])]:
            want["protected"].append(keep)
            add(keep, "keep")
        if want["protected"]:
            told.append(" and ".join(f"Net {n}" for n in want["protected"]) + " " + (rng.choice(STAY) if verbs else "must stay as it is") + "." + rng.choice(WHY_KEEP))
    if rng.random() < .3:
        side = rng.choice(["top", "bottom"])
        want["guide"]["layers"] = ["F.Cu" if side == "top" else "B.Cu"]
        call = rng.choice(dict(top=["the top side", "the front", "F.Cu", "the component side", "the upper layer"], bottom=["the bottom side", "the back", "B.Cu", "the solder side", "the lower layer"])[side])
        told.append(rng.choice([f"New tracks belong on {call}.", f"New tracks belong on {call} and nowhere else.", f"The {'bottom' if side == 'top' else 'top'} must stay free of new tracks. This board has two copper layers."]))
    if rng.random() < .3:
        away = next((p for p in parts[1:] if not on[p] & want["nets"]), None)
        if away:
            want["guide"]["avoid"] = [away]
            add(away, "avoid")
            told.append(f"New tracks must keep a distance from component {away}." + rng.choice(WHY_AWAY))
    luck = rng.random()
    if luck < .28:
        want["objective"] = rng.choice(["length", "vias", "minimal"])
        told.append(rng.choice(dict(length=["The new tracks should be short.", "It is a fast signal, so length matters most.", "No detours."],
                                    vias=["They want few vias.", "Holes cost money, so fewer is better.", "Changing layers often is unwelcome."],
                                    minimal=["The rest of the layout should change as little as possible.", "The difference to the old board should be small.", "They want the smallest possible intervention."])[want["objective"]]))
    elif luck < .5:
        kind, k = rng.choice(["vias", "vias", "length_mm", "zero"]), rng.randint(1, 9)
        want["limits"] = {"vias": 0} if kind == "zero" else {kind: k}
        told.append(dict(vias=f"{k} additional vias are the most they accept.", length_mm=f"The track may become {k} mm longer at most.", zero="Not a single additional via is allowed.")[kind])
    if rng.random() < .15:
        near = next((p for p in reversed(parts) if p not in names and not on[p] & want["nets"]), None)
        if near:
            add(near, "mentioned")
            told.append(rng.choice([f"Component {near} only tells where the trouble is. Nothing has to happen to it.", f"You noticed it while working on component {near}, which is fine as it is and does not matter here."]))
    want["nets"] = sorted(want["nets"] - set(want["protected"]))
    want["protected"].sort()
    return dict(want=want, names=names, told=told, answer=dict(missing=None, roles=roles))
