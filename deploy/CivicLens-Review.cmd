@echo off
title CivicLens - waiting for you
set KEY=%USERPROFILE%\Downloads\civiclens-test_key.pem
if not exist "%KEY%" (echo The key file civiclens-test_key.pem is not in your Downloads folder. & pause & exit /b 1)
echo Opening the private review desk. Leave this window open while you work.
echo.
echo In about a minute a line starting with http://127.0.0.1:8095 appears below.
echo Hold Ctrl and click it, or copy it into your browser. Then choose "Waiting for you".
echo Closing this window closes the desk. Your answers are saved as you go.
echo.
ssh -t -o ServerAliveInterval=20 -o ConnectTimeout=20 -o ExitOnForwardFailure=yes -L 8095:127.0.0.1:8095 -i "%KEY%" azureuser@68.210.185.103 "sudo -u civiclens env HOME=/tmp PYTHONUNBUFFERED=1 /opt/civiclens/venv/bin/python /opt/civiclens/src/review.py /var/lib/civiclens --port 8095"
echo.
echo The desk is closed.
pause
