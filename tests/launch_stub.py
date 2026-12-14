"""A launch stub for the observer tests. It takes the place of `telos-experiment experiment`.

`python launch_stub.py --log <file> <manifest> --output-root <root>` appends its arguments to
the log as one JSON line and exits 0. It starts nothing.
"""

import json
import sys

log = sys.argv[sys.argv.index("--log") + 1]
rest = [a for i, a in enumerate(sys.argv[1:]) if a != "--log" and sys.argv[i] != "--log"]
with open(log, "a", encoding="utf-8") as stream:
    stream.write(json.dumps(rest) + "\n")
