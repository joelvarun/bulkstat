"""Command line entry point: calibrate, plan, resolve, verify.

    python -m bulkstat C:/path/to/tree
    python -m bulkstat C:/Windows/WinSxS/Manifests --names *.manifest --verify
"""
import argparse
import fnmatch
import os
import sys
import time

from .calibrate import calibrate, sample_directories
from .plan import all_stat_plan, group_by_directory, make_plan
from .resolve import index_estimator, run_plan
from .verify import compare


def collect(root, pattern):
    paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            if pattern is None or fnmatch.fnmatch(name, pattern):
                paths.append(os.path.normpath(os.path.join(dirpath, name)))
    return paths


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bulkstat", description=__doc__.splitlines()[0])
    parser.add_argument("root", help="directory tree to resolve metadata for")
    parser.add_argument("--names", default=None, help="only paths matching this glob, for example *.h")
    parser.add_argument("--calibration-dirs", type=int, default=120,
                        help="directories sampled to price the primitives")
    parser.add_argument("--calibration-root", default=None,
                        help="where to sample from, default is the tree itself")
    parser.add_argument("--verify", action="store_true",
                        help="compare every result against one query per path")
    parser.add_argument("--baseline", action="store_true",
                        help="also time the one query per path plan")
    args = parser.parse_args(argv)

    root = os.path.normpath(os.path.abspath(args.root))
    paths = collect(root, args.names)
    if not paths:
        print("no paths under %s" % root)
        return 1
    grouped = group_by_directory(paths)
    print("%d paths in %d directories" % (len(paths), len(grouped)))

    sample = sample_directories(args.calibration_root or root, args.calibration_dirs)
    if len(sample) < 4:
        sample = sample_directories("C:/Windows/System32", args.calibration_dirs)
    model = calibrate(sample)
    print("calibrated on %d directories: %.1f us per query, %.1f us per enumeration plus %.2f us per entry"
          % (model.sample_dirs, model.stat_us, model.enum_fixed_us, model.enum_entry_us))
    print("enumerating pays from %.1f wanted paths in a directory" % model.breakeven_paths)

    started = time.perf_counter()
    plan = make_plan(paths, model, entry_estimator=index_estimator(model))
    result = run_plan(plan)
    elapsed = time.perf_counter() - started
    print("plan: %d directories enumerated, %d paths queried directly, %d enumerations abandoned"
          % (result.enum_calls, result.stat_calls, result.aborted))
    print("resolved %d paths in %.1f ms" % (len(result.metadata), elapsed * 1000.0))

    if args.baseline:
        started = time.perf_counter()
        run_plan(all_stat_plan(paths, model))
        baseline = time.perf_counter() - started
        print("one query per path: %.1f ms (%.2fx)" % (baseline * 1000.0, baseline / max(elapsed, 1e-9)))

    if args.verify:
        report = compare(result.metadata, paths)
        print("verified %d paths against one query per path: identical=%s, mismatches=%s"
              % (report["compared"], report["identical"], report["mismatches"]))
        return 0 if report["identical"] else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
