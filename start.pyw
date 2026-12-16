from pathlib import Path
import runpy
from folder_runtime import prepare
prepare()
runpy.run_path(str(Path(__file__).parent / 'launcher.pyw'), run_name='__main__')
