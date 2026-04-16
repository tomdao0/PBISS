@echo off
echo Starting PBI Portal on http://localhost:8080
echo.
cd /d "%~dp0"
python manage.py runserver 8080
pause
