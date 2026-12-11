import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="idle-code-test-")
os.environ["IDLE_CODE_DATA"] = _tmp
os.environ["IDLE_CODE_HOME"] = _tmp
