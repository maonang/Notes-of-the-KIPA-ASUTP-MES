@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
"%ROOT%data\module\Python314\pythonw.exe" "%ROOT%main.py" %*
