# SPDX-License-Identifier: GPL-3.0-or-later
import sys

from simdesk.core.cli import build_parser, main
from simdesk.core.loop import run

if __name__ == "__main__":
    args = build_parser().parse_args()
    try:
        sys.exit(run(main(args)))
    except KeyboardInterrupt:
        print(file=sys.stderr)  # ends the line the terminal echoed ^C on
        sys.exit(130)
