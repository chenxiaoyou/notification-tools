"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

from notifier import daily as d


class TestRun(unittest.TestCase):
    def test_runs_byr_then_hot_and_passes_flags(self):
        calls = []

        def byr(dry_run=False):
            calls.append(("byr", dry_run))

        def hot(dry_run=False, force=False):
            calls.append(("hot", dry_run, force))

        with patch.object(d.byr_hot, "run", side_effect=byr), \
             patch.object(d.globalhot, "run", side_effect=hot):
            rc = d.run(dry_run=True, force=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [("byr", True), ("hot", True, True)])

    def test_byr_failure_does_not_stop_hot(self):
        with patch.object(d.byr_hot, "run", side_effect=RuntimeError("RSS 挂了")), \
             patch.object(d.globalhot, "run", return_value=0) as hot:
            rc = d.run()
        self.assertEqual(rc, 1)
        hot.assert_called_once()

    def test_hot_failure_is_reported(self):
        with patch.object(d.byr_hot, "run", return_value=0), \
             patch.object(d.globalhot, "run", side_effect=RuntimeError("所有数据源均未取到数据")):
            rc = d.run()
        self.assertEqual(rc, 1)

    def test_nonzero_exit_code_is_propagated(self):
        with patch.object(d.byr_hot, "run", return_value=0), \
             patch.object(d.globalhot, "run", return_value=1):
            self.assertEqual(d.run(), 1)

    def test_all_ok_returns_zero(self):
        with patch.object(d.byr_hot, "run", return_value=0), \
             patch.object(d.globalhot, "run", return_value=0):
            self.assertEqual(d.run(), 0)


if __name__ == "__main__":
    unittest.main()
