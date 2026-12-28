"""Choose, per directory, between asking about each path and reading the whole
directory once.

The decision is independent per directory: a plan can only be improved by
improving one directory's choice, and the two options for a directory do not
affect any other directory's cost. So taking the cheaper option everywhere is
optimal for a given cost model, and the only thing a planner can get wrong is
the entry count it has to guess before it has paid for the directory.
"""
import os
from collections import defaultdict

DIRECTORY_FLAG = 0x10

# Asking a directory about itself costs one metadata query, so it is only worth
# it when the plan was going to ask about at least this many of its children.
PROBE_MIN_PATHS = 10


class Plan:
    """What to enumerate, what to ask about one path at a time."""

    def __init__(self, enumerate_dirs, stat_paths, predicted_us, by_dir, model):
        self.enumerate_dirs = enumerate_dirs
        self.stat_paths = stat_paths
        self.predicted_us = predicted_us
        self.by_dir = by_dir
        self.model = model

    def as_dict(self):
        return {
            "directories": len(self.by_dir),
            "enumerated_dirs": len(self.enumerate_dirs),
            "stat_paths": len(self.stat_paths),
            "predicted_ms": round(self.predicted_us / 1000.0, 2),
        }


def group_by_directory(paths):
    grouped = defaultdict(list)
    for path in paths:
        full = os.path.normpath(path)
        grouped[os.path.dirname(full)].append(full)
    return grouped


def make_plan(paths, model, entry_counts=None, entry_estimator=None):
    """Cheapest plan under the measured cost model.

    entry_counts, when given, is the true number of entries per directory. That
    is the clairvoyant plan, and it exists only to measure what guessing the
    directory size costs. entry_estimator, when given, is asked for an entry
    count for the directories where one extra query is affordable.
    """
    grouped = group_by_directory(paths)
    enumerate_dirs, stat_paths = [], []
    predicted = 0.0
    for directory, needed in grouped.items():
        entries = model.mean_entries
        if entry_counts is not None:
            entries = entry_counts.get(directory, model.mean_entries)
        elif entry_estimator is not None and len(needed) >= PROBE_MIN_PATHS:
            estimated = entry_estimator(directory)
            if estimated is not None:
                entries = estimated
        enum_cost = model.enum_fixed_us + model.enum_entry_us * entries
        stat_cost = model.stat_us * len(needed)
        if enum_cost < stat_cost:
            enumerate_dirs.append(directory)
            predicted += enum_cost
        else:
            stat_paths.extend(needed)
            predicted += stat_cost
    return Plan(enumerate_dirs, stat_paths, predicted, grouped, model)


def evaluate(execution_plan, model, entry_counts):
    """What a plan really costs, given the true entry count of each directory.

    Scoring both the guessed plan and the clairvoyant plan this way is the only
    fair comparison: each plan predicts its own cost with its own assumption.
    """
    total = model.stat_us * len(execution_plan.stat_paths)
    for directory in execution_plan.enumerate_dirs:
        total += model.enum_fixed_us + model.enum_entry_us * entry_counts.get(directory, model.mean_entries)
    return total


def all_stat_plan(paths, model):
    """The plan every tool ships: one query per path."""
    grouped = group_by_directory(paths)
    return Plan([], [os.path.normpath(p) for p in paths],
                model.stat_us * len(paths), grouped, model)


def all_enumerate_plan(paths, model, entry_counts=None):
    """Enumerate every directory touched, whatever the cost."""
    grouped = group_by_directory(paths)
    predicted = 0.0
    for directory in grouped:
        entries = model.mean_entries if entry_counts is None else entry_counts.get(directory, model.mean_entries)
        predicted += model.enum_fixed_us + model.enum_entry_us * entries
    return Plan(list(grouped), [], predicted, grouped, model)
