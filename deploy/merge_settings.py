"""Brings an existing sources.json up to the server defaults. Missing keys are added and lists extended; nothing else the owner set is changed.

Exception: the settings named in the defaults' "_managed" list (which AI models are used) are set to exactly what the defaults say, including removal, so a
dropped or renamed model cannot survive an update. The file as it was is kept as sources.json.before-<time>. An owner who wants to choose the models on the
server sets "managed_by_owner": true in sources.json."""
import copy
import json
import os
import sys
import time


def merge(have, add):
    for k, v in add.items():
        if k.startswith("_"):
            continue
        if k not in have:
            have[k] = copy.deepcopy(v)
        elif isinstance(have[k], dict) and isinstance(v, dict):
            merge(have[k], v)
        elif isinstance(have[k], list) and isinstance(v, list):
            have[k] += [x for x in v if x not in have[k]]
    return have


def _at(j, path):
    for k in path:
        if not isinstance(j, dict) or k not in j:
            return False, None
        j = j[k]
    return True, j


def manage(have, defaults):
    """Sets every managed setting to the default. Returns the names that changed."""
    if have.get("managed_by_owner") is True:
        return []
    changed = []
    for name in defaults.get("_managed") or []:
        path = name.split(".")
        want, val = _at(defaults, path)
        has, cur = _at(have, path)
        if (want, val) == (has, cur):
            continue
        if want:
            node = have
            for k in path[:-1]:
                node = node.setdefault(k, {})
            node[path[-1]] = copy.deepcopy(val)
        else:
            _at(have, path[:-1])[1].pop(path[-1])
        changed.append(name)
    return changed


def update(have, defaults):
    changed = manage(have, defaults)               # first, so a managed list is replaced and never extended
    if have.get("managed_by_owner") is True:
        defaults = copy.deepcopy(defaults)
        for name in defaults.get("_managed") or []:
            path = name.split(".")
            if _at(have, path)[0] and _at(defaults, path)[0]:
                _at(defaults, path[:-1])[1].pop(path[-1])
    return merge(have, defaults), changed


if __name__ == "__main__":
    target, defaults = sys.argv[1], sys.argv[2]
    raw = open(target).read() if os.path.exists(target) else "{}"
    out, changed = update(json.loads(raw), json.load(open(defaults)))
    if changed and raw != "{}":
        keep = target + ".before-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        with open(keep, "w") as fh:
            fh.write(raw)
        os.chmod(keep, 0o600)
        print("AI model settings brought up to date: " + ", ".join(changed))
    tmp = target + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(out, fh, indent=1)
    os.replace(tmp, target)
    print("settings merged")
