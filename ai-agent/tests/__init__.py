"""ให้ test import โมดูลใน app/ ได้ — รันจากโฟลเดอร์ ai-agent: python -m unittest discover -s tests -t ."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "app"))
