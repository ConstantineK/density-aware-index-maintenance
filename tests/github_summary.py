"""Render unittest outcomes in the GitHub Actions run summary."""

import os
import time
import unittest
from collections import Counter
from html import escape
from pathlib import Path


def label(test_id):
    name, separator, subtest = test_id.partition(" ")
    method = name.rsplit(".", 1)[-1]
    if not method.startswith("test_"):
        return test_id
    readable = method.removeprefix("test_").replace("_", " ").capitalize()
    return readable + separator + subtest


class SummaryResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.executed = {}

    def startTest(self, test):
        super().startTest(test)
        self.executed[test.id()] = time.monotonic()

    def stopTest(self, test):
        self.executed[test.id()] = time.monotonic() - self.executed[test.id()]
        super().stopTest(test)

    def markdown(self):
        errors = Counter(test.id().split(" ", 1)[0] for test, _ in self.errors)
        failures = Counter(test.id().split(" ", 1)[0] for test, _ in self.failures)
        skipped = Counter(test.id() for test, _ in self.skipped)
        skipped_subtests = Counter(test.id().split(" ", 1)[0] for test, _ in self.skipped
                                   if test.id() not in self.executed)
        totals = Counter()
        rows = []
        for test_id, duration in self.executed.items():
            if errors[test_id]:
                status = "Error"
            elif failures[test_id]:
                status = "Failed"
            elif skipped[test_id]:
                status = "Skipped"
            elif skipped_subtests[test_id]:
                status = "Passed with skips"
            else:
                status = "Passed"
            totals[status] += 1
            rows.append(f"| {label(test_id)} | {status} | {duration:.2f} s |")

        lines = ["## SQL Server integration tests", ""]
        lines.append(f"**{'Passed' if self.wasSuccessful() else 'Failed'}** · "
                     f"{self.testsRun} test methods ran.")
        if rows:
            counts = " · ".join(f"{count} {status.lower()}" for status, count in totals.items())
            lines += ["", counts, "", "| Test | Result | Time |", "| --- | --- | ---: |", *rows]
        if self.skipped:
            lines += ["", "### Skipped cases", ""]
            lines.extend(f"- {escape(label(test.id()))} — {escape(reason)}"
                         for test, reason in self.skipped)
        problems = self.failures + self.errors
        if problems:
            lines += ["", "### Failures and errors", ""]
            lines.extend(f"- {escape(label(test.id()))}" for test, _ in problems[:10])
            if len(problems) > 10:
                lines.append(f"- {len(problems) - 10} more cases in the test step log.")
            lines += ["", "Open **Run SQL Server integration tests** for assertions, SQL errors, "
                      "and server logs."]
        return "\n".join(lines) + "\n"


class SummaryRunner(unittest.TextTestRunner):
    resultclass = SummaryResult

    def run(self, test):
        result = super().run(test)
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            summary.write(result.markdown())
        return result
