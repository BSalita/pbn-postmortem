"""Audit 2026-12-03 P7: SQL errors and failed loads answer 422 with the reason, not a bare 500."""

import unittest

import duckdb
import polars as pl
from fastapi import HTTPException

import pbn_postmortem_api_server as api
import pbn_postmortem_service as service


class ApiErrorTests(unittest.TestCase):
    def test_sql_error_is_422_with_the_message(self) -> None:
        frame = pl.DataFrame({"Board": [1, 2]})
        with self.assertRaises(HTTPException) as caught:
            api._run(service.run_sql, frame, "SELECT NoSuchColumn FROM self")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("SQL error", caught.exception.detail)
        self.assertIn("NoSuchColumn", caught.exception.detail)

    def test_multiline_and_quoted_from_self_run(self) -> None:
        frame = pl.DataFrame({"Board": [1, 2]})
        for sql in ("SELECT Board\nFROM\n  self\nLIMIT 1", "SELECT Board FROM  self", 'SELECT Board FROM "self"',
                    "SELECT Board"):
            with self.subTest(sql=sql):
                self.assertTrue(service.run_sql(frame, sql, 5)["rows"])

    def test_refused_source_is_422_with_the_reason(self) -> None:
        with self.assertRaises(HTTPException) as caught:
            api._run(api._generate_isolated, "file:///etc/passwd.pbn")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("public http(s)", caught.exception.detail)
        self.assertNotIn("Traceback", caught.exception.detail)


if __name__ == "__main__":
    unittest.main()
