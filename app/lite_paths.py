"""Standalone deployment state directory."""
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
STATE=Path(os.getenv('LITE_STATE_DIR',str(ROOT/'state'))).resolve()
STATE.mkdir(parents=True,exist_ok=True)
