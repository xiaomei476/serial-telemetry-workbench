import ctypes
import sys
import traceback
from pathlib import Path


project = Path(__file__).resolve().parents[1]
work = project / "work" / "vofa-monitor"
serial_wheel = work / "wheels" / "pyserial-3.5-py2.py3-none-any.whl"
dependencies = work / "deps"
sys.dont_write_bytecode = True
sys.path.insert(0, str(project / "source"))
if dependencies.is_dir():
    sys.path.insert(1, str(dependencies))
if serial_wheel.is_file():
    sys.path.append(str(serial_wheel))

try:
    from monitor import main

    main()
except Exception as error:
    details = str(error) or type(error).__name__
    try:
        work.mkdir(parents=True, exist_ok=True)
        log = work / "startup-error.log"
        log.write_text(traceback.format_exc(), encoding="utf-8")
        details += f"\n\n日志：{log}"
    except OSError:
        pass
    ctypes.windll.user32.MessageBoxW(None, details, "遥测台启动失败", 0x10)
    raise SystemExit(1) from None
