from pathlib import Path
import sys
BASE = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
VERSION = (BASE / 'VERSION').read_text(encoding='utf-8').strip()
APP_VERSION = '' + VERSION
