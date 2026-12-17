# Copyright 2026 Naotsun. Licensed under the MIT License.

"""
The "exactly one .uproject" rule, shared between launch_editor.py and exec.py.

Both tools act on "the UE project in this directory", and both need that
phrase to resolve to exactly one project: a directory with zero .uproject
files has no project to act on, and a directory with two or more makes the
project this tool acts on depend on directory listing order - which is not
the project the caller thinks they named. exec.py's own resolve_project_root()
established this rule first (Architecture Section 6.4); launch_editor.py's
find_uproject() originally picked the first match instead, silently landing
on an unrelated project's descriptor and engine association whenever a second
.uproject sat alongside the first.

This module carries no authentication-related word or value on purpose, for
the same reason uaip_launch_record.py states for itself: it is shared by
exec.py, the one tool in this set that puts a credential on the wire, and
keeping this module's own vocabulary free of that concern is what lets it be
read - and imported - without pulling in exec.py's threat model along with
it. It does not import exec.py, and exec.py's own resolve_project_root() is
not changed to call this module; each tool keeps the exit code and message
shape its own callers already expect (see find_single_uproject()'s docstring
for why the search result is returned rather than turned into either).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProjectRootResolution:
    """What was found while looking for the single .uproject under a directory.

    `matches` is populated whether or not the search succeeded, so a caller
    that wants to report "0 found" or "3 found: A, B, C" has the full list
    without searching again. `uproject_path` is None unless `matches` holds
    exactly one entry - the only case a caller may treat as resolved.
    """

    # Populated only when exactly one .uproject was found.
    uproject_path: Path | None

    # Every .uproject file found, sorted for the same reason exec.py's own
    # resolve_project_root() sorts its matches: the project a tool acts on
    # must not depend on directory listing order, not even in the message
    # that reports why resolution failed.
    matches: tuple[Path, ...]

    @property
    def ok(self) -> bool:
        """True when exactly one .uproject was found."""
        return self.uproject_path is not None


def find_single_uproject(directory: Path) -> ProjectRootResolution:
    """Search `directory` (non-recursively) for exactly one .uproject file.

    Returns a ProjectRootResolution rather than raising or exiting: the two
    current callers report a 0-match and a 2-or-more-match outcome through
    different mechanisms (exec.py raises its own InputRejected for
    resolve_project_root() to turn into exit code 2; launch_editor.py calls
    its own _fail(), which is exit code 2 by a different path and printed
    before any engine resolution has run). Deciding that shape here would
    force one of the two into the other's idiom for no benefit; the search
    itself is the only part actually shared.
    """
    matches = tuple(
        sorted(path for path in directory.glob("*.uproject") if path.is_file())
    )

    if len(matches) == 1:
        return ProjectRootResolution(uproject_path=matches[0], matches=matches)

    return ProjectRootResolution(uproject_path=None, matches=matches)
