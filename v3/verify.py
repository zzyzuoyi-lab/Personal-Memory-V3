"""Run the local acceptance suite without accessing production memory."""
from pathlib import Path
import unittest

if __name__=="__main__":
    suite=unittest.defaultTestLoader.discover(str(Path(__file__).with_name("tests")),pattern="test_*.py")
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
