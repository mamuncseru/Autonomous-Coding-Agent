"""Turn raw pytest output into something the agent can reason about.

This is the feedback signal for the whole loop, so it is parsed structurally rather
than scraped from the "1 failed, 2 passed" line. What the agent needs on a failed
attempt is: which tests failed, what kind of failure it was, and which line in the
repository raised — `-rA` gives exact node ids for every outcome, and the FAILURES
sections give the traceback each one came from.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

#: Longest traceback kept per failure. Tracebacks in large frameworks run to hundreds
#: of lines of internal frames; the informative part is the top and the tail.
MAX_TRACEBACK_CHARS = 3_000

#: How many failures are described in full when rendering for the model.
MAX_DETAILED_FAILURES = 5


class TestOutcome(str, Enum):
    # Names starting with "Test" are collected by pytest as test classes; these are
    # data types that happen to be about tests, so opt every one of them out.
    __test__ = False

    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"
    XFAIL = "xfail"
    XPASS = "xpass"


class FailureCategory(str, Enum):
    """Why the run is not green — the thing that decides what to try next."""

    NONE = "none"
    #: pytest could not even import the test module.
    COLLECTION_ERROR = "collection_error"
    IMPORT_ERROR = "import_error"
    SYNTAX_ERROR = "syntax_error"
    ASSERTION = "assertion"
    EXCEPTION = "exception"
    TIMEOUT = "timeout"
    NO_TESTS_RAN = "no_tests_ran"
    #: The sandbox itself failed; nothing can be concluded about the fix.
    SANDBOX_ERROR = "sandbox_error"
    UNKNOWN = "unknown"


#: Most structural first. A syntax error and a failing assertion in the same run means
#: the syntax error is the thing to report — fixing the assertion would be guesswork.
_CATEGORY_PRECEDENCE = (
    FailureCategory.SANDBOX_ERROR,
    FailureCategory.TIMEOUT,
    FailureCategory.COLLECTION_ERROR,
    FailureCategory.SYNTAX_ERROR,
    FailureCategory.IMPORT_ERROR,
    FailureCategory.EXCEPTION,
    FailureCategory.ASSERTION,
    FailureCategory.NO_TESTS_RAN,
    FailureCategory.UNKNOWN,
    FailureCategory.NONE,
)

_EXCEPTION_CATEGORIES = {
    "ImportError": FailureCategory.IMPORT_ERROR,
    "ModuleNotFoundError": FailureCategory.IMPORT_ERROR,
    "SyntaxError": FailureCategory.SYNTAX_ERROR,
    "IndentationError": FailureCategory.SYNTAX_ERROR,
    "TabError": FailureCategory.SYNTAX_ERROR,
    "AssertionError": FailureCategory.ASSERTION,
    "Failed": FailureCategory.ASSERTION,
}

#: pytest's own exit codes. 5 is "no tests were collected", which after an edit almost
#: always means the agent renamed or broke the file it was asked to fix.
EXIT_NO_TESTS_COLLECTED = 5

_SUMMARY_LINE = re.compile(
    r"^(?P<status>PASSED|FAILED|ERROR|XFAIL|XPASS)\s+(?P<target>\S+)(?:\s+-\s+(?P<message>.*))?$"
)
_SKIPPED_LINE = re.compile(r"^SKIPPED\s+(?:\[\d+\]\s+)?(?P<target>\S+)(?::\s*(?P<message>.*))?$")
#: Banners are mixed case — `FAILURES` but `short test summary info`.
_SECTION_HEADER = re.compile(r"^=+\s+(?P<title>[A-Za-z][A-Za-z ]+?)\s+=+$")
_FAILURE_HEADER = re.compile(r"^_{3,}\s*(?P<title>.*?)\s*_{3,}$")
_COLLECT_ERROR = re.compile(r"^ERROR collecting\s+(?P<path>\S+)")
#: pytest's per-failure footer, e.g. `calc/core.py:8: AssertionError`.
_LOCATION_LINE = re.compile(r"^(?P<file>[^\s:][^:]*):(?P<line>\d+):\s*(?P<exception>[\w.]+)\s*$")
#: The `E   AssertionError: assert 2 == 2.5` lines inside a traceback.
_ERROR_LINE = re.compile(r"^E\s+(?:(?P<exception>[A-Za-z_][\w.]*(?:Error|Exception|Warning|Failed))(?::\s*)?)?(?P<message>.*)$")

_STATUS_TO_OUTCOME = {
    "PASSED": TestOutcome.PASSED,
    "FAILED": TestOutcome.FAILED,
    "ERROR": TestOutcome.ERROR,
    "XFAIL": TestOutcome.XFAIL,
    "XPASS": TestOutcome.XPASS,
}


@dataclass(frozen=True)
class TestCase:
    """One test, and what happened to it."""

    __test__ = False

    node_id: str
    outcome: TestOutcome
    message: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome in (TestOutcome.FAILED, TestOutcome.ERROR)


@dataclass(frozen=True)
class Failure:
    """A failure with the detail needed to act on it."""

    node_id: str
    category: FailureCategory
    exception_type: str = ""
    message: str = ""
    file: str = ""
    line: int | None = None
    traceback: str = ""

    @property
    def location(self) -> str:
        if self.file and self.line:
            return f"{self.file}:{self.line}"
        return self.file or "unknown location"

    def render(self) -> str:
        head = f"{self.node_id} [{self.category.value}]"
        detail = f"  {self.exception_type}: {self.message}".rstrip(": ")
        where = f"  at {self.location}"
        body = f"\n{self.traceback}" if self.traceback else ""
        return f"{head}\n{detail}\n{where}{body}"


@dataclass(frozen=True)
class TestReport:
    """The parsed result of one test run."""

    __test__ = False

    exit_code: int
    duration_seconds: float
    cases: tuple[TestCase, ...] = ()
    failures: tuple[Failure, ...] = ()
    collection_errors: tuple[str, ...] = ()
    timed_out: bool = False
    infrastructure_error: str = ""
    raw_output: str = field(default="", repr=False)

    # ------------------------------------------------------------------- accounting

    @property
    def passed(self) -> tuple[str, ...]:
        return tuple(case.node_id for case in self.cases if case.outcome is TestOutcome.PASSED)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(case.node_id for case in self.cases if case.failed)

    @property
    def skipped(self) -> tuple[str, ...]:
        return tuple(case.node_id for case in self.cases if case.outcome is TestOutcome.SKIPPED)

    @property
    def usable(self) -> bool:
        """Whether this run says anything about the fix at all."""
        return not (self.timed_out or self.infrastructure_error)

    @property
    def green(self) -> bool:
        return self.usable and self.exit_code == 0 and not self.failed

    @property
    def category(self) -> FailureCategory:
        """The single most structural reason this run is not green."""
        if self.infrastructure_error:
            return FailureCategory.SANDBOX_ERROR
        if self.timed_out:
            return FailureCategory.TIMEOUT
        if self.collection_errors:
            return FailureCategory.COLLECTION_ERROR
        if self.green:
            return FailureCategory.NONE
        if self.exit_code == EXIT_NO_TESTS_COLLECTED:
            return FailureCategory.NO_TESTS_RAN

        categories = {failure.category for failure in self.failures}
        for candidate in _CATEGORY_PRECEDENCE:
            if candidate in categories:
                return candidate
        return FailureCategory.UNKNOWN

    def counts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for case in self.cases:
            tally[case.outcome.value] = tally.get(case.outcome.value, 0) + 1
        return tally

    # -------------------------------------------------------------------- rendering

    def headline(self) -> str:
        if self.infrastructure_error:
            return f"Test run could not complete: {self.infrastructure_error}"
        if self.timed_out:
            return f"Test run timed out after {self.duration_seconds:.0f}s"
        if not self.cases and not self.collection_errors:
            return f"No tests ran (pytest exit code {self.exit_code})"
        parts = [f"{count} {name}" for name, count in sorted(self.counts().items())]
        return f"{', '.join(parts)} in {self.duration_seconds:.1f}s"

    def render_for_model(self, max_failures: int = MAX_DETAILED_FAILURES) -> str:
        """The tool_result the agent reads after a test run."""
        lines = [self.headline()]

        if self.collection_errors:
            lines.append(
                "\nCollection failed — pytest could not import these files, so most "
                "tests never ran:"
            )
            lines.extend(f"  {path}" for path in self.collection_errors)

        if self.failures:
            shown = self.failures[:max_failures]
            lines.append(f"\n{len(self.failures)} failing test(s):")
            lines.extend(f"\n{failure.render()}" for failure in shown)
            if len(self.failures) > len(shown):
                lines.append(f"\n[... {len(self.failures) - len(shown)} more failures not shown]")
        elif not self.green and self.usable:
            # Nothing parsed cleanly — hand over the tail rather than claim to know why.
            tail = "\n".join(self.raw_output.splitlines()[-40:])
            lines.append(f"\nCould not parse the failure. Raw output tail:\n{tail}")

        if self.green:
            lines.append("\nAll tests passed.")
        return "\n".join(lines)


def _clip(text: str, limit: int = MAX_TRACEBACK_CHARS) -> str:
    """Keep the head and the tail of a traceback; the middle is framework frames."""
    text = text.strip("\n")
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    return f"{head}\n[... {len(text) - limit} characters of traceback omitted ...]\n{tail}"


def _categorise(exception_type: str, message: str) -> FailureCategory:
    if exception_type in _EXCEPTION_CATEGORIES:
        return _EXCEPTION_CATEGORIES[exception_type]
    if exception_type:
        return FailureCategory.EXCEPTION
    if "assert" in message.lower():
        return FailureCategory.ASSERTION
    return FailureCategory.UNKNOWN


def _split_sections(output: str) -> dict[str, list[str]]:
    """Group output lines by the `=== SECTION ===` banner they fall under."""
    sections: dict[str, list[str]] = {"": []}
    current = ""
    for line in output.splitlines():
        header = _SECTION_HEADER.match(line.strip())
        if header:
            current = header.group("title").strip().lower()
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def _parse_outcomes(summary_lines: list[str]) -> list[TestCase]:
    cases: list[TestCase] = []
    for raw in summary_lines:
        line = raw.strip()
        match = _SUMMARY_LINE.match(line)
        if match:
            cases.append(
                TestCase(
                    node_id=match.group("target"),
                    outcome=_STATUS_TO_OUTCOME[match.group("status")],
                    message=(match.group("message") or "").strip(),
                )
            )
            continue
        skipped = _SKIPPED_LINE.match(line)
        if skipped:
            cases.append(
                TestCase(
                    node_id=skipped.group("target"),
                    outcome=TestOutcome.SKIPPED,
                    message=(skipped.group("message") or "").strip(),
                )
            )
    return cases


def _parse_failure_blocks(lines: list[str]) -> dict[str, str]:
    """Split a FAILURES/ERRORS section into `title -> traceback` blocks."""
    blocks: dict[str, list[str]] = {}
    title: str | None = None
    for line in lines:
        header = _FAILURE_HEADER.match(line.strip())
        if header:
            title = header.group("title").strip()
            blocks.setdefault(title, [])
            continue
        if title is not None:
            blocks[title].append(line)
    return {name: "\n".join(body).strip("\n") for name, body in blocks.items()}


def _match_block(node_id: str, blocks: dict[str, str]) -> str:
    """Find the traceback belonging to a node id.

    pytest titles a failure block with the test's display name (`TestClass.test_method`)
    rather than its node id (`path.py::TestClass::test_method`), so they are matched by
    comparing the normalised tail.
    """
    if node_id in blocks:
        return blocks[node_id]
    tail = node_id.split("::", 1)[-1].replace("::", ".")
    for title, body in blocks.items():
        if title == tail or title.endswith(tail) or tail.endswith(title):
            return body
    return ""


def _extract_detail(traceback: str) -> tuple[str, str, str, int | None]:
    """Pull (exception_type, message, file, line) out of one traceback block."""
    exception_type = message = file = ""
    line_number: int | None = None

    for raw in traceback.splitlines():
        stripped = raw.strip()
        location = _LOCATION_LINE.match(stripped)
        if location:
            # The last such line is the frame that actually raised.
            file = location.group("file")
            line_number = int(location.group("line"))
            exception_type = location.group("exception")
            continue
        error = _ERROR_LINE.match(stripped)
        if error and not message:
            exception_type = exception_type or (error.group("exception") or "")
            message = (error.group("message") or "").strip()

    if not message:
        for raw in traceback.splitlines():
            if raw.strip().startswith("E "):
                message = raw.strip()[2:].strip()
                break
    return exception_type, message, file, line_number


def parse_pytest_output(
    output: str,
    *,
    exit_code: int,
    duration_seconds: float = 0.0,
    timed_out: bool = False,
    infrastructure_error: str = "",
) -> TestReport:
    """Parse one pytest run into a `TestReport`."""
    sections = _split_sections(output)
    cases = _parse_outcomes(sections.get("short test summary info", []))

    blocks: dict[str, str] = {}
    for name in ("failures", "errors"):
        blocks.update(_parse_failure_blocks(sections.get(name, [])))

    collection_errors: list[str] = []
    for title in blocks:
        collecting = _COLLECT_ERROR.match(f"ERROR collecting {title}" if title else "")
        if title.lower().startswith("error collecting"):
            collection_errors.append(title.split(None, 2)[-1])
        elif collecting and title.startswith("ERROR collecting"):  # pragma: no cover
            collection_errors.append(collecting.group("path"))
    # `ERROR path.py` in the short summary (no `::`) is also a collection failure.
    for case in cases:
        if case.outcome is TestOutcome.ERROR and "::" not in case.node_id:
            collection_errors.append(case.node_id)

    failures: list[Failure] = []
    for case in cases:
        if not case.failed:
            continue
        traceback = _match_block(case.node_id, blocks)
        exception_type, message, file, line_number = _extract_detail(traceback)
        message = message or case.message
        category = _categorise(exception_type, message)
        if "::" not in case.node_id:
            category = FailureCategory.COLLECTION_ERROR
        failures.append(
            Failure(
                node_id=case.node_id,
                category=category,
                exception_type=exception_type,
                message=message,
                file=file,
                line=line_number,
                traceback=_clip(traceback),
            )
        )

    return TestReport(
        exit_code=exit_code,
        duration_seconds=duration_seconds,
        cases=tuple(cases),
        failures=tuple(failures),
        collection_errors=tuple(dict.fromkeys(collection_errors)),
        timed_out=timed_out,
        infrastructure_error=infrastructure_error,
        raw_output=output,
    )
