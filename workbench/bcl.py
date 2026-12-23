"""BCL to FASTQ: reading Illumina run folders and sample sheets, and the job script that runs Illumina bcl-convert.

inspect(target, folder)      what a folder holds, read on the chosen server in the person's account (COLLECTOR): a run
                             with BCL files, several runs to choose from, a delivery that is already FASTQ, or neither;
                             with the sample sheets found in the run folder and beside it.
parse_sheet(text)            rows and settings of a sample sheet: v1 ([Data]), v2 ([BCLConvert_Data]), Cell Ranger's
                             simple CSV (Lane,Sample,Index with SI- names), or cells pasted from a spreadsheet.
build(params, tables)        checks the sample table against the run and writes the v2 sheet for bcl-convert.
script(params, tables)       the job (one tile for a test, or everything); check(target, params, tables) what must hold on
                             the server that runs it, including bcl-convert's own validation of the sheet.
index_tables(cellranger)     10x's index names (SI-TT-A1 ...) from the installed Cell Ranger, read, never copied here.
contents(entries)            what a download's listing holds (FASTQ, BCL runs), for the download page.

i5 orientation, bcl-convert 4.4.6 (tested 2026-12-22 with --first-tile-only on a NextSeq 550 run, library SI-TT-H4,
i5 forward TGCCACACAG, i5 as that instrument reads it CTGTGTGGCA, the index read's RunInfo attribute edited):

  IsReverseComplement   index2 = TGCCACACAG   index2 = CTGTGTGGCA   8 of 10 i5 bases (OverrideCycles)
  absent (NextSeq 550)       0 reads           149,184 (31.4 %)     I8N2 matches the first 8 cycles
  "N"                        0 reads           149,184 (31.4 %)     (as absent)
  "Y"                  149,184 (31.4 %)             0 reads         N2I8 matches the first 8 cycles

(31.1 % is this library's share of the whole run in the earlier `cellranger mkfastq` result.) So only with "Y" does
bcl-convert reverse-complement index2 itself and read this read's OverrideCycles from its end; otherwise index2 is
compared with the cycles as they were read. v1 and v2 sheets behave the same. The rule here: the forward sequence for
"Y" and for instruments that read i5 forward; the reverse complement for instruments that read it reversed and do not
say so in RunInfo.xml (NextSeq 500/550, HiSeq 3000/4000/X, MiniSeq, iSeq, NovaSeq 6000 with v1.5 reagents). Only
sequences whose orientation is known (SI- names, listed forward by 10x) are turned automatically; typed or loaded
sequences are written as given unless the person asks for their reverse complement.
Reports/ (Demultiplex_Stats.csv, Top_Unknown_Barcodes.csv) and the I2 files show the indexes as they were read. Cell Ranger
ATAC and ARC 2.2 take R1 / R2 / I2 (as here) or R1 / R3 / R2 (mkfastq), with the barcodes in either orientation.

Standard library only (Python 3.8+). Every value from the page reaches a script through shlex.quote.
"""

import ast
import csv
import io
import json
import os
import re
import shlex
import shutil
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SUMMARY = APP_DIR / "scripts" / "bcl_summary.py"
q = shlex.quote
SHEET_MAX = 1024 * 1024
ROWS_MAX = 2000
FASTQ_PER_BCL = 1.75
TEST_PREFIX = "one-tile-test-"
FASTQ = re.compile(r"\.f(?:ast)?q(?:\.gz)?$", re.I)


# ---------------------------------------------------------------------- the run folder

# Runs on the server with python3 (standard input), in the person's account; prints JSON. It only lists and reads.
COLLECTOR = r'''
import json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
XML_MAX, SHEET_MAX = 8 * 2**20, 2**20
SKIP = {"Data", "InterOp", "Thumbnail_Images", "Images", "InstrumentAnalyticsLogs", "Logs", "RTALogs", "Config", "Recipe"}
TEMP = re.compile(r"\.(part|partial|tmp|temp|filepart|crdownload|aria2|lftp-pget-status)$|^\.nfs|^\..*\.[A-Za-z0-9]{6}$", re.I)
start = time.time()

def names(folder):
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []

def text(path, limit):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as f:
            data = f.read(limit + 1)
    except OSError:
        return None
    return data.decode("utf-8-sig", "replace") if len(data) <= limit else None

def is_run(folder):
    return os.path.isfile(os.path.join(folder, "RunInfo.xml"))

def base_calls(folder):
    return os.path.join(folder, "Data", "Intensities", "BaseCalls")

def looks_like_sheet(t):
    if t is None or "\0" in t:
        return False
    if re.search(r"^\s*\[(?:BCLConvert_)?Data\]", t, re.M | re.I):
        return True
    first = next((l for l in t.splitlines() if l.strip()), "").lower().replace('"', "")
    cells = [c.strip() for c in re.split(r"[,\t;]", first)]
    return "index" in cells and bool({"sample", "sample_id", "sampleid"} & set(cells))

def sheets(folder, where):
    out = []
    for n in names(folder)[:2000]:
        if not re.search(r"\.(csv|tsv|txt)$", n, re.I) or len(out) >= 20:
            continue
        p = os.path.join(folder, n)
        t = text(p, SHEET_MAX)
        if looks_like_sheet(t):
            out.append({"path": p, "name": n, "where": where, "text": t})
    return out

def fastqs(folder, depth=4, limit=50000):
    found, size, total = {}, 0, 0
    base = folder.rstrip("/").count("/")
    for d, dirs, files in os.walk(folder):
        if time.time() - start > 40 or total >= limit:
            break
        level = d.rstrip("/").count("/") - base
        dirs[:] = [] if level >= depth else sorted(x for x in dirs if not x.startswith(".") and not (level == 0 and x in SKIP))
        for f in files:
            if re.search(r"\.f(ast)?q(\.gz)?$", f, re.I):
                found[d] = found.get(d, 0) + 1
                total += 1
    return {"count": total, "folders": [{"path": k, "count": v} for k, v in sorted(found.items(), key=lambda x: -x[1])[:20]]}

def describe(folder):
    calls = base_calls(folder)
    out = {"path": folder, "run_info": text(os.path.join(folder, "RunInfo.xml"), XML_MAX), "run_parameters": None,
           "copy_complete": os.path.exists(os.path.join(folder, "CopyComplete.txt")),
           "rta_complete": any(os.path.exists(os.path.join(folder, n)) for n in ("RTAComplete.txt", "RTAComplete.xml", "RTAExited.txt")),
           "base_calls": os.path.isdir(calls), "readable": os.access(folder, os.R_OK | os.X_OK), "lanes": {}, "temp": [], "empty": [],
           "bytes": 0, "sized": True, "newest": 0, "formats": []}
    for n in ("RunParameters.xml", "runParameters.xml"):
        out["run_parameters"] = out["run_parameters"] or text(os.path.join(folder, n), XML_MAX)
    if not out["base_calls"]:
        return out
    formats, todo = set(), []
    for lane in names(calls):
        m = re.match(r"^L(\d{3})$", lane)
        if not m:
            continue
        folder_ = os.path.join(calls, lane)
        cycles, kids = set(), names(folder_)
        todo.append(folder_)
        for k in kids:
            c = re.match(r"^C(\d+)\.1$", k) or re.match(r"^(\d{4})\.bcl(\.bgzf|\.gz)?$", k)
            if c:
                cycles.add(int(c.group(1)))
                if k.startswith("C"):
                    todo.append(os.path.join(folder_, k))
        out["lanes"][str(int(m.group(1)))] = len(cycles)
    def measure(d):
        if time.time() - start > 20:
            return None
        rows = []
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_file():
                        s = e.stat()
                        rows.append((e.name, s.st_size, max(s.st_mtime, s.st_ctime)))
        except OSError:
            pass
        return d, rows
    with ThreadPoolExecutor(16) as pool:
        for result in pool.map(measure, todo):
            if result is None:
                out["sized"] = False
                continue
            for n, s, t in result[1]:
                out["bytes"] += s
                out["newest"] = max(out["newest"], t)
                ext = re.search(r"\.(cbcl|bcl(?:\.bgzf|\.gz)?)$", n)
                if ext:
                    formats.add(ext.group(1))
                    if s == 0 and len(out["empty"]) < 5:
                        out["empty"].append(os.path.join(result[0], n))
                if TEMP.search(n) and len(out["temp"]) < 5:
                    out["temp"].append(os.path.join(result[0], n))
    out["formats"] = sorted(formats)
    out["now"] = time.time()
    return out

folder = sys.argv[1]
result = {"folder": folder}
if not os.path.isdir(folder):
    result["state"] = "file" if os.path.exists(folder) else "missing"
elif not os.access(folder, os.R_OK | os.X_OK):
    result["state"] = "noaccess"
else:
    run = folder if is_run(folder) else None
    if run is None:
        below = [os.path.join(folder, n) for n in names(folder)[:3000] if not n.startswith(".")]
        runs = [d for d in below if is_run(d)]
        # RunInfo.xml copies in Reports/ of earlier conversions are not runs
        runs = [d for d in runs if os.path.isdir(base_calls(d)) or os.path.basename(d) not in ("Reports", "Stats")]
        if len(runs) == 1:
            run = runs[0]
        elif runs:
            result["state"] = "choose"
            result["runs"] = [{"path": r, "name": os.path.basename(r), "bcl": os.path.isdir(base_calls(r))} for r in runs[:200]]
    if run:
        result.update(state="run", run=describe(run))
        beside = os.path.dirname(run.rstrip("/")) or "/"
        result["sheets"] = sheets(run, "in the run folder") + sheets(beside, "beside the run folder")
        result["fastq"] = fastqs(run)
    elif "state" not in result:
        result.update(state="none", fastq=fastqs(folder))
print(json.dumps(result))
'''


