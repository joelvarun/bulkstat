# bulkstat

Resolve file metadata for a set of Windows paths by the cheapest mix of per path queries and directory reads, with the cost of each primitive measured on the machine it runs on.

## The problem

Build systems, file watchers, test collectors and linters ask Windows about files one path at a time. On the machine in `docs/results.json` a single `GetFileAttributesEx` call costs **66.5 microseconds** warm, because each one walks the whole filter stack. The same attributes, size and timestamps come back at **3.16 microseconds per entry** when a directory is read in one call, and at **2.46 microseconds per record** when the volume index is read in bulk. That is a 21x spread for identical facts, and tools pay the expensive end of it by default.

The bulk primitives are not a free win either. Reading a directory to learn about two of its files means paying for every other entry in it, and directories are not uniform: `C:/Windows/WinSxS/Manifests` holds 31,550 entries while the 160 directories sampled to calibrate this run averaged 3.3. Checking 40 known paths inside that one directory costs 3.0 ms with per path queries and 141.0 ms if you enumerate it, a 57x penalty for the strategy that wins everywhere else. Committing to either primitive is unsafe, and nothing in the path set tells you which one you are in before you have paid.

## What it does

`bulkstat` takes a path set and returns the same metadata a per path loop would have returned.

1. **Calibrate.** A sample of directories, disjoint from the path set being scored, is used to measure the per query cost, the fixed and per entry cost of an enumeration, how each primitive scales with worker threads, and how many index bytes a directory entry occupies.
2. **Plan.** Paths are grouped by directory. Each directory independently takes whichever is cheaper: one query per wanted path, or one enumeration. On this machine the crossover sits at **1.54 wanted paths**, so a second wanted path in a directory already pays for reading all of it.
3. **Probe what a guess would cost.** A directory's entry count is not knowable before paying for part of it, and the prior is wrong by orders of magnitude on directories like `Manifests`. When the plan is going to ask about at least ten paths in one directory, it first asks the directory about itself: its NTFS index stream size divided by the measured bytes per entry estimates the entry count for the price of one query.
4. **Bound the damage when the guess is still wrong.** An enumeration is abandoned once it has spent half of what the per path queries would have cost. Whatever it returned is kept, and only the paths it did not reach are queried.
5. **Correct and verify.** A directory entry carries no size for a subdirectory, so paths that turn out to be directories are queried individually. The result is then compared field for field against one query per path.

## Why it is interesting

The usual framing of this problem is a rule of thumb ("prefer `scandir`"). It is actually a per directory decision against a cost model, and the model has to be measured rather than assumed, because the numbers that decide it are properties of the volume and its filter stack, not of the API:

- **The choice is provably optimal for a given model.** Directories do not interact: the cost of resolving directory A does not depend on how B was resolved. A plan can therefore only be improved by improving one directory's choice, so taking the cheaper option everywhere is optimal. The only genuine unknown is the entry count, which is what the probe and the abort budget are for. `plan.evaluate` scores a plan under the true directory sizes, so a guess can be priced against the clairvoyant plan: on seven of the eight path sets below the guessed plan **is** the clairvoyant plan, and on the eighth it costs 1.3 percent more.
- **The two primitives scale in opposite directions.** Measured on 16 logical processors, per path queries fall from 33.0 ms to 15.9 ms as workers go from 1 to 8, while directory enumeration bottoms out at 4 workers (15.7 ms) and is slower at 16 (19.9 ms) than at 1 (18.4 ms). A thread pool closes some of the gap the batch primitive opens, which is why the honest baseline here is a pooled one.
- **The two sources do not agree about everything.** Across the path sets, attributes, size, created and written match on every single file. Last access time differs on 4,230 of them, because NTFS last access updates are off by default and the two sources return different stale values. `bulkstat` reports that field and excludes it from the equality check instead of pretending the primitives are interchangeable.

## Architecture

FigJam board: https://www.figma.com/board/epBEXbyAXWg1o5RcBbWUws

The board shows the whole path: calibration feeding the cost model, the per directory decision with its index size probe, the bounded enumeration and its fallback, the directory correction pass, and the verification against a per path loop.

```mermaid
graph TD
  A["Path set"] --> B["Group by directory"]
  B --> C{"wanted paths x query cost vs enumeration cost"}
  C -->|"cheaper to query"| D["One query per path"]
  C -->|"cheaper to enumerate"| E["Enumerate once, bounded budget"]
  E -->|"budget exhausted"| F["Keep what returned, query the rest"]
  D --> G["Correct directory entries"]
  E --> G
  F --> G
  G --> H["Metadata identical to a per path loop"]
```

## Results

![Before vs After](docs/before_after.png)

The metric is wall clock to resolve metadata for an entire path set, planning included. The baseline is what tools actually do: one metadata query per path, shown both single threaded and on the pooled worker count that measured fastest (8). The third arm is the obvious batch strategy, enumerating every directory the path set touches. All four arms are interleaved and repeated three times and the best of each is reported, because this machine drifts over minutes. Every arm is checked field for field against a per path loop, and `identical` is true on all eight path sets.

