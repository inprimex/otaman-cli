"""What the installed command and a release's upgrade code agree on (design D1).

Outcomes and exit values are defined here and nowhere else.
"""

from __future__ import annotations

#: The hand-over this code speaks.
CONTRACT = 1
#: The hand-overs an installed command of this version can drive.
SUPPORTED = frozenset({1})

#: Done: installed and checked, or the read-only question was answered with no obstacle.
OK = 0
#: Refused. Nothing changed.
REFUSED = 1
#: The command line was wrong. Nothing changed.
USAGE = 2
#: The install or a check failed and the replaced release is back.
RETURNED = 3
#: The install or a check failed and the return failed too: the saved copy is named.
NOT_RETURNED = 4


class Refused(Exception):
    """Nothing was changed; the message says why."""
