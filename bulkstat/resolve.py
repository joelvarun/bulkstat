"""Run a plan and return the same metadata a per path loop would have returned."""
import os
import time
from concurrent.futures import ThreadPoolExecutor

from . import plan as planning
from . import primitives

# How much of the per path cost an enumeration may spend before it gives up.
# Abandoning at half the per path cost bounds the loss on a directory that
# turns out to be huge, and is far above the entry count of an ordinary
# directory, so it never fires where enumeration was the right call.
ABORT_FRACTION = 0.5


class Result:
    def __init__(self, metadata, elapsed_s, enum_calls, stat_calls, corrections, missing, aborted=0):
        self.metadata = metadata
        self.elapsed_s = elapsed_s
        self.enum_calls = enum_calls
        self.stat_calls = stat_calls
        self.corrections = corrections
        self.missing = missing
        self.aborted = aborted

    def as_dict(self):
        return {
            "paths": len(self.metadata),
            "elapsed_ms": round(self.elapsed_s * 1000.0, 2),
            "enumerated_dirs": self.enum_calls,
            "stat_calls": self.stat_calls,
            "directory_corrections": self.corrections,
            "abandoned_enumerations": self.aborted,
            "missing": self.missing,
        }


def index_estimator(model):
    """Estimate a directory's entry count from the size of its own index."""
    def estimate(directory):
        record = primitives.stat_path(directory)
        if record is None:
            return None
        if record.size == 0:
            return model.resident_index_entries
        return record.size / max(1.0, model.index_bytes_per_entry)
    return estimate


def _chunks(items, workers):
    step = max(1, (len(items) + workers - 1) // workers)
    return [items[i:i + step] for i in range(0, len(items), step)]


def _enumerate_group(jobs):
    """Enumerate each directory, abandoning any that turns out to be too big.

    A directory's entry count is not knowable before paying for part of it. The
    budget is the number of entries whose cost equals asking about the needed
    paths one at a time, so a wrong guess costs at most one extra enumeration
    call plus the per path cost it was trying to avoid.
    """
    out = []
    for directory, budget in jobs:
        names, truncated = primitives.enumerate_directory_limited(directory, budget)
        out.append((directory, names, truncated))
    return out


def _stat_group(paths):
    return [(path, primitives.stat_path(path)) for path in paths]


def _parallel(function, items, workers):
    if not items:
        return []
    if workers <= 1:
        return function(items)
    out = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for part in pool.map(function, _chunks(items, workers)):
            out.extend(part)
    return out


def run_plan(execution_plan, exact_directory_size=True, adaptive=True):
    """Execute a plan. Directory entries carry no size, so any path that turns
    out to be a directory is asked about individually to stay field identical
    to a per path loop."""
    model = execution_plan.model
    started = time.perf_counter()
    jobs = []
    for directory in execution_plan.enumerate_dirs:
        needed = len(execution_plan.by_dir[directory])
        budget = max(1, int(round(ABORT_FRACTION * model.stat_us * needed / max(model.enum_entry_us, 0.05))))
        jobs.append((directory, budget if adaptive else None))
    enumerated = _parallel(_enumerate_group, jobs, model.enum_workers)

    # A truncated enumeration still answered for what it did return. Only the
    # paths it did not reach have to be asked about individually.
    fallback = []
    for directory, names, truncated in enumerated:
        if not truncated:
            continue
        for path in execution_plan.by_dir[directory]:
            if os.path.basename(path).lower() not in names:
                fallback.append(path)
    aborted = sum(1 for _, _, truncated in enumerated if truncated)
    statted = _parallel(_stat_group, execution_plan.stat_paths + fallback, model.stat_workers)

    metadata = {}
    missing = 0
    for directory, names, truncated in enumerated:
        for wanted in execution_plan.by_dir[directory]:
            if truncated and os.path.basename(wanted).lower() not in names:
                continue

            record = names.get(os.path.basename(wanted).lower())
            if record is None:
                missing += 1
            else:
                metadata[wanted] = record
    for path, record in statted:
        if record is None:
            missing += 1
        else:
            metadata[path] = record

    corrections = 0
    if exact_directory_size:
        asked_directly = {path for path, _ in statted}
        for path, record in list(metadata.items()):
            if record.attributes & planning.DIRECTORY_FLAG and path not in asked_directly:
                fixed = primitives.stat_path(path)
                if fixed is not None:
                    metadata[path] = fixed
                    corrections += 1
    elapsed = time.perf_counter() - started
    return Result(metadata, elapsed, len(execution_plan.enumerate_dirs) - aborted,
                  len(execution_plan.stat_paths) + len(fallback) + corrections,
                  corrections, missing, aborted)


def resolve(paths, model, exact_directory_size=True, adaptive=True, probe=True):
    """Public entry point: metadata for a path set, by the cheapest plan."""
    estimator = index_estimator(model) if probe else None
    execution = planning.make_plan(paths, model, entry_estimator=estimator)
    return run_plan(execution, exact_directory_size, adaptive)