| path set | paths | dirs | one query per path | pooled, 8 threads | enumerate every dir | bulkstat |
|---|---|---|---|---|---|---|
| esp-idf component tree | 23,818 | 3,313 | 1622.4 ms | 817.8 ms | 758.0 ms | **696.3 ms** |
| WinSxS manifests | 31,550 | 1 | 3151.6 ms | 1345.0 ms | **591.1 ms** | 600.4 ms |
| CMakeLists dirty check | 646 | 646 | 38.7 ms | 23.2 ms | 109.2 ms | **19.8 ms** |
| python site-packages | 1,494 | 171 | 82.5 ms | 43.5 ms | **41.4 ms** | 44.9 ms |
| matplotlib import trace | 328 | 40 | 22.2 ms | 11.2 ms | **11.1 ms** | 11.2 ms |
| package init markers | 78 | 78 | 5.2 ms | 4.2 ms | 12.9 ms | **4.2 ms** |
| WinSxS spot check | 40 | 1 | **2.5 ms** | 3.1 ms | 141.0 ms | 3.0 ms |
| System32 spot check | 24 | 1 | **1.4 ms** | 2.2 ms | 16.2 ms | 2.3 ms |

On the largest tree, 23,818 paths across 3,313 directories, resolution falls from 1622.4 ms to 696.3 ms, and that figure already includes 3,001 extra queries spent correcting directory sizes the index does not carry. The sharper result is the right hand panel. Measured against the best strategy for each path set, committing to per path queries costs up to 5.33x, committing to a pooled version of them costs up to 2.28x, and committing to enumeration costs up to **57.07x**, while the planned mix stays within 1.62x everywhere and is the outright fastest arm on three of the eight. The strategies that win big on one shape of path set are the ones that lose big on another, which is the argument for pricing the decision instead of picking a side.

## How to run

Windows only, Python 3.9 or newer. The library itself needs nothing outside the standard library.

```
git clone https://github.com/joelvarun/bulkstat
cd bulkstat
pip install -r requirements.txt

python -m pytest tests -q

python -m bulkstat "C:/Windows/System32/drivers" --verify --baseline
python -m bulkstat "C:/Windows/WinSxS/Manifests" --names "*.manifest" --verify

python examples/demo.py
python examples/make_chart.py
```

`examples/demo.py` recalibrates, runs every arm on every path set it finds on the machine, writes `docs/results.json`, and takes a few minutes. `examples/make_chart.py` redraws `docs/before_after.png` from that file. Every number in this README comes from those two scripts.

In code:

```python
from bulkstat import calibrate, sample_directories, resolve_paths

model = calibrate(sample_directories("C:/my/tree", 120))
result = resolve_paths(my_paths, model)
print(result.metadata[my_paths[0]].size, result.as_dict())
```

## Example output

```
> python -m bulkstat "C:/esp/esp-idf/components/esp_driver_gpio" --verify --baseline
46 paths in 9 directories
calibrated on 9 directories: 46.6 us per query, 76.7 us per enumeration plus 3.85 us per entry
enumerating pays from 2.1 wanted paths in a directory
plan: 7 directories enumerated, 3 paths queried directly, 0 enumerations abandoned
resolved 46 paths in 1.7 ms
one query per path: 2.6 ms (1.51x)
verified 46 paths against one query per path: identical=True, mismatches={'attributes': 0, 'size': 0, 'created': 0, 'written': 0, 'accessed': 18}
```

The cost model measured during the recorded run, from `docs/results.json`:

```json
{
 "stat_us": 66.513,
 "enum_fixed_us": 91.938,
 "enum_entry_us": 3.16,
 "mean_entries_per_dir": 3.3,
 "breakeven_paths_per_dir": 1.54,
 "stat_workers": 8,
 "enum_workers": 4,
 "stat_scaling_ms": {"1": 33.0, "2": 26.7, "4": 16.4, "8": 15.9, "16": 17.7},
 "enum_scaling_ms": {"1": 18.4, "2": 17.1, "4": 15.7, "8": 17.6, "16": 19.9},
 "index_bytes_per_entry": 585.1,
 "sample_dirs": 160
}
```

The third primitive is priced but not used for resolution: one pass over the volume index returned 201,270 records in 0.495 s, 2.46 microseconds each. It is the cheapest per record source on the machine and the reason a resident service should build a volume wide index, but rebuilding full paths from parent references costs more than it saves for a one shot path set, so `bulkstat` measures it and leaves it alone.

## Layout

```
bulkstat/primitives.py   ctypes wrappers for the three primitives, one Metadata record
bulkstat/calibrate.py    measures cost per query, per enumeration, per entry, per worker
bulkstat/plan.py         per directory decision, clairvoyant plan, plan scoring
bulkstat/resolve.py      executes a plan, bounded fallback, directory correction
bulkstat/verify.py       field for field comparison against one query per path
bulkstat/cli.py          python -m bulkstat <root> [--names GLOB] [--verify] [--baseline]
examples/demo.py         all arms on all path sets, writes docs/results.json
examples/make_chart.py   draws docs/before_after.png from that file
tests/                   planner, fallback and equivalence tests
```
