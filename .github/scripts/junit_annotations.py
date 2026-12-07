"""Turn pytest JUnit XML failures into GitHub annotations (public, unlike job logs)."""

import sys
import xml.etree.ElementTree as ET


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


# GitHub keeps only 10 error annotations per step: one summary naming every
# failure, then details for the first nine.
_MAX_DETAILS = 9


def main(path: str, title: str) -> None:
    """Print a summary ``::error`` line, then one per failed test (up to the cap)."""
    failures = [
        (f"{case.get('classname')}::{case.get('name')}", problem)
        for case in ET.parse(path).iter("testcase")  # noqa: S314 (trusted, see above)
        for problem in (*case.iter("failure"), *case.iter("error"))
    ]
    if not failures:
        return
    names = "\n".join(name for name, _ in failures)
    print(f"::error title={title}: {len(failures)} failed::{_escape(names)}")
    for name, problem in failures[:_MAX_DETAILS]:
        detail = (problem.get("message") or "") + "\n" + (problem.text or "")[-1500:]
        print(f"::error title={title} {name}::{_escape(detail.strip())}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
