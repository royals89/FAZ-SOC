import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The pipeline tests drive the real collector code end to end.
for p in (ROOT, ROOT.parent / "collector", ROOT.parent / "collector" / "tests"):
    sys.path.insert(0, str(p))
