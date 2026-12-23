@echo off
REM ============================================================
REM  Arranca el bot y lo reinicia solo si se cae.
REM  Dejá esta ventana abierta. Para frenarlo: Ctrl+C y responder S.
REM ============================================================
cd /d "%~dp0"
title Bot de trading

echo Verificando la configuracion antes de arrancar...
python -c "import config,sys; c=config.load_config(); p=config.validate_config(c); print('MODO REAL - DINERO DE VERDAD' if not c['testnet'] else 'Modo testnet (dinero de prueba)'); [print('  -',x) for x in p]; sys.exit(1 if p else 0)"
if errorlevel 1 (
    echo.
    echo La configuracion tiene problemas. Corregilos antes de arrancar.
    pause
    exit /b 1
)
echo.

:loop
echo [%date% %time%] Arrancando el bot...
python main.py
echo.
echo [%date% %time%] El bot se detuvo. Reintentando en 60 segundos...
echo (si lo frenaste vos, cerra esta ventana)
timeout /t 60 /nobreak
goto loop
