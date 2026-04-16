@echo off
echo Removing Test/ folder from git history...
echo.

cd /d "%~dp0"

git filter-branch --force --index-filter "git rm -rf --cached --ignore-unmatch Test/" --prune-empty -- --all

echo.
echo Adding .gitignore and committing...
git add .gitignore
git commit -m "Add .gitignore, remove Test folder"

echo.
echo Pushing to GitHub...
git push

echo.
echo Done!
pause