def inspect(target, folder):
    """What `folder` holds, as the target's account sees it (the permissions of that account decide, as for scan())."""
    folder = (folder or "").strip()
    if not folder.startswith("/") or "\0" in folder or "\n" in folder:
        raise ValueError("Give the run folder's full path")
    folder = os.path.normpath(folder)
    code, out, err = target.run("timeout 100 python3 - {}".format(q(folder)), input=COLLECTOR.encode(), timeout=120)
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise ValueError("The folder could not be read on {}: {}".format(target.server["name"], (err or out).strip()[-300:] or "exit {}".format(code)))
    return describe_folder(data, target.describe())


def describe_folder(data, who="the account"):
    """The page's view of what COLLECTOR found."""
    folder, state = data["folder"], data["state"]
    if state in ("missing", "file"):
        raise FileNotFoundError("{} {}".format(folder, "is a file: give the run folder" if state == "file" else "does not exist on this server"))
    if state == "noaccess":
        raise PermissionError("{} cannot read {}".format(who, folder))
    fastq = data.get("fastq") or {"count": 0, "folders": []}
    out = {"folder": folder, "kind": "none", "fastq": fastq, "run": None, "runs": data.get("runs") or [], "sheets": [], "message": ""}
    if state == "choose":
        out.update(kind="choose", message="{} runs are in this folder: choose one".format(len(out["runs"])))
        return out
    where = ""
    if fastq["count"]:
        top = fastq["folders"][0]["path"]
        base = (data.get("run") or {}).get("path") or folder
        rel = os.path.relpath(top, base)
        where = "{} files in {}".format(fastq["count"], "this folder" if rel == "." else rel + "/") if len(fastq["folders"]) == 1 else \
            "{} files, most in {}".format(fastq["count"], "this folder" if rel == "." else rel + "/")
        # the folder to scan for samples: the one holding them, or this one when there are several
        out["fastq_folder"] = top if len(fastq["folders"]) == 1 else base
    if state == "none":
        out.update(kind="fastq" if fastq["count"] else "none", message=(
            "This folder is already FASTQ ({}); there are no BCL files to convert.".format(where) if fastq["count"] else
            "No Illumina run was found: neither this folder nor one directly below it has a RunInfo.xml."))
        return out
    raw = data["run"]
    if not raw["base_calls"]:
        if fastq["count"]:
            out.update(kind="fastq", message="This delivery is already FASTQ ({}); there are no BCL files to convert.".format(where))
        else:
            out.update(kind="none", message="{} has a RunInfo.xml but no Data/Intensities/BaseCalls: the BCL files were not delivered or "
                                            "not copied.".format(raw["path"]))
        return out
    run = parse_run(raw)
    if fastq["count"]:
        run["warnings"].append("The run folder also holds FASTQ files ({}): it may have been converted already.".format(where))
    sheets = []
    for s in data.get("sheets") or []:
        try:
            parsed = parse_sheet(s["text"])
        except ValueError:
            continue
        sheets.append(dict(s, format=parsed["format"], rows=len(parsed["rows"])))
    out.update(kind="bcl", run=run, sheets=sheets)
    return out


PLATFORMS = [  # instrument id -> platform, and how it reads i5 when RunInfo.xml does not say (IsReverseComplement absent)
    (r"LH\d", "NovaSeq X", "reverse"), (r"VH\d", "NextSeq 1000/2000", "reverse"), (r"SH\d", "MiSeq i100", "reverse"),
    (r"N[BS]\d", "NextSeq 500/550", "reverse"), (r"MN\d", "MiniSeq", "reverse"), (r"FS\d", "iSeq 100", "reverse"),
    (r"A\d{4,}", "NovaSeq 6000", "unknown"), (r"M\d{4,}", "MiSeq", "forward"), (r"[JK]\d{4,}", "HiSeq 3000/4000", "reverse"),
    (r"(?:ST-)?E\d{4,}", "HiSeq X", "reverse"), (r"D\d{4,}", "HiSeq 2500", "forward"), (r"(?:SN|HWI-ST|7001)\w*", "HiSeq 2000/2500", "forward")]
APPLICATIONS = [("NovaSeqX", 0), ("NovaSeq X", 0), ("NextSeq 1000", 1), ("NextSeq 2000", 1), ("NextSeq1000", 1), ("NextSeq2000", 1), ("MiSeqi100", 2),
                ("NextSeq", 3), ("MiniSeq", 4), ("iSeq", 5), ("NovaSeq", 6), ("MiSeq", 7), ("HiSeq X", 9)]


def parse_xml(text):
    """The root of a small XML document from someone else's folder: no DTD, so no entities to expand or fetch."""
    if not text:
        raise ValueError("empty or larger than expected")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("it has a document type declaration, which run files never have")
    try:
        # a str, so that no declared encoding can hide such a declaration
        return ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1))
    except ET.ParseError as error:
        raise ValueError(str(error))


def tag(element, name):
    hit = next((e for e in element.iter() if e.tag.rsplit("}", 1)[-1] == name), None)
    return (hit.text or "").strip() if hit is not None else ""


def parse_run(raw):
    """RunInfo.xml, RunParameters.xml and the state of the copy: what the page shows and the sheet needs."""
    try:
        root = parse_xml(raw.get("run_info"))
    except ValueError as error:
        raise ValueError("{}/RunInfo.xml cannot be read: {}".format(raw["path"], error))
    run = next((e for e in root.iter() if e.tag == "Run"), root)
    reads = []
    for e in run.iter("Read"):
        cycles = e.get("NumCycles") or ""
        if not re.fullmatch(r"\d{1,4}", cycles):
            raise ValueError("RunInfo.xml: a read without its number of cycles")
        reads.append({"cycles": int(cycles), "index": (e.get("IsIndexedRead") or "N").upper() == "Y",
                      "rc": {"Y": True, "N": False}.get((e.get("IsReverseComplement") or "").upper())})
    layout = next(iter(run.iter("FlowcellLayout")), None)
    lanes = int(layout.get("LaneCount") or 0) if layout is not None and (layout.get("LaneCount") or "").isdigit() else 0
    if not reads or not 1 <= lanes <= 16:
        raise ValueError("RunInfo.xml does not describe its reads and lanes")
    parameters = None
    try:
        parameters = parse_xml(raw.get("run_parameters"))
    except ValueError:
        pass
    instrument = tag(run, "Instrument")
    application = " ".join(tag(parameters, n) for n in ("InstrumentType", "ApplicationName", "Application")) if parameters is not None else ""
    # the control software names the platform; the instrument's serial number when it does not
    chosen = next((PLATFORMS[i] for word, i in APPLICATIONS if word.lower() in application.lower()), None) or \
        next((p for p in PLATFORMS if re.match(p[0] + r"\w*$", instrument, re.I)), ("", "", "unknown"))
    i5 = i5_reading(reads, chosen[1], chosen[2], tag(parameters, "SbsConsumableVersion") if parameters is not None else "")
    date = tag(run, "Date")
    m = re.fullmatch(r"(\d\d)(\d\d)(\d\d)", date)
    date = "20{}-{}-{}".format(*m.groups()) if m else date[:10]
    warnings = copy_warnings(raw, reads, lanes)
    formats = raw.get("formats") or []
    return {"path": raw["path"], "id": run.get("Id") or os.path.basename(raw["path"]), "instrument": instrument, "platform": chosen[1],
            "date": date, "flowcell": tag(run, "Flowcell"), "lanes": lanes, "reads": reads,
            "structure": " · ".join("{}{}".format(r["cycles"], " (index)" if r["index"] else "") for r in reads), "i5": i5,
            "complete": not warnings, "warnings": warnings, "bytes": raw.get("bytes") or 0, "sized": bool(raw.get("sized")),
            "format": ", ".join(formats)}


