#!/usr/bin/env python3
"""Runs all tests, several at a time. They never touch a monitor.

  python3 run_tests.py            all tests
  python3 run_tests.py -k dump    only test classes with "dump" in the name

Most tests need the private dumps of both monitors in ../fw and are skipped without them.
"""

import argparse
import concurrent.futures
import os
import subprocess
import sys
import time
import unittest

from lgmonitor.models import MODELS
from lgmonitor.package_builder import standard_package
from tests.support import HAVE_DUMPS


def test_classes():
    """Names of all test classes, such as tests.test_patch.PatchTest_27GP950."""
    names = set()
    folder = os.path.dirname(os.path.abspath(__file__))
    pending = [unittest.defaultTestLoader.discover("tests", top_level_dir=folder)]
    while pending:
        item = pending.pop()
        if isinstance(item, unittest.TestSuite):
            pending.extend(item)
        else:
            names.add("%s.%s" % (type(item).__module__, type(item).__qualname__))
    return sorted(names)


def run_class(name):
    start = time.time()
    command = [sys.executable, "-m", "unittest", name]
    result = subprocess.run(command, capture_output=True, text=True)
    return name, result.returncode == 0, result.stderr, time.time() - start


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-k", default="", metavar="TEXT", help="only classes with this text")
    parser.add_argument("-j", type=int, default=max(1, (os.cpu_count() or 2) - 2), metavar="N")
    args = parser.parse_args()
    os.chdir(os.path.dirname(os.path.abspath(__file__)))

    if HAVE_DUMPS:  # once, before several tests need the same package
        for model in MODELS.values():
            for with_light_command in (True, False):
                standard_package(model, with_light_command)
    else:
        print("The private dumps are missing, so most tests are skipped.")

    names = [name for name in test_classes() if args.k.lower() in name.lower()]
    failures = 0
    with concurrent.futures.ThreadPoolExecutor(args.j) as pool:
        for future in concurrent.futures.as_completed(pool.submit(run_class, n) for n in names):
            name, passed, output, seconds = future.result()
            failures += not passed
            print("%s %5.1f s  %s" % ("ok    " if passed else "FAILED", seconds, name), flush=True)
            if not passed:
                print(output)
    print("%d of %d test classes passed" % (len(names) - failures, len(names)))
    return 1 if failures or not names else 0


if __name__ == "__main__":
    sys.exit(main())
