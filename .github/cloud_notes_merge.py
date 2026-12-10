#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fold the notes Nii Okai wrote in the app (any device, synced through his Google account)
into the published journal file, data/commentary.js.

  cloud_notes_merge.py <commentary.js> [--also <other commentary.js>] [--from-json <file>]

Reads /published/<book> from Firestore over plain HTTPS (the rules make that path readable;
it holds only what is already public on the website). Applies exactly what the app itself
would: new notes are added, edited notes updated when the edit is newer, deleted notes
removed. Nothing else in the file is touched. --also unions in notes from another copy of
the file (used on the Mac so a publish from there can never drop notes the website already
folded in). Prints a one-line summary; exit 0 = ok, 2 = could not reach Firestore.
"""
import sys, json, io, os, re, urllib.request

PROJECT = "nii-okai-bible-commentary"
URL = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/published?pageSize=300" % PROJECT

def unwrap(v):
    """Firestore REST typed value -> plain Python."""
    if "stringValue" in v: return v["stringValue"]
    if "integerValue" in v: return int(v["integerValue"])
    if "doubleValue" in v: return v["doubleValue"]
    if "booleanValue" in v: return v["booleanValue"]
    if "nullValue" in v: return None
    if "mapValue" in v: return {k: unwrap(x) for k, x in (v["mapValue"].get("fields") or {}).items()}
    if "arrayValue" in v: return [unwrap(x) for x in (v["arrayValue"].get("values") or [])]
    if "timestampValue" in v: return v["timestampValue"]
    return None

def fetch_published(from_json=None):
    if from_json:
        raw = json.load(open(from_json, encoding="utf-8"))
    else:
        req = urllib.request.Request(URL, headers={"User-Agent": "nii-okai-journal/1.0"})
        raw = json.load(urllib.request.urlopen(req, timeout=30))
    out = {}
    for d in raw.get("documents", []):
        book = d["name"].rsplit("/", 1)[-1]
        f = {k: unwrap(v) for k, v in (d.get("fields") or {}).items()}
        out[book] = {"n": f.get("n") or {}, "x": f.get("x") or {}}
    return out

def load_seed(path):
    raw = io.open(path, encoding="utf-8").read()
    i = raw.index("{")
    return raw[:i], json.loads(raw[i:].rstrip().rstrip(";"))

def index(seed):
    ix = {}
    for b, chs in seed.items():
        for ch, vs in chs.items():
            for v, arr in vs.items():
                for nt in arr:
                    if nt.get("id"): ix[nt["id"]] = (b, ch, v, nt)
    return ix

def stamp(nt): return str(nt.get("edited") or nt.get("date") or "")

def hist_union(a, b):
    """Join two lists of edit days ("<ISO time>|a" or "|e"): one entry per day, the later time wins. (10 Dec 2026)"""
    m = {}
    for x in list(a or []) + list(b or []):
        x = str(x or ""); t = x.split("|")[0]; k = t[:10]
        if len(k) < 10: continue
        if k not in m or t > m[k].split("|")[0]: m[k] = x
    return sorted(m.values())

def hist_join(nt, other):
    """Fold another copy's edit days into nt. Returns 1 when nt changed."""
    if not isinstance(other, list) or not other: return 0
    u = hist_union(nt.get("hist"), other)
    if u != (nt.get("hist") or []):
        nt["hist"] = u; return 1
    return 0

def remove(seed, b, ch, v, nid):
    arr = seed[b][ch][v]
    seed[b][ch][v] = [n for n in arr if n.get("id") != nid]
    if not seed[b][ch][v]:
        del seed[b][ch][v]
        if not seed[b][ch]: del seed[b][ch]
        if not seed[b]: del seed[b]

def drop_removed(path, seed, ix):
    """Step 3 — remove the ids listed in data/removed_ids.txt. Returns how many were removed."""
    dropped = 0
    rid_path = os.path.join(os.path.dirname(os.path.abspath(path)), "removed_ids.txt")
    if os.path.exists(rid_path):
        ids = set()
        for line in io.open(rid_path, encoding="utf-8"):
            line = line.split("#")[0].strip().strip('",[] ')
            if line: ids.add(line)
        for nid in ids:
            loc = ix.get(nid)
            if loc:
                b0, ch0, v0, nt = loc
                remove(seed, b0, ch0, v0, nid); del ix[nid]; dropped += 1
    return dropped

