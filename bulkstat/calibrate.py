"""Price the primitives on the volume you are actually running on.

Nothing here is assumed. The per call cost of a metadata query, the fixed and
per entry cost of a directory enumeration, and how each one scales with worker
threads are all measured against a sample of real directories, and the sample
is disjoint from the path set the plan will be scored on.
"""
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor

from . import primitives

WORKER_LADDER = (1, 2, 4, 8, 16)


class CostModel:
    """Measured microseconds. stat is per path, enumerate is per directory."""

    def __init__(self, stat_us, enum_fixed_us, enum_entry_us, mean_entries,
                 stat_workers, enum_workers, stat_scaling, enum_scaling, sample_dirs,
                 index_bytes_per_entry=200.0, resident_index_entries=16.0):
        self.stat_us = stat_us
        self.enum_fixed_us = enum_fixed_us
        self.enum_entry_us = enum_entry_us
        self.mean_entries = mean_entries
        self.stat_workers = stat_workers
        self.enum_workers = enum_workers
        self.stat_scaling = stat_scaling
        self.enum_scaling = enum_scaling
        self.sample_dirs = sample_dirs
        self.index_bytes_per_entry = index_bytes_per_entry
        self.resident_index_entries = resident_index_entries

    @property
    def breakeven_paths(self):
        """Needed paths in one directory above which enumerating is cheaper."""
        enum_cost = self.enum_fixed_us + self.enum_entry_us * self.mean_entries
        return enum_cost / self.stat_us

    def as_dict(self):
        return {
            "stat_us": round(self.stat_us, 3),
            "enum_fixed_us": round(self.enum_fixed_us, 3),
            "enum_entry_us": round(self.enum_entry_us, 3),
            "mean_entries_per_dir": round(self.mean_entries, 2),
            "breakeven_paths_per_dir": round(self.breakeven_paths, 2),
            "stat_workers": self.stat_workers,
            "enum_workers": self.enum_workers,
            "stat_scaling_ms": {str(k): round(v, 1) for k, v in self.stat_scaling.items()},
            "enum_scaling_ms": {str(k): round(v, 1) for k, v in self.enum_scaling.items()},
            "sample_dirs": self.sample_dirs,
            "index_bytes_per_entry": round(self.index_bytes_per_entry, 1),
            "resident_index_entries": round(self.resident_index_entries, 1),
        }


def _chunks(items, workers):
    step = max(1, (len(items) + workers - 1) // workers)
    return [items[i:i + step] for i in range(0, len(items), step)]


def _run(function, items, workers):
    if workers == 1:
        return function(items)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return sum(pool.map(function, _chunks(items, workers)))


def _stat_chunk(paths):
    hits = 0
    for path in paths:
        if primitives.stat_path(path) is not None:
            hits += 1
    return hits


def _enum_chunk(directories):
    found = 0
    for directory in directories:
        found += len(primitives.enumerate_directory(directory))
    return found


def sample_directories(root, count, seed=11):
    dirs = [dirpath for dirpath, _, filenames in os.walk(root) if filenames]
    random.Random(seed).shuffle(dirs)
    return dirs[:count]


def calibrate(sample_dirs, repeats=2, ladder=WORKER_LADDER):
    """Measure both primitives on a sample of directories."""
    paths = []
    entries = 0
    index_ratios = []
    resident_entries = [1.0]
    for directory in sample_dirs:
        names = primitives.enumerate_directory(directory)
        entries += len(names)
        paths.extend(os.path.join(directory, name) for name in names)
        # A directory's own size is its NTFS index stream. Small directories
        # keep the index inside their MFT record and report zero.
        own = primitives.stat_path(directory)
        if own is not None and names:
            if own.size > 0:
                index_ratios.append(own.size / float(len(names)))
            else:
                resident_entries.append(float(len(names)))
    mean_entries = entries / float(max(1, len(sample_dirs)))
    index_ratios.sort()
    bytes_per_entry = index_ratios[len(index_ratios) // 2] if index_ratios else 200.0

    best_stat_us = None
    best_enum_us = None
    for _ in range(repeats):
        started = time.perf_counter()
        _stat_chunk(paths)
        stat_us = (time.perf_counter() - started) * 1e6 / max(1, len(paths))
        started = time.perf_counter()
        _enum_chunk(sample_dirs)
        enum_us = (time.perf_counter() - started) * 1e6 / max(1, len(sample_dirs))
        best_stat_us = stat_us if best_stat_us is None else min(best_stat_us, stat_us)
        best_enum_us = enum_us if best_enum_us is None else min(best_enum_us, enum_us)

    # Split the per directory cost into a fixed part and a per entry part by
    # measuring the smallest and largest directories in the sample separately.
    ordered = sorted(sample_dirs, key=lambda d: len(primitives.enumerate_directory(d)))
    small = ordered[:max(1, len(ordered) // 4)]
    large = ordered[-max(1, len(ordered) // 4):]
    def cost_of(group):
        best = None
        for _ in range(repeats):
            started = time.perf_counter()
            _enum_chunk(group)
            value = (time.perf_counter() - started) * 1e6 / len(group)
            best = value if best is None else min(best, value)
        return best
    small_entries = sum(len(primitives.enumerate_directory(d)) for d in small) / float(len(small))
    large_entries = sum(len(primitives.enumerate_directory(d)) for d in large) / float(len(large))
    small_us, large_us = cost_of(small), cost_of(large)
    span = large_entries - small_entries
    enum_entry_us = max(0.0, (large_us - small_us) / span) if span > 0.5 else 0.0
    enum_fixed_us = max(0.0, small_us - enum_entry_us * small_entries)

    stat_scaling = {}
    enum_scaling = {}
    for workers in ladder:
        started = time.perf_counter()
        _run(_stat_chunk, paths, workers)
        stat_scaling[workers] = (time.perf_counter() - started) * 1e3
        started = time.perf_counter()
        _run(_enum_chunk, sample_dirs, workers)
        enum_scaling[workers] = (time.perf_counter() - started) * 1e3

    return CostModel(
        stat_us=best_stat_us,
        enum_fixed_us=enum_fixed_us,
        enum_entry_us=enum_entry_us,
        mean_entries=mean_entries,
        stat_workers=min(stat_scaling, key=stat_scaling.get),
        enum_workers=min(enum_scaling, key=enum_scaling.get),
        stat_scaling=stat_scaling,
        enum_scaling=enum_scaling,
        sample_dirs=len(sample_dirs),
        index_bytes_per_entry=bytes_per_entry,
        resident_index_entries=max(resident_entries),
    )
