"""
Root launcher — delegates to backend/main.py
Run from the project root:  python main.py <command> [options]
"""
import runpy
import sys
from pathlib import Path

# Add backend to path so all sibling imports inside backend/ work
backend = Path(__file__).parent / "backend"
sys.path.insert(0, str(backend))
sys.path.insert(0, str(Path(__file__).parent / "android_capture"))
sys.path.insert(0, str(Path(__file__).parent / "models"))

runpy.run_path(str(backend / "main.py"), run_name="__main__")
