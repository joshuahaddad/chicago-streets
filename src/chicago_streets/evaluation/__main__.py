"""`python -m chicago_streets.evaluation`: the evaluation report for one service day (`report.main`)."""

import sys

from chicago_streets.evaluation.report import main

if __name__ == "__main__":
    sys.exit(main())
