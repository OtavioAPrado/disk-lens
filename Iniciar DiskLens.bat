@echo off
cd /d "%~dp0"

where python >nul 2>&1
if %errorlevel%==0 (
    python app.py
    goto :end
)

where py >nul 2>&1
if %errorlevel%==0 (
    py -3 app.py
    goto :end
)

echo.
echo [ERRO] Python 3.10+ nao encontrado no sistema.
echo Baixe e instale em: https://www.python.org/downloads/
echo (Marque a opcao "Add Python to PATH" durante a instalacao)
echo.

:end
pause
