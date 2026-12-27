#!/usr/bin/env python3
"""Split the unittest suite into CI shards balanced by measured duration.

Hosted CI runs one matrix job per shard. Each job discovers the same suite the
canonical local command finds (`python3 -B -m unittest discover -s tests`),
assigns every test ID to exactly one shard, and runs only its own IDs. The
local command is unchanged and still runs everything.

  ci-test-shard.py run --shard N [--digest-file PATH]
                                   run shard N of SHARDS (verbose, like CI before)
  ci-test-shard.py plan            print each shard's test count and estimate
  ci-test-shard.py list --shard N  print shard N's test IDs
  ci-test-shard.py check-digests --digest-dir DIR
                                   verify every shard wrote the same IDs sha256

Assignment is deterministic: tests are taken heaviest first (ties by ID) and
each goes to the shard with the least estimated time so far. A test's weight is
the measured mean seconds per test of its file (WEIGHTS); a file not in the
table gets DEFAULT_WEIGHT. A stale table only unbalances shards; it never drops
a test, because the partition covers every discovered ID.

`run` fails when discovery finds no tests, when the partition does not cover
every discovered ID exactly once, or when the number of tests accounted for
(tests run plus class- and module-level SkipTest skips) differs from the number
assigned. Each shard prints (and optionally writes) the sha256 of its sorted
discovered ID list so the gate can verify every shard partitioned the same
suite. The workflow matrix must list 0..SHARDS-1; tests/test_ci_test_shard.py
checks that against .github/workflows/ci.yml.

Exit status: 0 when the shard passed, 1 when a test failed or a check above
failed, 2 for bad usage.
"""
import argparse
import hashlib
from pathlib import Path
import re
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
SHARDS = 8
DIGEST_RE = re.compile(r'^[0-9a-f]{64}$')

# Mean seconds per test, by test module: non-installer modules from hosted run
# 51949414982 (0a29f46f, ubuntu-26.04), and the four slimmed installer modules
# adjusted after moving branch cases to direct sourced-step tests (#132).
# Re-measure from a hosted run's per-test log timestamps when shards drift apart.
WEIGHTS = {
    'test_install_keyd': 3.20,
    'test_t3_install': 2.50,
    'test_brave': 2.00,
    'test_migration_offer': 1.80,
    'test_disk_tidy': 0.53,
    'test_syncthing': 0.51,
    'test_omarchy_plugins': 0.32,
    'test_git_credential': 0.27,
    'test_update': 0.20,
    'test_commit_guard': 0.13,
    'test_doctor': 0.12,
    'test_omarchy_feed_watch': 0.09,
    'test_tmp_on_disk': 0.08,
}
DEFAULT_WEIGHT = 0.05


def iter_tests(suite):
    """Yield the leaf test cases of a suite in discovery order."""
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from iter_tests(item)
        else:
            yield item


def discover(start_dir):
    """Return the discovered test cases, in the canonical command's order."""
    loader = unittest.TestLoader()
    return list(iter_tests(loader.discover(str(start_dir))))


def weight(test_id, weights=WEIGHTS, default=DEFAULT_WEIGHT):
    return weights.get(test_id.split('.', 1)[0], default)


def partition(test_ids, shards, weights=WEIGHTS, default=DEFAULT_WEIGHT):
    """Assign each unique test ID to one of `shards` lists, balanced by weight."""
    if shards < 1:
        raise ValueError('shards must be at least 1')
    ids = sorted(set(test_ids), key=lambda t: (-weight(t, weights, default), t))
    loads = [0.0] * shards
    out = [[] for _ in range(shards)]
    for test_id in ids:
        target = min(range(shards), key=lambda i: (loads[i], i))
        out[target].append(test_id)
        loads[target] += weight(test_id, weights, default)
    return out


def check_partition(test_ids, parts):
    """Raise when `parts` does not hold every ID in `test_ids` exactly once."""
    seen = {}
    for index, part in enumerate(parts):
        for test_id in part:
            if test_id in seen:
                raise AssertionError(f'{test_id} is in shard {seen[test_id]} and shard {index}')
            seen[test_id] = index
    missing = set(test_ids) - set(seen)
    extra = set(seen) - set(test_ids)
    if missing or extra:
        raise AssertionError(f'partition mismatch: missing {sorted(missing)}, extra {sorted(extra)}')


