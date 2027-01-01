"""Load the Firecrawl pricing-monitor example tests into the repo test suite."""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.join(os.path.dirname(HERE), "examples", "firecrawl-pricing-monitor")
TEST_FILE = os.path.join(EXAMPLE, "tests", "test_monitor.py")

if EXAMPLE not in sys.path:
    sys.path.insert(0, EXAMPLE)


def load_tests(loader, tests, pattern):
    spec = importlib.util.spec_from_file_location("firecrawl_pricing_monitor_tests", TEST_FILE)
    if spec is None or spec.loader is None:
        raise ImportError("could not load %s" % TEST_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return loader.loadTestsFromModule(module)
