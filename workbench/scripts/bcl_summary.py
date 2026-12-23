#!/usr/bin/env python3
"""Summary of a bcl-convert run, from its Reports/ folder: reads per sample, what stayed undetermined, and whether the
top unknown barcodes are a sample's index the wrong way round. Printed for the job's log, saved as JSON for its page.

    python3 bcl_summary.py <Reports> [--json file] [--test]

The indexes in Demultiplex_Stats.csv and Top_Unknown_Barcodes.csv are both as the instrument read them, so they are
compared directly. Standard library only (Python 3.6+: it runs on the server that converted).
"""

import argparse
import csv
import json
import os
import sys

UNDETERMINED_HIGH = 0.25  # of all reads: a warning
SAMPLE_LOW = 0.05         # of the average sample
UNKNOWN_MIN = 0.01        # of a lane's reads: barcodes worth explaining


def revcomp(s):
    return "".join({"A": "T", "C": "G", "G": "C", "T": "A"}.get(c, "N") for c in reversed(s))


def table(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def number(row, *names):
    for n in names:
        try:
            return int(float(row[n]))
        except (KeyError, TypeError, ValueError):
            continue
    return 0


def shifted(expected, seen):
    """expected read one or two cycles early or late (at least 6 bases in common)."""
    return any(len(expected) - k >= 6 and (seen[k:len(expected)] == expected[:len(expected) - k] or seen[:len(expected) - k] == expected[k:]) for k in (1, 2))


def explain(want7, want5, seen7, seen5):
    """How an unknown barcode relates to an expected index pair, or ""."""
    if (want7, want5) == (seen7, seen5):
        return ""
    if want5 and seen5:
        if seen7 == want7 and seen5 == revcomp(want5):
            return "with i5 reverse-complemented"
        if seen7 == revcomp(want7) and seen5 == want5:
            return "with i7 reverse-complemented"
        if seen7 == revcomp(want7) and seen5 == revcomp(want5):
            return "with both indexes reverse-complemented"
        if len(want7) == len(want5) and seen7 == want5 and seen5 == want7:
            return "with i7 and i5 swapped"
        if len(want7) == len(want5) and seen7 in (want5, revcomp(want5)) and seen5 in (want7, revcomp(want7)):
            return "with i7 and i5 swapped and reverse-complemented"
        if seen7 == want7 and shifted(want5, seen5):
            return "with i5 read one or two bases off"
        if seen5 == want5 and shifted(want7, seen7):
            return "with i7 read one or two bases off"
        return ""
    if want7 and not want5:
        if seen7 == revcomp(want7):
            return "with i7 reverse-complemented"
        if shifted(want7, seen7):
            return "with i7 read one or two bases off"
    return ""


def pair(text):
    a, _, b = (text or "").replace("+", "-").partition("-")
    return a.strip().upper(), b.strip().upper()


def summarise(reports):
    rows = table(os.path.join(reports, "Demultiplex_Stats.csv"))
    samples, lanes, indexes = {}, {}, {}
    for r in rows:
        sid, lane, n = (r.get("SampleID") or r.get("Sample_ID") or "").strip(), (r.get("Lane") or "").strip(), number(r, "# Reads")
        info = lanes.setdefault(lane, {"lane": lane, "reads": 0, "undetermined": 0})
        info["reads"] += n
        if sid.lower() == "undetermined":
            info["undetermined"] += n
            continue
        s = samples.setdefault(sid, {"id": sid, "reads": 0, "perfect": 0, "indexes": []})
        s["reads"] += n
        s["perfect"] += number(r, "# Perfect Index Reads")
        i7, i5 = pair(r.get("Index"))
        text = i7 + ("+" + i5 if i5 else "")
        if text and text not in s["indexes"]:
            s["indexes"].append(text)
        indexes.setdefault((sid, i7, i5), {}).setdefault(lane, 0)
        indexes[(sid, i7, i5)][lane] += n
    total = sum(x["reads"] for x in lanes.values())
    undetermined = sum(x["undetermined"] for x in lanes.values())
    for s in samples.values():
        s["share"] = s["reads"] / total if total else 0
        s["perfect"] = s["perfect"] / s["reads"] if s["reads"] else 0
    unknown = {}
    path = os.path.join(reports, "Top_Unknown_Barcodes.csv")
    for r in table(path) if os.path.isfile(path) else []:
        key = ((r.get("index") or "").strip().upper(), (r.get("index2") or "").strip().upper())
        unknown.setdefault(key, {})
        lane = (r.get("Lane") or "").strip()
        unknown[key][lane] = unknown[key].get(lane, 0) + number(r, "# Reads")
    top = sorted(({"index": k[0], "index2": k[1], "reads": sum(v.values()), "share": sum(v.values()) / total if total else 0}
                  for k, v in unknown.items()), key=lambda x: -x["reads"])
    warnings, hints = [], []
    # a sample's index that got (almost) nothing where an unknown barcode got a lot
    explained = {}
    for (sid, i7, i5), got in indexes.items():
        for (u7, u5), seen in unknown.items():
            n = sum(seen.get(lane, 0) for lane in got)
            reads = sum(lanes[lane]["reads"] for lane in got)
            if n < UNKNOWN_MIN * reads or sum(got.values()) > 0.1 * n:
                continue
            how = explain(i7, i5, u7, u5)
            if how:
                e = explained.setdefault(how, {"reads": 0, "samples": [], "example": (u7 + ("+" + u5 if u5 else ""), i7 + ("+" + i5 if i5 else ""), sid)})
                e["reads"] += n
                if sid not in e["samples"]:
                    e["samples"].append(sid)
    advice = {"with i5 reverse-complemented": "The i5 sequences have the wrong orientation: change \"i5 orientation\" on the BCL to FASTQ page and convert again.",
              "with i7 and i5 swapped": "The i7 and i5 columns are exchanged: swap them and convert again."}
    for how, e in sorted(explained.items(), key=lambda x: -x[1]["reads"]):
        hints.append("The top unknown barcodes are the index of {} {} ({} of the reads; e.g. {} was read, {} expected for {}). {}".format(
            ", ".join(e["samples"][:6]) + (" and {} more".format(len(e["samples"]) - 6) if len(e["samples"]) > 6 else ""), how,
            percent(e["reads"] / total if total else 0), e["example"][0], e["example"][1], e["example"][2],
            advice.get(how, "Check these sequences in the sample table.")))
    empty = [s["id"] for s in samples.values() if not s["reads"]]
    if empty:
        warnings.append("{} without a single read: {}".format("One sample is" if len(empty) == 1 else "{} samples are".format(len(empty)), ", ".join(empty[:12])))
    mean = (total - undetermined) / len(samples) if samples else 0
    low = [s["id"] for s in samples.values() if s["reads"] and len(samples) > 1 and s["reads"] < SAMPLE_LOW * mean]
    if low:
        warnings.append("Very few reads (below {} of the average sample): {}".format(percent(SAMPLE_LOW), ", ".join(low[:12])))
    if not total:
        warnings.append("No reads at all: is the run complete?")
    elif undetermined > UNDETERMINED_HIGH * total:
        warnings.append("{} of the reads belong to no sample (undetermined)".format(percent(undetermined / total)))
    return {"total": total, "undetermined": undetermined, "undetermined_share": undetermined / total if total else 0,
            "samples": list(samples.values()), "lanes": sorted(lanes.values(), key=lambda x: x["lane"].zfill(3)), "unknown": top[:15],
            "warnings": warnings, "hints": hints}


def percent(x):
    return "{:.1f}%".format(100 * x)


def show(s, test):
    out = ["", "Summary{} (read pairs, or reads of a single-end run)".format(" of one tile" if test else "")]
    width = max([len(x["id"]) for x in s["samples"]] + [12])
    out.append("  {}  {:>15}  {:>7}  {:>13}".format("Sample".ljust(width), "Reads", "Share", "Perfect index"))
    for x in s["samples"]:
        out.append("  {}  {:>15,}  {:>7}  {:>13}".format(x["id"].ljust(width), x["reads"], percent(x["share"]), percent(x["perfect"])))
    out.append("  {}  {:>15,}  {:>7}".format("Undetermined".ljust(width), s["undetermined"], percent(s["undetermined_share"])))
    if len(s["lanes"]) > 1:
        out.append("  Undetermined per lane: " + ", ".join("{}: {}".format(x["lane"], percent(x["undetermined"] / x["reads"] if x["reads"] else 0)) for x in s["lanes"]))
    top = [u for u in s["unknown"][:5] if u["reads"]]
    if top:
        out.append("  Top unknown barcodes (as read): " + ", ".join("{} {}".format(u["index"] + ("+" + u["index2"] if u["index2"] else ""), percent(u["share"])) for u in top))
    out += ["WARNING: " + w for w in s["warnings"] + s["hints"]]
    done = "{} sample{}, {} of the reads assigned".format(len(s["samples"]), "" if len(s["samples"]) == 1 else "s", percent(1 - s["undetermined_share"] if s["total"] else 0))
    out += ["", "##WB step {}: {}{}".format("Test finished" if test else "Finished", done, "; see the warnings" if s["warnings"] or s["hints"] else "")]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Summary of bcl-convert's Reports folder")
    ap.add_argument("reports")
    ap.add_argument("--json")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    s = summarise(a.reports)
    s["test"] = a.test
    if a.json:
        with open(a.json, "w") as f:
            json.dump(s, f)
    print(show(s, a.test))


if __name__ == "__main__":
    sys.exit(main())