def copy_warnings(raw, reads, lanes):
    """Signs of an unfinished copy of the run."""
    out, cycles = [], sum(r["cycles"] for r in reads)
    found = {int(k): v for k, v in (raw.get("lanes") or {}).items()}
    missing = [n for n in range(1, lanes + 1) if n not in found]
    if missing:
        out.append("Lane{} {} missing from Data/Intensities/BaseCalls.".format("s" if len(missing) > 1 else "", ", ".join(map(str, missing)) + (" are" if len(missing) > 1 else " is")))
    short = ["lane {}: {} of {}".format(n, found[n], cycles) for n in sorted(found) if found[n] < cycles]
    if short:
        out.append("Not all cycles are there ({}): the run or its copy is not finished.".format("; ".join(short[:8])))
    if not raw.get("copy_complete") and not raw.get("rta_complete"):
        out.append("Neither CopyComplete.txt nor RTAComplete.txt is in the folder: the run or its copy may not be finished.")
    if raw.get("temp"):
        out.append("Files of an unfinished transfer are in the folder (e.g. {}).".format(os.path.relpath(raw["temp"][0], raw["path"])))
    if raw.get("empty"):
        out.append("Empty BCL files (e.g. {}): the copy is damaged or not finished.".format(os.path.relpath(raw["empty"][0], raw["path"])))
    if raw.get("newest") and raw.get("now") and 0 <= raw["now"] - raw["newest"] < 600:
        out.append("BCL files changed in the last ten minutes: the copy may still be running.")
    return out


def i5_reading(reads, platform, workflow, consumables=""):
    """How index2 must be written for this run (the rule in the module's docstring): sheet "forward" or "reverse"
    (complement), sure, and end_first when bcl-convert reads this read's OverrideCycles from its end."""
    index = [r for r in reads if r["index"]]
    if len(index) < 2:
        return {"present": False, "sheet": "forward", "sure": True, "end_first": False, "note": ""}
    rc = index[1]["rc"]
    if rc is True:
        return {"present": True, "sheet": "forward", "sure": True, "end_first": True,
                "note": "RunInfo.xml marks this run's i5 as reverse complement: the sheet takes i5 in its forward orientation (as 10x and "
                        "Illumina list it), bcl-convert turns it."}
    if rc is False:
        return {"present": True, "sheet": "forward", "sure": True, "end_first": False,
                "note": "RunInfo.xml says this run reads i5 forward: the sheet takes i5 in its forward orientation."}
    if platform == "NovaSeq 6000" and workflow == "unknown":
        # <SbsConsumableVersion>: 1 for the v1.0 reagents (i5 read forward), 3 for v1.5 (reversed)
        workflow = {"1": "forward", "3": "reverse"}.get(consumables, "unknown")
        if workflow != "unknown":
            return {"present": True, "sheet": workflow, "sure": False, "end_first": False,
                    "note": "NovaSeq 6000 with {} reagents, which read i5 {}: the sheet is written that way. Test on one tile first.".format(
                        *(("v1.0", "forward") if workflow == "forward" else ("v1.5", "as its reverse complement")))}
    if workflow == "forward":
        return {"present": True, "sheet": "forward", "sure": True, "end_first": False,
                "note": "{} reads i5 forward: the sheet takes i5 in its forward orientation.".format(platform)}
    if workflow == "reverse":
        return {"present": True, "sheet": "reverse", "sure": True, "end_first": False,
                "note": "{} reads i5 as its reverse complement and bcl-convert compares it as read: the sheet needs the reverse complement "
                        "of the forward i5.".format(platform)}
    return {"present": True, "sheet": "reverse", "sure": False, "end_first": False,
            "note": "How this instrument reads i5 is not known (RunInfo.xml does not say): the reverse complement is assumed, as most "
                    "instruments read it. Test on one tile first."}


# ---------------------------------------------------------------------- 10x index names

_tables, _tables_lock = {}, threading.Lock()


def index_file(cellranger=""):
    """tenkit/sample_index.py of the installed Cell Ranger: of the given folder or program, else of `cellranger` on PATH."""
    given = [cellranger] if cellranger else [shutil.which("cellranger") or "/usr/local/bin/cellranger"]
    for path in given:
        real = Path(os.path.realpath(path))
        for base in (real, real.parent.parent, real.parent):
            f = base / "lib" / "python" / "tenkit" / "sample_index.py"
            if f.is_file():
                return f
        if real.name == "sample_index.py" and real.is_file():
            return real
    raise FileNotFoundError("The 10x index names (SI-…) are read from the installed Cell Ranger, which was not found{}: give the "
                            "sequences, or set the Cell Ranger folder in Admin → Workbench".format(" at " + cellranger if cellranger else ""))


def index_tables(cellranger=""):
    """{"SI-TT-A1": [i7, i5 forward], "SI-NA-A1": [four i7]} (kept until the file changes)."""
    f = index_file(cellranger)
    key = (str(f), f.stat().st_mtime_ns)
    with _tables_lock:
        if key not in _tables:
            _tables.clear()
            _tables[key] = parse_index_source(f.read_text(encoding="utf-8"))
        return _tables[key]


