@echo off
setlocal
if defined GOOGLE_FLOW_HOME (
    set "PROFILE_DIR=%GOOGLE_FLOW_HOME%\profile"
) else (
    set "PROFILE_DIR=%USERPROFILE%\.google_flow_submit\profile"
)
if not exist "%PROFILE_DIR%" mkdir "%PROFILE_DIR%"

set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=C:\Program Files\Microsoft\Edge\Application\msedge.exe"

if not exist "%CHROME_EXE%" (
    echo [ERROR] Google Chrome or Edge not found.
    pause
    exit /b 1
)

echo ========================================================
echo  Google Flow Persistent Profile Login
echo  Profile: %PROFILE_DIR%
echo  1. Sign in with your Google AI Ultra account
echo  2. Open Google Flow and enter any project
echo  3. Close the browser window when done
echo ========================================================
start "" "%CHROME_EXE%" --user-data-dir="%PROFILE_DIR%" --no-first-run --no-default-browser-check --new-window -- "https://flow.google.com/"
endlocal
