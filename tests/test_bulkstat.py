"""Tests for the planner, the fallback and the equivalence claim."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bulkstat.calibrate import CostModel, calibrate, sample_directories
from bulkstat.plan import all_stat_plan, evaluate, make_plan
from bulkstat.primitives import enumerate_directory_limited, stat_path
from bulkstat.resolve import index_estimator, run_plan
from bulkstat.verify import compare


def fixed_model(stat_us=50.0, enum_fixed_us=90.0, enum_entry_us=3.0, mean_entries=8.0):
    return CostModel(stat_us, enum_fixed_us, enum_entry_us, mean_entries, 1, 1, {1: 1.0}, {1: 1.0}, 1)


def make_tree(root, directories, files_per_dir):
    paths = []
    for d in range(directories):
        folder = os.path.join(root, "dir%03d" % d)
        os.makedirs(folder, exist_ok=True)
        for f in range(files_per_dir):
            path = os.path.join(folder, "file%03d.txt" % f)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("x" * (f + 1))
            paths.append(os.path.normpath(path))
    return paths


def test_breakeven_matches_the_measured_costs():
    model = fixed_model()
    assert abs(model.breakeven_paths - (90.0 + 3.0 * 8.0) / 50.0) < 1e-9


def test_plan_enumerates_dense_directories_and_queries_sparse_ones():
    model = fixed_model()
    dense = ["C:/tree/a/%d.txt" % i for i in range(20)]
    sparse = ["C:/tree/b/only.txt"]
    plan = make_plan(dense + sparse, model)
    assert os.path.normpath("C:/tree/a") in plan.enumerate_dirs
    assert os.path.normpath("C:/tree/b") not in plan.enumerate_dirs
    assert plan.stat_paths == [os.path.normpath("C:/tree/b/only.txt")]


def test_clairvoyant_plan_is_never_more_expensive_than_the_prior_plan():
    model = fixed_model(mean_entries=4.0)
    paths = ["C:/tree/a/%d.txt" % i for i in range(6)] + ["C:/tree/b/%d.txt" % i for i in range(3)]
    truth = {os.path.normpath("C:/tree/a"): 4, os.path.normpath("C:/tree/b"): 4000}
    guessed = make_plan(paths, model)
    clairvoyant = make_plan(paths, model, entry_counts=truth)
    # Scored under the true directory sizes, knowing them cannot be worse.
    assert evaluate(clairvoyant, model, truth) <= evaluate(guessed, model, truth)
    # And here the guess is wrong: it enumerates a directory with 4000 entries.
    assert evaluate(guessed, model, truth) > evaluate(clairvoyant, model, truth)


def test_resolved_metadata_is_identical_to_one_query_per_path():
    with tempfile.TemporaryDirectory() as root:
        paths = make_tree(root, directories=6, files_per_dir=9)
        model = fixed_model()
        result = run_plan(make_plan(paths, model))
        report = compare(result.metadata, paths)
        assert report["compared"] == len(paths)
        assert report["identical"]
        assert result.enum_calls > 0


def test_directory_entries_are_corrected_to_the_per_path_answer():
    with tempfile.TemporaryDirectory() as root:
        make_tree(root, directories=3, files_per_dir=4)
        folders = [os.path.normpath(os.path.join(root, name)) for name in os.listdir(root)]
        model = fixed_model()
        result = run_plan(make_plan(folders + [os.path.join(f, "file000.txt") for f in folders], model))
        for folder in folders:
            assert result.metadata[folder].size == stat_path(folder).size


def test_enumeration_gives_up_on_a_directory_that_is_too_large():
    entries, truncated = enumerate_directory_limited("C:/Windows/WinSxS/Manifests", 25)
    assert len(entries) == 25
    assert truncated


def test_index_size_estimates_the_entry_count():
    model = calibrate(sample_directories("C:/Windows/System32", 24, seed=5))
    estimate = index_estimator(model)("C:/Windows/WinSxS/Manifests")
    assert estimate > 1000


def test_all_stat_plan_touches_every_path_once():
    model = fixed_model()
    paths = ["C:/tree/a/%d.txt" % i for i in range(5)]
    plan = all_stat_plan(paths, model)
    assert not plan.enumerate_dirs
    assert len(plan.stat_paths) == len(paths)
