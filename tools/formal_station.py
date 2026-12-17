"""Persistent personal workspace. Never migrate or overwrite UAT data."""
import os
from pathlib import Path
import sys


def main():
    if not sys.flags.isolated or any(os.getenv(k) for k in ('TEAMLEAD_UAT','LLM_MOCK','TEAMLEAD_ISOLATED','TEAMLEAD_DEMO')):
        raise SystemExit('請以 python -I tools/formal_station.py 啟動，不沿用測試模式。')
    base=Path(os.environ['LOCALAPPDATA']).resolve()
    folder=base/'TeamLead-Public-v1'
    if folder.is_symlink() or folder.resolve()!=folder or (folder.exists() and getattr(folder.stat(),'st_file_attributes',0)&1024):
        raise SystemExit('正式資料目錄不可為連結。')
    root=Path(__file__).resolve().parents[1]
    os.environ.update(TEAMLEAD_FORMAL='1',TEAMLEAD_DATA_DIR=str(folder),PYTHON_DOTENV_DISABLED='1',
                      TEAMLEAD_NO_NOTIFY='1',TEAMLEAD_WORKER='embedded',MOODLE_URL='https://moodle.example.invalid')
    sys.path.insert(0,str(root))
    import db
    db.init_db()
    from core import course_catalog
    from web import server
    print('正式個人工作區（不含合成資料）:',folder)
    import background
    background.start_progress(folder)
    try: server.main(['--port','8661'])
    finally:
        background.stop_progress()
        course_catalog.close()

if __name__=='__main__': main()
