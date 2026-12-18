"""Adds CivicLens server defaults to an existing sources.json: missing keys are added, lists are extended (no duplicates), nothing present is changed or removed."""
import json
import os
import sys


def merge(have, add):
    for k, v in add.items():
        if k.startswith("_"):
            continue
        if k not in have:
            have[k] = v
        elif isinstance(have[k], dict) and isinstance(v, dict):
            merge(have[k], v)
        elif isinstance(have[k], list) and isinstance(v, list):
            have[k] += [x for x in v if x not in have[k]]
    return have


if __name__ == "__main__":
    target, defaults = sys.argv[1], sys.argv[2]
    have = json.load(open(target)) if os.path.exists(target) else {}
    out = merge(have, json.load(open(defaults)))
    tmp = target + ".tmp"
    json.dump(out, open(tmp, "w"), indent=1)
    os.replace(tmp, target)
    print("settings merged")
