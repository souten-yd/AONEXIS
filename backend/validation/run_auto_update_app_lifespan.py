"""Run only the in-memory ASGI lifecycle check in a fresh guarded process.

Use: python -I backend/validation/run_auto_update_app_lifespan.py
Not in default tests/ because the full suite keeps a shared session TestClient
alive; global callback mocks must not touch that concurrent application's tasks.
"""
import os, sys, tempfile
from pathlib import Path
root=Path(__file__).resolve().parents[2]
sys.dont_write_bytecode=True
tmp=Path(tempfile.mkdtemp(prefix="aonexis-updater-app-check-",dir="/tmp")).resolve()
home=tmp/"home"; home.mkdir()
os.chdir(root/"backend")
sys.path.insert(0,str(root/"backend"))
os.environ.clear()
os.environ.update(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                 TMPDIR=str(tmp), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                 CONTROL_DECK_ISOLATED="1", CONTROL_DECK_NO_MACHINE_TASKS="1",
                 CONTROL_DECK_CONFIG=str(tmp/"config.yaml"), CONTROL_DECK_DB_URL=f"sqlite:///{tmp}/test.db")
(tmp/"config.yaml").write_text(f"data_dir: {tmp}/data\nserver:\n  host: 127.0.0.1\n")
denials=[]
def fail(evt,args):
    denials.append(evt); raise AssertionError(f"guard denied {evt}")
def audit(evt,args):
    if evt in ("socket.connect","socket.bind","socket.getaddrinfo","socket.gethostbyname","socket.gethostbyaddr","socket.sendto",
               "subprocess.Popen","os.system","os.posix_spawn","os.fork"):
        fail(evt,args)
    if evt=="sqlite3.connect" and args[0]!=":memory:" and not Path(args[0]).resolve().is_relative_to(tmp):
        fail(evt,args)
    if evt=="open":
        path,_,flags=args
        if not isinstance(path,int) and flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
            if os.fsdecode(path)!="/dev/null" and not Path(os.fsdecode(path)).resolve().is_relative_to(tmp):
                fail(evt,args)
sys.addaudithook(audit)


# The module otherwise probes installed amd-smi help while importing.
# Present an inert no-AMD fixture, rather than allowing hardware commands.
real_is_file=Path.is_file
Path.is_file=lambda p: False if str(p)=="/usr/bin/amd-smi" else real_is_file(p)

import pytest
rc=pytest.main(["-q","-p","no:cacheprovider","--basetemp",str(tmp/"pytest"),"validation/test_auto_update_app_lifespan.py"])
print("GUARD denied attempts:",denials)
sys.exit(40 if denials else rc)