def main():
    args = sys.argv[1:]
    if not args: print(__doc__); sys.exit(1)
    path = args[0]; also = None; from_json = None
    if "--also" in args: also = args[args.index("--also") + 1]
    if "--from-json" in args: from_json = args[args.index("--from-json") + 1]

    head, seed = load_seed(path)
    ix = index(seed)
    added = updated = removed = unioned = hist = 0

    # 1. union with another copy of the file (Mac <-> website), by note id. Adds what is missing, and
    #    when both copies hold the same note with different words, the one edited LATER wins — the same
    #    rule the app and step 2 use. Without this, a publish from a machine that cannot reach the
    #    account (Claude's side of the Mac) put back an older copy of a note Nii Okai had since edited
    #    in the app. (27 Oct 2026)
    newer = 0
    if also and os.path.exists(also):
        try:
            _, other = load_seed(also)
            for b, ch, v, nt in index(other).values():
                if nt["id"] not in ix:
                    seed.setdefault(b, {}).setdefault(ch, {}).setdefault(v, []).append(nt)
                    ix[nt["id"]] = (b, ch, v, nt); unioned += 1
                else:
                    mine = ix[nt["id"]][3]
                    if nt.get("text") != mine.get("text") and nt.get("edited") and str(nt["edited"]) > stamp(mine):
                        mine["text"] = nt["text"]; mine["edited"] = nt["edited"]; newer += 1
                    hist += hist_join(mine, nt.get("hist"))
        except Exception as e:
            print("warning: could not read %s (%s)" % (also, e))

    # 2. what the app synced to the account
    try:
        pub = fetch_published(from_json)
    except Exception as e:
        # Keep what step 1 found even when the account cannot be reached - otherwise a publish
        # from a machine without that access would push a copy missing the website's notes.
        # (28 Sep 2026) Step 3 (notes deliberately taken out) runs here too, so those do not come
        # back with every publish from Claude's side (27 Oct 2026).
        dropped = drop_removed(path, seed, ix)
        if unioned or newer or dropped or hist:
            tmp = path + ".tmp"
            io.open(tmp, "w", encoding="utf-8").write(head + json.dumps(seed, ensure_ascii=False, separators=(",", ":")) + ";")
            os.replace(tmp, path)
        print("could not reach Firestore (%s) - from the other copy: %d added, %d newer edits; %d taken-out note(s) dropped" % (e, unioned, newer, dropped))
        sys.exit(2)

    for b, doc in pub.items():
        n, x = doc["n"], doc["x"]
        for nid, r in n.items():
            if not isinstance(r, dict) or not r.get("t"): continue
            if nid in x and str(x[nid]) > str(r.get("e") or r.get("d") or ""): continue   # deleted after it was written
            loc = ix.get(nid)
            if loc:
                b0, ch0, v0, nt = loc
                if str(r.get("e") or "") > stamp(nt) and nt.get("text") != r["t"]:
                    nt["text"] = r["t"]; nt["edited"] = r["e"]; updated += 1
                hist += hist_join(nt, r.get("h"))
            else:
                nt = {"id": nid, "text": r["t"], "date": r.get("d") or "", "src": r.get("s") or "user"}
                if r.get("e"): nt["edited"] = r["e"]
                if isinstance(r.get("h"), list) and r["h"]: nt["hist"] = hist_union(None, r["h"])
                seed.setdefault(b, {}).setdefault(str(r.get("c")), {}).setdefault(str(r.get("v")), []).append(nt)
                ix[nid] = (b, str(r.get("c")), str(r.get("v")), nt); added += 1
        for nid, ts in x.items():
            loc = ix.get(nid)
            if not loc: continue
            b0, ch0, v0, nt = loc
            if nt.get("edited") and str(nt["edited"]) > str(ts): continue      # edited after the delete: keep
            remove(seed, b0, ch0, v0, nid); del ix[nid]; removed += 1

    # 3. notes deliberately taken out (duplicates, or a note moved to its right verse).
    #    The union in step 1 and the account in step 2 will both keep re-adding a note that is
    #    simply missing from this file — that is the safety net working as designed. This list is
    #    the only way to say "no, this one really is meant to be gone". One note id per line, or a
    #    JSON list; anything after a # is a comment. File: data/removed_ids.txt beside the journal.
    dropped = drop_removed(path, seed, ix)

    if added or updated or removed or unioned or newer or dropped or hist:
        tmp = path + ".tmp"
        io.open(tmp, "w", encoding="utf-8").write(head + json.dumps(seed, ensure_ascii=False, separators=(",", ":")) + ";")
        os.replace(tmp, path)
    total = sum(len(a) for chs in seed.values() for vs in chs.values() for a in vs.values())
    print("notes: added=%d updated=%d removed=%d unioned=%d newer=%d dropped=%d total=%d" % (added, updated, removed, unioned, newer, dropped, total))

if __name__ == "__main__":
    main()
