"""Check that the plan returns what a per path loop returns, field by field.

Two fields need saying out loud:

  size       a directory entry carries no size for a subdirectory, so bulkstat
             asks about those paths individually and reports how many it had to
  accessed   NTFS stops updating last access time by default, and the two
             sources then disagree about a stale value. It is reported, not
             trusted, and it is excluded from the equality check.
"""
from . import primitives

CHECKED_FIELDS = ("attributes", "size", "created", "written")
ALL_FIELDS = CHECKED_FIELDS + ("accessed",)


def compare(resolved, paths, fields=CHECKED_FIELDS):
    """Compare resolved metadata against one GetFileAttributesEx per path."""
    mismatches = {field: 0 for field in ALL_FIELDS}
    compared = 0
    missing = 0
    examples = []
    for path in paths:
        reference = primitives.stat_path(path)
        got = resolved.get(path)
        if reference is None or got is None:
            missing += 1
            continue
        compared += 1
        for field in ALL_FIELDS:
            if getattr(got, field) != getattr(reference, field):
                mismatches[field] += 1
                if field in fields and len(examples) < 5:
                    examples.append((path, field, getattr(got, field), getattr(reference, field)))
    checked_failures = sum(mismatches[field] for field in fields)
    return {
        "compared": compared,
        "missing": missing,
        "mismatches": mismatches,
        "checked_fields": list(fields),
        "checked_failures": checked_failures,
        "identical": checked_failures == 0,
        "examples": examples,
    }
