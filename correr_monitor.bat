@echo off
REM ============================================================
REM  Vigila al bot: latido, posiciones sin stop, riesgo y
REM  divergencia contra la linea base del backtest.
REM  No usa credenciales: solo lee archivos locales.
REM ============================================================
cd /d "%~dp0"
title Monitor del bot

python monitor.py --watch --cada 600
pause