def parse_index_source(source):
    """The index tables in Cell Ranger's sample_index.py, read from its syntax tree and never executed: assignments of
    lists of sequences, and the two dictionaries that name them (single: four i7; dual: i7 and i5, workflow A)."""
    lists, maps = {}, {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if isinstance(node.value, ast.List):
            values = [e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if values and len(values) == len(node.value.elts) and all(re.fullmatch("[ACGT]+", v) for v in values):
                lists.update({t: values for t in targets})
        elif isinstance(node.value, ast.Dict):
            entries = {}
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str) and isinstance(v, ast.Name) and v.id in lists:
                    entries[k.value.upper()] = lists[v.id]
            maps.update({t: entries for t in targets})
    single, dual = maps.get("SAMPLE_INDEX_MAP") or {}, maps.get("SAMPLE_DUAL_INDEX_MAP") or {}
    if not single and not dual:
        raise ValueError("The index tables of the installed Cell Ranger could not be read (its sample_index.py has another form)")
    out = {k: {"i7": v, "i5": ""} for k, v in single.items()}
    out.update({k: {"i7": [v[0]], "i5": v[1]} for k, v in dual.items() if len(v) == 2})  # after: a dual name is never four i7
    return out


INDEX_NAME = re.compile(r"SI[-_][A-Z0-9]{1,4}[-_][A-Z0-9_-]{1,8}", re.I)


def index_name(text):
    """The normalised index name (SI-TT-A1), or "" for a sequence."""
    t = (text or "").strip().upper().replace("_", "-")
    return t if INDEX_NAME.fullmatch(t) else ""


# ---------------------------------------------------------------------- sample sheets

SETTINGS = {  # sheet setting -> the page's field
    "overridecycles": "override_cycles", "barcodemismatchesindex1": "mm1", "barcodemismatchesindex2": "mm2",
    "createfastqforindexreads": "index_fastq", "trimumi": "trim_umi", "adapterread1": "adapter1", "adapter": "adapter1",
    "adapterread2": "adapter2", "nolanesplitting": "no_lane_splitting"}
COLUMNS = {"lane": "lanes", "lanes": "lanes", "sample_id": "id", "sampleid": "id", "sample": "id", "index": "i7", "i7": "i7", "index1": "i7",
           "index2": "i5", "i5": "i5", "sample_project": "project", "project": "project", "i7_index_id": "i7name", "i5_index_id": "i5name",
           "sample_name": "name", "overridecycles": "oc"}


def cells(line, delimiter):
    return [c.strip() for c in next(csv.reader([line], delimiter=delimiter), [])]


def parse_sheet(text):
    """{format: v1|v2|cellranger|table|cells, rows: [{lanes, id, i7, i5, project}], settings, notes, preset}. "table":
    lines with a header; "cells": spreadsheet cells without one (rows then holds the cells' texts)."""
    text = (text or "").lstrip("﻿")
    if len(text) > SHEET_MAX:
        raise ValueError("The sheet is larger than 1 MB")
    if "\0" in text:
        raise ValueError("This is not a text file: save the sheet as CSV")
    lines = [line for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    if not any(line.strip() for line in lines):
        raise ValueError("The sheet is empty")
    sections, name = {}, None
    for line in lines:
        m = re.match(r"^\s*\"?\[([^\]]+)\]", line)
        if m:
            name = m.group(1).strip().lower()
            sections.setdefault(name, [])
        elif name is not None and line.strip(" ,;\t\""):
            sections[name].append(line)
    if sections:
        v2 = "bclconvert_data" in sections
        body = sections.get("bclconvert_data") or sections.get("data")
        if not body:
            raise ValueError("The sheet has no samples: neither [BCLConvert_Data] nor [Data] holds rows")
        delimiter = delimiter_of(body[0])
        rows, notes = table_rows([cells(line, delimiter) for line in body])
        settings, kept = {}, []
        for line in sections.get("bclconvert_settings" if v2 else "settings") or []:
            # name, value: the value of OverrideCycles has semicolons of its own
            m = re.match(r"^\s*\"?([^,;\t\"]+)\"?\s*[,;\t]\s*\"?(.*?)[\s,\"]*$", line)
            c = (m.group(1).strip(), m.group(2).strip()) if m else ("", "")
            field = SETTINGS.get(c[0].lower())
            if field and c[1]:
                settings[field] = c[1]
            elif c[0] and c[1] and c[0].lower() not in ("softwareversion", "fastqcompressionformat"):
                kept.append("{}={}".format(c[0], c[1]))
        if kept:
            notes.append("Settings not carried into this page: {}. Use the sheet as it is to keep them.".format(", ".join(kept[:8])))
        result = {"format": "v2" if v2 else "v1", "rows": rows, "settings": page_settings(settings), "notes": notes}
    else:
        lines = [line for line in lines if line.strip(" ,;\t")]
        delimiter = delimiter_of(lines[0])
        grid = [cells(line, delimiter) for line in lines]
        head = [COLUMNS.get(c.lower().replace(" ", "_")) for c in grid[0]]
        if "id" in head and "i7" in head:
            rows, notes = table_rows(grid)
            simple = {c.lower() for c in grid[0] if c} <= {"lane", "sample", "index"}
            result = {"format": "cellranger" if simple else "table", "rows": rows, "settings": {}, "notes": notes}
        else:
            if len(grid) > ROWS_MAX:
                raise ValueError("More than {} rows".format(ROWS_MAX))
            return {"format": "cells", "rows": grid, "settings": {}, "notes": [], "preset": ""}
    result["preset"] = guess_preset(result)
    return result


def delimiter_of(line):
    return max((",", "\t", ";"), key=line.count)


def table_rows(grid):
    head = [COLUMNS.get(c.lower().replace(" ", "_")) for c in grid[0]]
    if "id" not in head:
        raise ValueError("The sheet has no Sample_ID column")
    if len(grid) - 1 > ROWS_MAX:
        raise ValueError("More than {} samples".format(ROWS_MAX))
    rows, notes = [], []
    for line in grid[1:]:
        row = {"lanes": "", "id": "", "i7": "", "i5": "", "project": ""}
        extra = {}
        for key, value in zip(head, line):
            if key in row:
                row[key] = value
            elif key:
                extra[key] = value
        row["id"] = row["id"] or extra.get("name", "")
        if not row["i7"] and index_name(extra.get("i7name")):
            row["i7"] = extra["i7name"]
        row["lanes"] = "" if row["lanes"].lower() in ("*", "all") else row["lanes"]
        if extra.get("oc") and "per-row" not in "".join(notes):
            notes.append("The sheet has per-row OverrideCycles, which this page works out from the index lengths: compare, or use the sheet as it is.")
        if any(row.values()):
            rows.append(row)
    if not rows:
        raise ValueError("The sheet has no samples")
    return rows, notes


def yes(value):
    return str(value).strip().lower() in ("1", "true", "yes")


def page_settings(s):
    out = {k: v for k, v in s.items() if k in ("override_cycles", "adapter1", "adapter2")}
    for k in ("mm1", "mm2"):
        if str(s.get(k, "")) in ("0", "1", "2"):
            out[k] = int(s[k])
    for k in ("index_fastq", "trim_umi", "no_lane_splitting"):
        if k in s:
            out[k] = yes(s[k])
    return out


def guess_preset(sheet):
    """The library preset a sheet suggests: its 10x index names, or a UMI in the i5 read (10x ATAC's cell barcode)."""
    kinds = {index_name(r["i7"]).split("-")[1] for r in sheet["rows"] if index_name(r["i7"])}
    if kinds and kinds <= {"NA"}:
        return "10x_atac"
    if kinds:
        return "10x_gex"
    parts = (sheet["settings"].get("override_cycles") or "").upper().split(";")
    if len(parts) == 4 and re.fullmatch(r"U\d+", parts[2]):
        return "10x_multiome_atac" if parts[2] == "U24" else "10x_atac"
    return ""


# ---------------------------------------------------------------------- the sample table

PRESETS = ("standard", "10x_gex", "10x_atac", "10x_multiome_atac", "custom")
ATAC = ("10x_atac", "10x_multiome_atac")


def revcomp(seq):
    return seq[::-1].translate(str.maketrans("ACGT", "TGCA"))


def parse_lanes(text, count):
    """[lanes] of "1", "1-4", "1,3" or "1+3"; every lane for "", "*" or "all"."""
    t = str(text or "").strip().lower()
    if t in ("", "*", "all"):
        return list(range(1, count + 1))
    out = set()
    for part in re.split(r"[,;+\s]+", t.strip(",;+ ")):
        m = re.fullmatch(r"(\d{1,2})(?:-(\d{1,2}))?", part)
        if not m:
            raise ValueError("lane {!r}: use a number, 1-4, 1,3 or * for all".format(part))
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if not 1 <= a <= b <= count:
            raise ValueError("lane {}: the run has lanes 1 to {}".format(part, count))
        out.update(range(a, b + 1))
    return sorted(out)


def parse_cycles(text, reads):
    """OverrideCycles as [[(letter, cycles), ...] for each read], checked against the run."""
    parts = [p.strip() for p in (text or "").strip().strip(";").upper().split(";")]
    if len(parts) != len(reads):
        raise ValueError("OverrideCycles has {} reads, the run has {} ({})".format(len(parts), len(reads), " · ".join(str(r["cycles"]) for r in reads)))
    out = []
    for i, (part, read) in enumerate(zip(parts, reads)):
        if not re.fullmatch(r"(?:[YIUN]\d{1,4})+", part):
            raise ValueError("OverrideCycles, read {}: {!r} is not made of Y, I, U or N and numbers (e.g. {}{})".format(
                i + 1, part, "I" if read["index"] else "Y", read["cycles"]))
        segments = [(a, int(n)) for a, n in re.findall(r"([YIUN])(\d+)", part)]
        total = sum(n for _, n in segments)
        if total != read["cycles"]:
            raise ValueError("OverrideCycles, read {}: {} adds up to {} cycles, the run has {}".format(i + 1, part, total, read["cycles"]))
        if any(a == "I" for a, _ in segments) and not read["index"]:
            raise ValueError("OverrideCycles, read {}: I (index) in a read that is not an index read".format(i + 1))
        out.append(segments)
    return out


def index_reads(reads):
    hits = [i for i, r in enumerate(reads) if r["index"]]
    return (hits[0] if hits else None), (hits[1] if len(hits) > 1 else None)


def auto_cycles(run, len7, len5, preset):
    """OverrideCycles from the run's structure and the index lengths. A shorter index is at the start of its read; for
    an i5 that bcl-convert turns (end_first) the text is written from the read's end: N2I8."""
    a, b = index_reads(run["reads"])
    parts = []
    for i, r in enumerate(run["reads"]):
        n = r["cycles"]
        if not r["index"]:
            parts.append("Y{}".format(n))
        elif i == b and preset in ATAC:
            parts.append("U{}".format(n))  # the cell barcode, written to the I2 file
        elif i in (a, b):
            k = min(len7 if i == a else len5, n)
            rest = "N{}".format(n - k) if n > k else ""
            parts.append("N{}".format(n) if not k else (rest + "I{}".format(k) if i == b and run["i5"].get("end_first") else "I{}".format(k) + rest))
        else:
            parts.append("N{}".format(n))
    return ";".join(parts)


def clean_run(run):
    """The run's facts as the page sends them back (from inspect), with their types."""
    run = run or {}
    reads = [{"cycles": int(r["cycles"]), "index": bool(r.get("index")), "rc": r.get("rc")} for r in run.get("reads") or []]
    lanes = int(run.get("lanes") or 0)
    if not reads or len(reads) > 8 or not 1 <= lanes <= 16:
        raise ValueError("Read the run folder first")
    i5 = run.get("i5") or {}
    return {"path": os.path.normpath(str(run.get("path") or "")), "reads": reads, "lanes": lanes, "bytes": int(run.get("bytes") or 0),
            "i5": {"present": index_reads(reads)[1] is not None, "sheet": "reverse" if i5.get("sheet") == "reverse" else "forward",
                   "end_first": bool(i5.get("end_first")), "sure": i5.get("sure") is not False, "note": str(i5.get("note") or "")}}


def distance(a, b):
    return sum(x != y for x, y in zip(a, b))


def build(p, tables=None, tables_error=""):
    """Check the sample table and write the sheet. Returns {rows: [{indexes: [{i7, i5}], note, errors, warnings}],
    errors, warnings, override_cycles (as used), auto_cycles, sheet (None with errors), samples, lanes}."""
    run, s = clean_run(p.get("run")), p.get("settings") or {}
    preset = s.get("preset") if s.get("preset") in PRESETS else "custom"
    a, b = index_reads(run["reads"])
    cycles7 = run["reads"][a]["cycles"] if a is not None else 0
    cycles5 = run["reads"][b]["cycles"] if b is not None else 0
    errors, warnings, rows, entries = [], [], [], []
    given = p.get("rows") or []
    if len(given) > ROWS_MAX:
        raise ValueError("More than {} rows".format(ROWS_MAX))
    try:
        chosen = parse_lanes(s.get("lanes"), run["lanes"])
    except ValueError as error:
        errors.append("Lanes to convert: {}".format(error))
        chosen = list(range(1, run["lanes"] + 1))
    turn = s.get("i5") if s.get("i5") in ("auto", "typed", "all") else "auto"
    custom = None
    if (s.get("override_cycles") or "").strip():
        try:
            custom = parse_cycles(s["override_cycles"], run["reads"])
        except ValueError as error:
            errors.append(str(error))
    barcode5 = b is not None and ((custom and any(x == "U" for x, _ in custom[b])) or (not custom and preset in ATAC))
    for i, r in enumerate(given):
        row = {"indexes": [], "note": "", "errors": [], "warnings": []}
        rows.append(row)
        if r.get("include") is False:
            continue
        try:
            expand_row(r, row, run, turn, tables, tables_error, barcode5, cycles7, cycles5)
        except ValueError as error:
            row["errors"].append(str(error))
        project = (r.get("project") or "").strip()
        if project and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", project):
            row["errors"].append("project: letters, digits, - and _ only")
        try:
            lanes = [n for n in parse_lanes(r.get("lanes"), run["lanes"]) if n in chosen]
        except ValueError as error:
            row["errors"].append(str(error))
            lanes = []
        if not lanes and not row["errors"]:
            row["warnings"].append("not in the lanes to convert")
            continue
        for x in row["indexes"]:
            entries.append({"row": i, "id": (r.get("id") or "").strip(), "project": project, "lanes": lanes, "i7": x["i7"], "i5": x["i5"]})
    if not any(r.get("include") is not False for r in given):
        errors.append("Add at least one sample")
    elif not entries and not any(r["errors"] for r in rows):
        errors.append("No sample is in the lanes to convert")
    names = {}
    for e in entries:
        names.setdefault(e["id"].lower(), {}).setdefault(e["id"], e["row"])
    for same in names.values():
        for k, i in list(same.items())[1:]:
            rows[i]["errors"].append("the same sample ID in another case ({}): bcl-convert refuses it".format(next(iter(same))))
    mm = []
    for k in ("mm1", "mm2"):
        value = str(s.get(k) if s.get(k) not in (None, "") else 1)
        if value not in ("0", "1", "2"):
            errors.append("Mismatches allowed in index {}: 0, 1 or 2".format(k[-1]))
            value = "1"
        mm.append(int(value))
    collisions(entries, rows, mm)
    longest7, longest5 = max([len(e["i7"]) for e in entries] or [0]), max([len(e["i5"]) for e in entries] or [0])
    auto = auto_cycles(run, longest7, longest5, preset)
    used = ";".join("".join("{}{}".format(x, n) for x, n in read) for read in custom) if custom else auto
    per_row = False
    if custom:
        want7 = sum(n for x, n in custom[a] if x == "I") if a is not None else 0
        want5 = sum(n for x, n in custom[b] if x == "I") if b is not None else 0
        for e in entries:
            for name, have, want in (("i7", len(e["i7"]), want7), ("i5", len(e["i5"]), want5)):
                if have != want:
                    text = "{} has {} bases, OverrideCycles reads {}".format(name, have, want)
                    if text not in rows[e["row"]]["errors"]:
                        rows[e["row"]]["errors"].append(text)
    else:
        for e in entries:
            e["cycles"] = auto_cycles(run, len(e["i7"]), len(e["i5"]), preset)
        per_row = len({e["cycles"] for e in entries}) > 1
        if per_row:
            warnings.append("The indexes have different lengths: each sample gets its own OverrideCycles (the start of each index read is used).")
    if preset in ATAC and entries:
        if b is None:
            errors.append("10x ATAC libraries have the cell barcode in the second index read, which this run does not have")
        elif cycles5 < 16:
            warnings.append("The i5 read has {} cycles: 10x ATAC cell barcodes need 16 (24 for multiome ATAC). Is this an ATAC run?".format(cycles5))
        elif preset == "10x_multiome_atac" and cycles5 < 24:
            warnings.append("Multiome ATAC libraries are sequenced with 24 i5 cycles, this run has {}.".format(cycles5))
        if not s.get("index_fastq") or s.get("trim_umi"):
            errors.append("10x ATAC needs FASTQ files of the index reads and no UMI trimming: the I2 file holds the cell barcodes")
    elif entries and cycles5 >= 16 and not any(e["i5"] for e in entries) and not barcode5:
        warnings.append("The second index read ({} cycles) is not used: for 10x ATAC libraries, whose cell barcodes it holds, choose that preset.".format(cycles5))
    elif preset == "10x_gex" and cycles5 >= 16:
        warnings.append("The i5 read has {} cycles, as for 10x ATAC libraries: is the preset right?".format(cycles5))
    if run["i5"]["present"] and not run["i5"]["sure"] and any(e["i5"] for e in entries):
        warnings.append(run["i5"]["note"])
    adapters = {}
    for k in ("adapter1", "adapter2"):
        value = re.sub(r"\s", "", str(s.get(k) or "")).upper()
        if value and not re.fullmatch(r"[ACGT]+(?:\+[ACGT]+)*", value):
            errors.append("Adapter of read {}: A, C, G, T (several joined with +)".format(k[-1]))
        adapters[k] = value
    if any(adapters.values()) and preset.startswith("10x"):
        warnings.append("10x advises against trimming adapters before Cell Ranger.")
    bad = bool(errors) or any(r["errors"] for r in rows)
    result = {"rows": rows, "errors": errors, "warnings": warnings, "override_cycles": used, "auto_cycles": auto, "per_row": per_row,
              "samples": len({e["id"] for e in entries}), "lanes": sorted({n for e in entries for n in e["lanes"]}), "sheet": None}
    if not bad:
        result["sheet"] = write_sheet(entries, run, s, used, per_row, mm, adapters)
    return result


def expand_row(r, row, run, turn, tables, tables_error, barcode5, cycles7, cycles5):
    """The index sequences of one table row as the sheet needs them (row["indexes"]), or its errors."""
    sid = (r.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", sid):
        row["errors"].append("sample ID: letters, digits, - and _ only" + (" (e.g. {})".format(re.sub(r"[^A-Za-z0-9_-]+", "_", sid).strip("_")[:100])
                                                                            if re.search(r"[A-Za-z0-9]", sid) else ""))
    elif sid.lower() == "undetermined":
        row["errors"].append("bcl-convert keeps the name Undetermined for the reads of no sample")
    i7, i5 = re.sub(r"\s", "", r.get("i7") or "").upper(), re.sub(r"\s", "", r.get("i5") or "").upper()
    name = index_name(i7)
    if name:
        if tables is None:
            raise ValueError(tables_error or "10x index names cannot be looked up here: give the sequences")
        if name not in tables:
            raise ValueError("{} is not among the index names of the installed Cell Ranger".format(name))
        if i5 and index_name(i5) != name:
            raise ValueError("i5: leave it empty with an index name ({} says it)".format(name))
        sevens, i5, known = tables[name]["i7"], tables[name]["i5"], True
        row["note"] = name
    else:
        m = re.fullmatch(r"([ACGT]+)[+-]([ACGT]+)", i7)
        if m and not i5:
            i7, i5 = m.groups()
        for label, seq in (("i7", i7), ("i5", i5)):
            if seq and not re.fullmatch("[ACGT]+", seq):
                raise ValueError("{}: only A, C, G, T, or a 10x index name (SI-…)".format(label))
        sevens, known = [i7], False
    if i5:
        if not cycles5:
            row["warnings"].append("i5 is not used: the run has one index read")
            i5 = ""
        elif barcode5:
            if not name:
                raise ValueError("i5: the second index read is the cell barcode here, leave it empty")
            row["warnings"].append("{} is a dual index; the second index read is used as the cell barcode".format(name))
            i5 = ""
    if i5:
        turned = (known and run["i5"]["sheet"] == "reverse") != (turn == "all" or (turn == "typed" and not known))
        i5 = revcomp(i5) if turned else i5
        if turned:
            row["note"] = (row["note"] + ", " if row["note"] else "") + "i5 reverse-complemented"
    for label, length, cycles in (("i7", max(len(x) for x in sevens), cycles7), ("i5", len(i5), cycles5)):
        if length > cycles:
            row["errors"].append("{} has {} bases, the run's index read {} cycles".format(label, length, cycles))
        elif 0 < length < 6:
            row["warnings"].append("{} has only {} bases".format(label, length))
    if not i5 and not any(sevens) and (cycles7 or cycles5):
        row["warnings"].append("no index: every read of its lanes goes to this sample")
    row["indexes"] = [{"i7": x, "i5": i5} for x in sevens]


def collisions(entries, rows, mm):
    """Two indexes of one lane that the allowed mismatches cannot tell apart (bcl-convert's rule: in one of the index
    reads they must differ in more than twice the mismatches allowed there), also within one sample."""
    if not entries:
        return
    # indexes that differ in at most 2m bases share at least one of 2m + 1 pieces: only such pairs are compared
    keys = []
    for k, m in (("i7", mm[0]), ("i5", mm[1])):
        shortest, parts = min(len(e[k]) for e in entries), 2 * m + 1
        keys.append([(i, shortest * i // parts, shortest * (i + 1) // parts) for i in range(parts)])
    seen, found = {}, 0
    for j, y in enumerate(entries):
        lanes, near = set(y["lanes"]), set()
        for i, a, b in keys[0]:
            for n, c, d in keys[1]:
                bucket = seen.setdefault((i, y["i7"][a:b], n, y["i5"][c:d]), [])
                near.update(bucket)
                bucket.append(j)
        for x in (entries[i] for i in sorted(near)):
            d7, d5 = distance(x["i7"], y["i7"]), distance(x["i5"], y["i5"])
            if d7 > 2 * mm[0] or d5 > 2 * mm[1] or not lanes.intersection(x["lanes"]):
                continue  # (an index one of them lacks tells nothing: its distance is 0)
            lane = min(lanes.intersection(x["lanes"]))
            who = "{} (row {})".format(x["id"] or "a sample", x["row"] + 1) if x["row"] != y["row"] else "another index of this row"
            if not (x["i7"] or x["i5"]) or not (y["i7"] or y["i5"]):
                text = "{} is in lane {} too: a sample without an index must be alone in its lanes".format(who, lane)
            elif not d7 and not d5:
                text = "same index as {} in lane {}".format(who, lane)
            else:
                text = "too close to {} in lane {} with the mismatches allowed (i7 differs in {}{}): allow fewer".format(
                    who, lane, d7, ", i5 in {}".format(d5) if x["i5"] and y["i5"] else "")
            if len(rows[y["row"]]["errors"]) < 4:
                rows[y["row"]]["errors"].append(text)
            found += 1
            if found >= 200:
                return


def write_sheet(entries, run, s, used, per_row, mm, adapters):
    """The v2 sample sheet; every value was checked before."""
    a, b = index_reads(run["reads"])
    settings = [] if per_row else [("OverrideCycles", used)]
    with7, with5 = any(e["i7"] for e in entries), any(e["i5"] for e in entries)
    # a mismatch setting for an index that some samples do not have is refused: it then goes into the rows ("na")
    columns = []
    for key, value, all_have in (("BarcodeMismatchesIndex1", mm[0], all(e["i7"] for e in entries)), ("BarcodeMismatchesIndex2", mm[1], all(e["i5"] for e in entries))):
        if value != 1 and (with7 if key.endswith("1") else with5):
            (settings if all_have else columns).append((key, value))
    settings.append(("CreateFastqForIndexReads", 1 if s.get("index_fastq") else 0))
    if "U" in used:
        settings.append(("TrimUMI", 1 if s.get("trim_umi") else 0))
    settings += [(k, adapters[f]) for k, f in (("AdapterRead1", "adapter1"), ("AdapterRead2", "adapter2")) if adapters[f]]
    if s.get("no_lane_splitting"):
        settings.append(("NoLaneSplitting", "true"))
    all_lanes = all(len(e["lanes"]) == run["lanes"] for e in entries)
    projects = any(e["project"] for e in entries)
    head = ([] if all_lanes else ["Lane"]) + ["Sample_ID"] + (["index"] if a is not None else []) + (["index2"] if with5 else []) + \
        (["Sample_Project"] if projects else []) + (["OverrideCycles"] if per_row else []) + [k for k, _ in columns]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["[Header]"])
    w.writerow(["FileFormatVersion", 2])
    w.writerow([])
    w.writerow(["[BCLConvert_Settings]"])
    w.writerows(settings)
    w.writerow([])
    w.writerow(["[BCLConvert_Data]"])
    w.writerow(head)
    for e in entries:
        values = {"Sample_ID": e["id"], "index": e["i7"], "index2": e["i5"], "Sample_Project": e["project"], "OverrideCycles": e.get("cycles", "")}
        values.update({k: v if e["i7" if k.endswith("1") else "i5"] else "na" for k, v in columns})
        for lane in ([None] if all_lanes else e["lanes"]):
            w.writerow([lane if h == "Lane" else values[h] for h in head])
    return out.getvalue()


# ---------------------------------------------------------------------- the job

def thread_args(threads):
    """bcl-convert's thread options for about `threads` busy cores. Its three pools work at the same time and are per
    tile, so each gets a part; one tile in parallel for every 16 threads (a NovaSeq X tile needs about 15 GB).
    Measured on 12 NovaSeq X tiles, 16 threads asked: 1 tile, 8 + 8 + 4 threads: 11 cores on average (95 % of the time
    below 19); 16 + 16 + 8: 18 on average, peaks of 28; the program's own defaults use every core."""
    threads = max(2, min(256, int(threads or 16)))
    tiles = max(1, threads // 16)
    each = threads // tiles
    return ["--bcl-num-parallel-tiles", str(tiles), "--bcl-num-conversion-threads", str(max(1, each // 2)),
            "--bcl-num-compression-threads", str(max(1, each // 2)), "--bcl-num-decompression-threads", str(max(1, each // 4))]


# Shell functions used by the job and by the checks: wb_guard <run> <output> <test>, wb_log_folder, wb_files.
GUARD = r"""
# refuses (with the reason) an output that would touch the run or mix with an earlier conversion
wb_guard() {
  local run out rel hit
  [ -f "$1/RunInfo.xml" ] || { echo "There is no RunInfo.xml in $1"; return 1; }
  [ -d "$1/Data/Intensities/BaseCalls" ] || { echo "There are no BCL files in $1 (Data/Intensities/BaseCalls is missing)"; return 1; }
  run=$(realpath -m -- "$1"); out=$(realpath -m -- "$2")
  if [ "$run" = "$out" ]; then echo "The output folder is the run folder itself: choose another one"; return 1; fi
  case "$out/" in "$run"/*)
    rel=${out#"$run"/}
    case "${rel%%/*}" in Data|InterOp|Logs|RTALogs|Config|Recipe|Images|Thumbnail_Images|InstrumentAnalyticsLogs|Analysis)
      echo "The output folder is inside the run's own ${rel%%/*}/ folder: choose another one"; return 1;; esac;; esac
  [ "$3" = 1 ] && return 0
  if [ -e "$out/Reports" ]; then echo "$2 already holds Reports/ from an earlier conversion: choose another output folder"; return 1; fi
  hit=$(find "$out" -maxdepth 2 \( -name .omics-workbench -o -name '@TEST@*' -o -path "$run" \) -prune -o \
    \( -iname '*.fastq.gz' -o -iname '*.fq.gz' -o -iname '*.fastq' -o -iname '*.fastq.ora' \) -print -quit 2>/dev/null)
  if [ -n "$hit" ]; then echo "$2 already holds FASTQ files (${hit#"$out"/}): choose another output folder"; return 1; fi
  return 0
}
# the message of bcl-convert's last error in one line
wb_error() { { grep -a 'ERROR: ' "$1" || true; } | sed 's/.*ERROR: *//' | { grep -v '^Assertion failed' || echo "exit without a message, see the log"; } | tail -n 1 | cut -c1-300; }
# stops the job, with the reason in the log and as the job's step
wb_stop() { echo "$1" >&2; wb_step "$1"; exit 1; }
# bcl-convert always writes a log of its own there and stops when it cannot
wb_log_folder() {
  local d=/var/log/bcl-convert t
  [ -d "$d" ] || mkdir -p "$d" 2>/dev/null
  t=$(mktemp -p "$d" .omics-workbench.XXXXXX 2>/dev/null) && rm -f "$t" && return 0
  echo "bcl-convert writes its log to $d, which $(whoami) cannot write on $(hostname): ask the server's administrator (sudo mkdir -p $d; sudo chmod 1777 $d)"
  return 1
}
# bcl-convert keeps many files open: up to 65536, or the most this account may have
wb_files() {
  local hard; hard=$(ulimit -Hn)
  if [ "$hard" = unlimited ] || [ "$hard" -ge 65536 ]; then hard=65536; fi
  if [ "$(ulimit -Sn)" != unlimited ] && [ "$(ulimit -Sn)" -lt "$hard" ]; then ulimit -Sn "$hard" || true; fi
  if [ "$(ulimit -Sn)" != unlimited ] && [ "$(ulimit -Sn)" -lt 8192 ]; then echo "Only $(ulimit -Sn) files may be open at once here: bcl-convert may need more"; fi
}
""".replace("@TEST@", TEST_PREFIX)


def job_params(p):
    """The paths and the mode of a job, checked."""
    run = os.path.normpath(str((p.get("run") or {}).get("path") or ""))
    out = str(p.get("output") or "").rstrip("/")
    for what, path in (("run folder", run), ("output folder", out)):
        if not path.startswith("/") or re.search(r"[\0\r\n]", path):
            raise ValueError("Give the {}'s full path".format(what))
    out = os.path.normpath(out)
    if out == run:
        raise ValueError("The output folder is the run folder itself: choose another one")
    if (out + "/").startswith(run + "/Data/"):
        raise ValueError("The output folder is inside the run's own Data/ folder: choose another one")
    return run, out, bool(p.get("test")), p.get("mode") == "sheet"


def sheet_for(p, tables=None, tables_error=""):
    """(shell lines that write the job's SampleSheet.csv, extra bcl-convert options, lanes converted)."""
    s, test = p.get("settings") or {}, bool(p.get("test"))
    run = clean_run(p.get("run"))
    if p.get("mode") == "sheet":
        args, path, text = [], str(p.get("sheet_path") or ""), p.get("sheet_text")
        if path:
            if not path.startswith("/") or re.search(r"[\0\r\n]", path):
                raise ValueError("Give the sample sheet's full path")
            lines = "cp -- {} \"$SHEET\"".format(q(path))
        elif text and str(text).strip():
            if len(str(text)) > SHEET_MAX or "\0" in str(text):
                raise ValueError("The sheet is larger than 1 MB, or not text")
            lines = "printf '%s' {} > \"$SHEET\"".format(q(str(text)))
        else:
            raise ValueError("Choose the sample sheet")
        lanes = parse_lanes(s.get("lanes"), run["lanes"])
        if len(lanes) == 1 and run["lanes"] > 1:
            args += ["--bcl-only-lane", str(lanes[0])]
        elif len(lanes) != run["lanes"]:
            raise ValueError("With a sheet used as it is, one lane or all lanes can be converted: its Lane column chooses among them")
        if s.get("no_lane_splitting"):
            args += ["--no-lane-splitting", "true"]
        if s.get("projects"):
            args += ["--bcl-sampleproject-subdirectories", "true"]
        return lines, args, len(lanes)
    built = build(p, tables, tables_error)
    if built["sheet"] and test and len(built["lanes"]) > 1:
        # one tile of one lane tells as much when every sample is in every lane
        first = built["lanes"][0]
        rows = [r for r in p.get("rows") or [] if r.get("include") is not False]
        if len({tuple(parse_lanes(r.get("lanes"), run["lanes"])) for r in rows}) == 1:
            built = build(dict(p, settings=dict(s, lanes=str(first))), tables, tables_error)
    if not built["sheet"]:
        first = built["errors"][:1] or ["Row {}: {}".format(i + 1, r["errors"][0]) for i, r in enumerate(built["rows"]) if r["errors"]][:1]
        raise ValueError(first[0])
    args = ["--bcl-sampleproject-subdirectories", "true"] if "Sample_Project" in built["sheet"].splitlines()[
        built["sheet"].splitlines().index("[BCLConvert_Data]") + 1].split(",") else []
    return "printf '%s' {} > \"$SHEET\"".format(q(built["sheet"])), args, len(built["lanes"])


def script(p, tables=None, tables_error=""):
    """The job: p = {run (from inspect), output, test, mode: table|sheet, rows, settings, sheet_path | sheet_text}."""
    from pipelines import HELPERS
    run, out, test, _ = job_params(p)
    write, args, lanes = sheet_for(p, tables, tables_error)
    s = p.get("settings") or {}
    options = ["--bcl-input-directory", run, "--sample-sheet"]
    tail = ["--force"] + thread_args(s.get("threads")) + args + (["--first-tile-only", "true"] if test else [])
    level = str(s.get("gzip") or "")
    if level and level != "1":
        if level not in "23456789":
            raise ValueError("Compression level: 1 to 9")
        tail += ["--fastq-gzip-compression-level", level]
    lines = ["# Omics Workbench: BCL to FASTQ with Illumina bcl-convert{}".format(" (test on one tile)" if test else ""), HELPERS, GUARD,
             "RUN={}".format(q(run)), "OUT={}".format(q(out)), "SHEET=\"$WB_JOB_DIR/SampleSheet.csv\"",
             "wb_step 'Checking the run, the output folder and the sample sheet'",
             "why=$(wb_guard \"$RUN\" \"$OUT\" {}) || wb_stop \"$why\"".format(int(test)),
             "command -v bcl-convert >/dev/null || wb_stop \"bcl-convert is not installed on $(hostname)\"",
             "why=$(wb_log_folder) || wb_stop \"$why\"", "wb_files", write,
             "# bcl-convert's own check of the sheet, before anything is written to the output folder",
             "rm -rf \"$WB_JOB_DIR/check\"",
             "if ! bcl-convert --bcl-validate-sample-sheet-only true --bcl-input-directory \"$RUN\" --sample-sheet \"$SHEET\" "
             "--output-directory \"$WB_JOB_DIR/check\" > \"$WB_JOB_DIR/check.log\" 2>&1; then",
             "  cat \"$WB_JOB_DIR/check.log\"; wb_stop \"bcl-convert refuses the sample sheet: $(wb_error \"$WB_JOB_DIR/check.log\")\"",
             "fi"]
    if test:
        lines += ["DEST=\"$OUT/{}$(basename \"$WB_JOB_DIR\")\"".format(TEST_PREFIX),
                  "mkdir -p \"$OUT\"; mkdir \"$DEST\"",
                  "# a test keeps its reports only: FASTQ files of one tile must not be taken for samples later (only files of this new folder)",
                  "trap 'find \"$DEST\" -name \"*.fastq.gz\" -type f -delete' EXIT"]
    else:
        lines += ["DEST=\"$OUT\"", "mkdir -p \"$DEST\""]
    command = " ".join(["bcl-convert"] + [q(x) for x in options] + ["\"$SHEET\"", "--output-directory", "\"$DEST\""] + [q(x) for x in tail])
    lines += ["wb_step 'bcl-convert{}'".format(": one tile" if test else ""), "wb_progress 5", "set +e",
              command + " 2>&1 | tee \"$WB_JOB_DIR/bcl-convert.log\" |",
              "  awk -v lanes={} '{{ print; fflush() }} /^ *Lane [0-9]+ Post-run/ {{ printf \"##WB progress %d\\n\", 5 + 90 * ++n / lanes; fflush() }}'".format(max(1, lanes)),
              "rc=${PIPESTATUS[0]}", "set -e",
              "if [ \"$rc\" != 0 ]; then",
              "  if [ -z \"$(find \"$DEST\" -maxdepth 2 -name '*.fastq.gz' -print -quit)\" ]; then",
              "    # nothing was converted: its Reports/ and Logs/ go to the job folder, so the output folder can be used again",
              "    for d in Reports Logs; do if [ -d \"$DEST/$d\" ]; then mv \"$DEST/$d\" \"$WB_JOB_DIR/failed-$d\"; fi; done",
              "  else echo \"FASTQ files written before the failure are still in $DEST: they are not complete\"; fi",
              "  wb_step \"bcl-convert failed: $(wb_error \"$WB_JOB_DIR/bcl-convert.log\")\"; exit \"$rc\"",
              "fi",
              "wb_step 'Summary'",
              "# (bcl_summary.py is in the job folder: this server may not see Omics Studio's own files)",
              "python3 \"$WB_JOB_DIR/bcl_summary.py\" \"$DEST/Reports\" --json \"$WB_JOB_DIR/bcl_summary.json\"{} || "
              "echo 'The summary could not be made; see Reports/Demultiplex_Stats.csv'".format(" --test" if test else ""),
              "wb_progress 100"]
    return "\n".join(lines) + "\n"


def guard(target, run, output, test):
    """Why the job would be refused (wb_guard on the target), or ""."""
    code, out, err = target.run("{}\nwb_guard {} {} {}".format(GUARD, q(run), q(output), int(bool(test))), timeout=60)
    return "" if code == 0 else (out.strip() or err.strip()[-300:] or "The output folder could not be checked")


def requirements(p):
    run, _, _, as_is = job_params(p)
    need = [("run folder", run + "/RunInfo.xml"), ("BCL files", run + "/Data/Intensities/BaseCalls")]
    if as_is and p.get("sheet_path"):
        need.append(("sample sheet", str(p["sheet_path"])))
    return need, ["bcl-convert", "python3"]


def check(target, p, tables=None, tables_error=""):
    """The checks of this page (besides pipelines.check_paths): [{what, path, ok, detail}]."""
    run, out, test, _ = job_params(p)
    try:
        write, args, lanes = sheet_for(p, tables, tables_error)
    except ValueError as error:
        return [{"what": "sample sheet", "path": "", "ok": False, "detail": str(error)}]
    lines = [GUARD, "RUN={}; OUT={}".format(q(run), q(out)),
             "say() { printf '%s\\t%s\\n' \"$1\" \"$(printf '%s' \"$2\" | tr '\\t\\n' '  ' | cut -c1-500)\"; }",
             "m=$(wb_guard \"$RUN\" \"$OUT\" {}) && say guard ok || say guard \"$m\"".format(int(test)),
             "m=$(wb_log_folder) && say log ok || say log \"$m\"",
             "d=$OUT; while [ ! -d \"$d\" ] && [ \"$d\" != / ]; do d=$(dirname \"$d\"); done",
             "say free \"$(df -Pk \"$d\" 2>/dev/null | awk 'NR==2{print $4}')\"",
             "if command -v bcl-convert >/dev/null; then t=$(mktemp -d); SHEET=\"$t/SampleSheet.csv\"; wb_files >/dev/null; " + write,
             "  bcl-convert --bcl-validate-sample-sheet-only true --bcl-input-directory \"$RUN\" --sample-sheet \"$SHEET\" --output-directory \"$t/out\" "
             "{} > \"$t/log\" 2>&1 </dev/null && say sheet ok || say sheet \"$(wb_error \"$t/log\")\"; rm -rf \"$t\"; fi".format(
                 " ".join(q(x) for x in args))]
    # the interactive shell's PATH, as the job has it (bcl-convert may be in the account's own folders)
    code, text, err = target.run("bash -c {}".format(q("\n".join(["PATH=$(timeout 30 bash -ic 'printf %s \"$PATH\"' 2>/dev/null </dev/null || printf %s \"$PATH\")"] + lines))), timeout=120)
    got = dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)
    results = [{"what": "output is free", "path": out, "ok": got.get("guard") == "ok", "detail": {"ok": "no earlier conversion there"}.get(got.get("guard"), got.get("guard") or (err or "no answer").strip()[-200:])},
               {"what": "bcl-convert's log", "path": "/var/log/bcl-convert", "ok": got.get("log") == "ok", "detail": "writable" if got.get("log") == "ok" else got.get("log", "")}]
    if "sheet" in got:
        results.append({"what": "sample sheet", "path": "checked by bcl-convert", "ok": got["sheet"] == "ok",
                        "detail": "accepted" if got["sheet"] == "ok" else got["sheet"]})
    info = clean_run(p.get("run"))
    # FASTQ files (compression level 1) took 1.5 times the BCL files of a NovaSeq X run and 1.75 times those of a NextSeq run
    size = FASTQ_PER_BCL * info["bytes"] * lanes / info["lanes"]
    if not test and size and got.get("free", "").isdigit():
        free = int(got["free"]) * 1024
        results.append({"what": "space", "path": out, "ok": free > size, "detail": "{} free, about {} needed".format(human(free), human(size))})
    return results


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "{:.0f} {}".format(n, unit) if unit in ("B", "KB", "MB") else "{:.1f} {}".format(n, unit)
        n /= 1024.0


# ---------------------------------------------------------------------- downloads

def contents(entries, truncated=False):
    """What a delivery's listing (download.list_remote) holds: {fastq: files, runs: [run folders, relative], truncated}. A
    run is a folder with Data/Intensities/BaseCalls; a RunInfo.xml alone also comes with FASTQ deliveries."""
    fastq, runs = 0, set()
    for e in entries or []:
        path = "/" + str(e.get("path") or "").strip("/")
        m = re.match(r"^(.*?)/Data/Intensities/BaseCalls(?:/|$)", path)
        if m:
            runs.add(m.group(1).strip("/"))
        elif not e.get("dir") and FASTQ.search(path):
            fastq += 1
    return {"fastq": fastq, "runs": sorted(runs), "truncated": bool(truncated)}


def downloaded_runs(files):
    """The local folders of the BCL runs in a download plan's files."""
    found = contents([{"path": f.get("dest")} for f in files or [] if str(f.get("dest") or "").startswith("/")])
    return ["/" + r for r in found["runs"]]
