"""Run every arm against real path sets on this machine and write results.json.

Arms are interleaved and repeated, and the reported number is the best of the
repeats, because this box drifts over minutes.
"""
import json
import os
import random
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bulkstat.calibrate import CostModel, calibrate as measure_costs, sample_directories
from bulkstat import plan as planning
from bulkstat import primitives
from bulkstat.resolve import index_estimator, run_plan
from bulkstat.verify import compare

REPEATS = 3
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "results.json")


def walk_paths(root, include_dirs=True, limit=None):
    paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        paths.extend(os.path.join(dirpath, name) for name in filenames)
        if include_dirs:
            paths.extend(os.path.join(dirpath, name) for name in dirnames)
        if limit and len(paths) >= limit:
            break
    return [os.path.normpath(p) for p in (paths[:limit] if limit else paths)]


def matching(root, filename):
    """Every path with one filename: roughly one wanted path per directory."""
    out = []
    for dirpath, _, filenames in os.walk(root):
        if filename in filenames:
            out.append(os.path.normpath(os.path.join(dirpath, filename)))
    return out


def spot_check(directory, count):
    """A handful of known paths inside one very large directory."""
    names = sorted(primitives.enumerate_directory(directory))
    step = max(1, len(names) // max(1, count))
    picked = names[::step][:count]
    return [os.path.normpath(os.path.join(directory, name)) for name in picked]


def import_trace(module):
    """Every existing file a real import opens, captured with an audit hook."""
    code = (
        "import sys\n"
        "seen = []\n"
        "def hook(event, args):\n"
        "    if event == 'open' and isinstance(args[0], str):\n"
        "        seen.append(args[0])\n"
        "sys.addaudithook(hook)\n"
        "import %s\n"
        "sys.stderr.write(chr(10).join(seen))\n" % module
    )
    try:
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    except Exception:
        return []
    out = []
    for line in done.stderr.splitlines():
        line = line.strip()
        if line and os.path.isfile(line):
            out.append(os.path.normpath(line))
    return sorted(set(out))


def with_workers(model, stat_workers=None, enum_workers=None):
    clone = CostModel(model.stat_us, model.enum_fixed_us, model.enum_entry_us,
                                model.mean_entries,
                                stat_workers or model.stat_workers,
                                enum_workers or model.enum_workers,
                                model.stat_scaling, model.enum_scaling, model.sample_dirs)
    return clone


def time_arm(build_plan, repeats=REPEATS):
    best = None
    last = None
    for _ in range(repeats):
        execution = build_plan()
        result = run_plan(execution)
        last = (execution, result)
        if best is None or result.elapsed_s < best.elapsed_s:
            best = result
    return best, last[0]


def true_entry_counts(directories):
    return {d: len(primitives.enumerate_directory(d)) for d in directories}


def run_workload(name, paths, model, verify_sample=4000):
    grouped = planning.group_by_directory(paths)
    arms = {
        "stat_1_thread": (lambda: planning.all_stat_plan(paths, with_workers(model, stat_workers=1)), False),
        "stat_pooled": (lambda: planning.all_stat_plan(paths, with_workers(model, stat_workers=model.stat_workers)), False),
        "enumerate_all": (lambda: planning.all_enumerate_plan(paths, model), False),
        "bulkstat_plan": (lambda: planning.make_plan(paths, model, entry_estimator=index_estimator(model)), True),
    }
    order = list(arms)
    timings = {}
    plans = {}
    for repeat in range(REPEATS):
        random.Random(repeat).shuffle(order)
        for arm in order:
            build, adaptive = arms[arm]
            started = time.perf_counter()
            execution = build()
            result = run_plan(execution, adaptive=adaptive)
            elapsed = time.perf_counter() - started      # planning is part of the cost
            previous = timings.get(arm)
            if previous is None or elapsed < previous["elapsed_s"]:
                timings[arm] = {"elapsed_s": elapsed, "detail": result.as_dict()}
            plans[arm] = execution.as_dict()

    truth = true_entry_counts(list(grouped))
    clairvoyant = planning.make_plan(paths, model, truth)
    guessed = planning.make_plan(paths, model, entry_estimator=index_estimator(model))
    guessed_us = planning.evaluate(guessed, model, truth)
    clairvoyant_us = planning.evaluate(clairvoyant, model, truth)
    resolved = run_plan(planning.make_plan(paths, model, entry_estimator=index_estimator(model)))
    sample = paths if len(paths) <= verify_sample else random.Random(5).sample(paths, verify_sample)
    checked = compare(resolved.metadata, sample)

    return {
        "name": name,
        "paths": len(paths),
        "directories": len(grouped),
        "paths_per_directory": round(len(paths) / float(max(1, len(grouped))), 2),
        "timings_ms": {arm: round(v["elapsed_s"] * 1000.0, 2) for arm, v in timings.items()},
        "detail": {arm: v["detail"] for arm, v in timings.items()},
        "plans": plans,
        "clairvoyant_plan": clairvoyant.as_dict(),
        "plan_quality": {
            "guessed_cost_ms": round(guessed_us / 1000.0, 2),
            "clairvoyant_cost_ms": round(clairvoyant_us / 1000.0, 2),
            "cost_of_guessing": round(guessed_us / max(clairvoyant_us, 1e-9), 3),
        },
        "verification": checked,
    }


def main():
    volume = os.path.splitdrive(os.path.abspath(__file__))[0].rstrip(":") or "C"
    sample = sample_directories("C:/Windows/System32", 160, seed=29)
    print("calibrating on %d held out directories under C:/Windows/System32" % len(sample))
    model = measure_costs(sample)
    print(json.dumps(model.as_dict(), indent=1))

    workloads = []
    site_packages = os.path.join(os.path.dirname(os.__file__), "site-packages")
    candidates = [
        ("esp-idf component tree", lambda: walk_paths("C:/esp/esp-idf/components")),
        ("python site-packages", lambda: walk_paths(site_packages)),
        ("WinSxS manifests", lambda: walk_paths("C:/Windows/WinSxS/Manifests", include_dirs=False)),
        ("matplotlib import trace", lambda: import_trace("matplotlib.pyplot")),
        ("CMakeLists dirty check", lambda: matching("C:/esp/esp-idf/components", "CMakeLists.txt")),
        ("package init markers", lambda: matching(site_packages, "__init__.py")),
        ("WinSxS spot check", lambda: spot_check("C:/Windows/WinSxS/Manifests", 40)),
        ("System32 spot check", lambda: spot_check("C:/Windows/System32", 24)),
    ]
    for name, loader in candidates:
        try:
            paths = loader()
        except Exception as error:
            print("skip %s: %s" % (name, error.__class__.__name__))
            continue
        if len(paths) < 20:
            print("skip %s: only %d paths" % (name, len(paths)))
            continue
        print("workload %-26s %7d paths in %6d directories" % (name, len(paths), len(planning.group_by_directory(paths))))
        record = run_workload(name, paths, model)
        workloads.append(record)
        print("   %s" % record["timings_ms"])
        print("   identical to per path loop: %s (%d compared)" % (
            record["verification"]["identical"], record["verification"]["compared"]))

    records, seconds = primitives.scan_volume_index(volume, max_records=200000)
    index_point = {
        "volume": volume, "records": records, "seconds": round(seconds, 3),
        "us_per_record": round(seconds * 1e6 / max(1, records), 3),
        "note": "partial pass over the volume index, priced per record",
    }
    print("volume index: %d records in %.2f s (%.3f us per record)" % (records, seconds, index_point["us_per_record"]))

    payload = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cpu_count": os.cpu_count(),
        "repeats": REPEATS,
        "cost_model": model.as_dict(),
        "workloads": workloads,
        "volume_index": index_point,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
