"""Member avatar pure parsing behavior tests."""

from __future__ import annotations

import unittest

from personai.desktop.member_avatar import _normalize_sheet_grid


class SheetGridParsingTest(unittest.TestCase):
    def test_missing_grid_uses_default(self) -> None:
        self.assertEqual(_normalize_sheet_grid(None), (8, 9))

    def test_valid_int_like_grid_is_used(self) -> None:
        self.assertEqual(_normalize_sheet_grid({"columns": "4", "rows": 2}), (4, 2))

    def test_invalid_values_fall_back_independently(self) -> None:
        self.assertEqual(_normalize_sheet_grid({"columns": "abc", "rows": 3}), (8, 3))
        self.assertEqual(_normalize_sheet_grid({"columns": 4, "rows": "bad"}), (4, 9))

    def test_zero_negative_and_bool_values_fall_back(self) -> None:
        self.assertEqual(_normalize_sheet_grid({"columns": 0, "rows": -1}), (8, 9))
        self.assertEqual(_normalize_sheet_grid({"columns": True, "rows": False}), (8, 9))

    def test_large_values_are_capped(self) -> None:
        self.assertEqual(_normalize_sheet_grid({"columns": 500, "rows": 999}), (64, 64))


if __name__ == "__main__":
    unittest.main()
