"""Headless checker. Run on a schedule (see .github/workflows/check-overdue.yml)
so overdue emails go out even when nobody has the Streamlit app open."""
import sys

import core

if __name__ == "__main__":
    engine = core.get_engine()
    result = core.run_check(engine)
    print(result)
    sys.exit(1 if result["failed"] else 0)
