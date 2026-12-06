@echo off
setlocal
set "PYTHONPATH=%~dp0..\work\vofa-monitor\deps;%~dp0..\work\vofa-monitor\wheels\pyserial-3.5-py2.py3-none-any.whl"
py -3.12 -B "%~dp0monitor.py"
if errorlevel 1 pause
