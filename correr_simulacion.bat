@echo off
REM ============================================================
REM  Simulacion con precios reales y ordenes ficticias.
REM  No usa claves ni dinero. Deja esta ventana abierta.
REM  Para frenarla: Ctrl+C.
REM ============================================================
cd /d "%~dp0"
title Simulacion del bot

python simulador.py
pause
