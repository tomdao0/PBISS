@echo off
echo ============================================
echo   PBI Portal - Setup on New Machine
echo ============================================
echo.

cd /d "%~dp0"

:: --- Step 1: Check Python ---
echo [1/6] Checking Python...
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo ERROR: Python is not installed or not in PATH.
    echo Download from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during install.
    pause
    exit /b 1
)
python --version
echo.

:: --- Step 2: Create virtual environment ---
echo [2/6] Creating virtual environment...
if not exist "venv" (
    python -m venv venv
    echo Virtual environment created.
) else (
    echo Virtual environment already exists, skipping.
)
echo.

:: --- Step 3: Activate venv and install dependencies ---
echo [3/6] Installing dependencies...
call venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
echo.

:: --- Step 4: Setup .env ---
echo [4/6] Checking .env file...
if not exist ".env" (
    copy .env.example .env
    echo .env file created from .env.example
    echo.
    echo *** IMPORTANT: Open .env and fill in your actual values! ***
    echo    - SECRET_KEY
    echo    - AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
    echo    - PBI_WORKSPACE_ID
    echo    - SUPERADMIN_EMAIL, SUPERADMIN_PASSWORD
    echo.
    pause
) else (
    echo .env already exists, skipping.
)
echo.

:: --- Step 5: Database migration + data restore ---
echo [5/6] Running database migrations...
python manage.py migrate

echo.
echo Restoring data from backup...
if exist "data_backup.json" (
    python manage.py loaddata data_backup.json
    echo Data restored successfully.
) else (
    echo No data_backup.json found, creating superadmin instead...
    python manage.py create_superadmin
)
echo.

:: --- Step 6: Collect static files ---
echo [6/6] Collecting static files...
python manage.py collectstatic --noinput
echo.

echo ============================================
echo   Setup complete!
echo ============================================
echo.
echo To start the server, run:
echo   start.bat
echo   OR
echo   venv\Scripts\activate.bat
echo   python manage.py runserver 8080
echo.
echo Then open http://localhost:8080/auth/login/
echo.
pause