def suite_digest(test_ids):
    """Return the sha256 hex digest of the sorted discovered test IDs."""
    payload = '\n'.join(sorted(test_ids)).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def check_digests(directory, shards=SHARDS):
    """Verify every shard 0..shards-1 wrote the same valid sha256 digest."""
    root = Path(directory)
    digests = {}
    missing = []
    invalid = []
    for index in range(shards):
        path = root / f'shard-{index}.sha256'
        if not path.is_file():
            missing.append(str(index))
            continue
        value = path.read_text(encoding='utf-8').strip()
        if not DIGEST_RE.fullmatch(value):
            invalid.append(f'shard {index}: {value!r}')
            continue
        digests[index] = value
    if missing:
        raise AssertionError(f'missing shard digest files for shards: {", ".join(missing)}')
    if invalid:
        raise AssertionError(f'invalid shard digest(s): {", ".join(invalid)}')
    unique = set(digests.values())
    if len(unique) != 1:
        summary = ', '.join(f'shard {i}={d[:12]}' for i, d in sorted(digests.items()))
        raise AssertionError(f'shard discovered ID digests differ: {summary}')
    return next(iter(unique))


def fixture_skipped_count(cases, result):
    """Count test cases skipped by setUpModule or setUpClass SkipTest.

    unittest records a class- or module-level SkipTest as one _ErrorHolder in
    result.skipped instead of incrementing result.testsRun for each test in
    that class or module.
    """
    skipped_modules = set()
    skipped_classes = set()
    for test, _reason in result.skipped:
        if isinstance(test, unittest.TestCase):
            continue
        test_id = test.id()
        if test_id.startswith('setUpModule (') and test_id.endswith(')'):
            skipped_modules.add(test_id[len('setUpModule ('):-1])
        elif test_id.startswith('setUpClass (') and test_id.endswith(')'):
            skipped_classes.add(test_id[len('setUpClass ('):-1])
    if not skipped_modules and not skipped_classes:
        return 0
    return sum(
        1 for case in cases
        if case.__class__.__module__ in skipped_modules
        or f'{case.__class__.__module__}.{case.__class__.__qualname__}' in skipped_classes
    )


def shard_suite(cases, shard, shards):
    ids = [case.id() for case in cases]
    if not ids:
        raise AssertionError('discovery found no tests')
    if len(set(ids)) != len(ids):
        raise AssertionError('discovery returned a test ID twice')
    parts = partition(ids, shards)
    check_partition(ids, parts)
    mine = set(parts[shard])
    # Keep discovery order so each class's tests stay together.
    selected = [case for case in cases if case.id() in mine]
    return unittest.TestSuite(selected), parts, selected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('command', choices=['run', 'plan', 'list', 'check-digests'])
    parser.add_argument('--shard', type=int)
    parser.add_argument('--digest-file', help='write the discovered IDs sha256 to PATH (run only)')
    parser.add_argument('--digest-dir', help='directory of shard-N.sha256 files (check-digests only)')
    parser.add_argument('--shards', type=int, default=SHARDS, help=argparse.SUPPRESS)
    parser.add_argument('--start-dir', default=str(REPO / 'tests'), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.command in ('run', 'list') and args.shard is None:
        parser.error(f'{args.command} needs --shard')
    if args.shard is not None and not 0 <= args.shard < args.shards:
        parser.error(f'--shard must be 0..{args.shards - 1}')
    if args.command == 'check-digests':
        if not args.digest_dir:
            parser.error('check-digests needs --digest-dir')
        try:
            digest = check_digests(args.digest_dir, args.shards)
        except AssertionError as error:
            print(f'ci-test-shard: {error}', file=sys.stderr)
            return 1
        print(f'all {args.shards} shards matched discovered IDs sha256: {digest}')
        return 0

    cases = discover(args.start_dir)
    try:
        suite, parts, selected = shard_suite(cases, args.shard or 0, args.shards)
    except AssertionError as error:
        print(f'ci-test-shard: {error}', file=sys.stderr)
        return 1

    if args.command == 'plan':
        for index, part in enumerate(parts):
            estimate = sum(weight(t) for t in part)
            print(f'shard {index}: {len(part)} tests, about {estimate:.0f} s')
        print(f'total: {sum(len(p) for p in parts)} tests')
        return 0
    if args.command == 'list':
        print('\n'.join(case.id() for case in selected))
        return 0

    digest = suite_digest([case.id() for case in cases])
    if args.digest_file:
        Path(args.digest_file).write_text(f'{digest}\n', encoding='utf-8')
    expected = len(selected)
    print(
        f'shard {args.shard} of {args.shards}: {expected} of {len(cases)} tests '
        f'(ids sha256: {digest})',
        flush=True,
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        return 1
    fixture_skipped = fixture_skipped_count(selected, result)
    accounted = result.testsRun + fixture_skipped
    if accounted != expected:
        print(
            f'ci-test-shard: accounted for {accounted} tests '
            f'({result.testsRun} run, {fixture_skipped} fixture-skipped), '
            f'expected {expected}',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
