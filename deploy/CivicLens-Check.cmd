@echo off
title CivicLens form check
set KEY=%USERPROFILE%\Downloads\civiclens-test_key.pem
set OUT=%USERPROFILE%\Downloads\civiclens-result.txt
if not exist "%KEY%" (echo The key file civiclens-test_key.pem is not in your Downloads folder. & pause & exit /b 1)
echo This will UPDATE THE LIVE SERVER to the newest code on GitHub, then read the 6 test forms.
set /p GO=Type YES to continue: 
if /i not "%GO%"=="YES" (echo Nothing was changed. & pause & exit /b 0)
echo Connecting. This can take 15 minutes or more. Leave this window open.
echo.
powershell -NoProfile -Command "& ssh -o ServerAliveInterval=20 -o ConnectTimeout=20 -i $env:KEY azureuser@68.210.185.103 'sudo civiclens-update && sudo bash /opt/civiclens/src/deploy/formcheck.sh' 2>&1 | Tee-Object -FilePath $env:OUT; exit $LASTEXITCODE"
if errorlevel 1 (
  echo.
  echo FAILED. The update or the form check did not finish. Send me Downloads\civiclens-result.txt
  pause
  exit /b 1
)
echo.
echo Finished. The result is saved in Downloads as civiclens-result.txt
pause
