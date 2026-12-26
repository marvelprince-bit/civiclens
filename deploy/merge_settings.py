"""Replace managed provider settings exactly. Preserve local limits, consent and unrelated settings."""
import copy
import json
import os
import sys


MANAGED = {"ai_reader": ("readers", "arbiter", "backups", "rereaders", "paid_names", "enhanced_retry", "single_call", "no_cap_days"),
           "investigate": ("extractor", "checker", "paid_providers")}


def merge(have, add, section=""):
    if not section and "ai_reader" in add:
        reader = add["ai_reader"]
        pair = reader.get("readers", [])
        if len(pair) != 2 or len({x["model"] for x in pair}) != 2:
            raise ValueError("release must specify two distinct form readers")
    for key in MANAGED.get(section, ()):
        have.pop(key, None)
    for k, v in add.items():
        if k.startswith("_"):
            continue
        if k not in have:
            have[k] = copy.deepcopy(v)
        elif isinstance(have[k], dict) and isinstance(v, dict):
            merge(have[k], v, k)
        elif k in MANAGED:
            have[k] = copy.deepcopy(v)
        elif isinstance(have[k], list) and isinstance(v, list):
            have[k] += [x for x in v if x not in have[k]]
    return have


if __name__ == "__main__":
    target, defaults = sys.argv[1], sys.argv[2]
    have = json.load(open(target)) if os.path.exists(target) else {}
    out = merge(have, json.load(open(defaults)))
    os.umask(0o077)
    tmp = target + ".tmp"
    json.dump(out, open(tmp, "w"), indent=1)
    os.replace(tmp, target)
    print("settings merged")
