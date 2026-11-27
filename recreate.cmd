@echo off
set NSSM=C:\nssm\win64\nssm.exe\nssm-2.24\win64\nssm.exe
set SVC=AgenticQuoteValidation_DEV
set APPDIR=C:\Users\EVCO_Admin\Documents\AgenticQuoteValidation_DEV

"%NSSM%" install %SVC% "%APPDIR%\.venv\Scripts\python.exe"
"%NSSM%" set %SVC% AppParameters "-m uvicorn app.main:app --host 0.0.0.0 --port 8000"
"%NSSM%" set %SVC% AppDirectory "%APPDIR%"
"%NSSM%" set %SVC% AppStdout "C:\Logs\AgenticQuoteValidation_DEV_stdout.log"
"%NSSM%" set %SVC% AppStderr "C:\Logs\AgenticQuoteValidation_DEV_stderr.log"
"%NSSM%" set %SVC% DisplayName "AgenticQuoteValidation_DEV"
"%NSSM%" set %SVC% Start SERVICE_AUTO_START

echo Done. Service %SVC% created.