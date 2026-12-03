@echo off
chcp 65001 >nul
rem SiteWatch: يطلب من GitHub فحصًا الآن ويعرض سيره في هذه النافذة.
rem البوت يعمل على GitHub Actions وحده؛ هذه النافذة لا تفحص شيئًا من هذا الحاسوب.
setlocal
set REPO=abomhmmod/sitewatch
set WF=sitewatch.yml
title SiteWatch - فحص الآن على GitHub
where gh >nul 2>&1 || (
  echo أداة GitHub ^(gh^) غير مثبّتة. ثبّتها من https://cli.github.com ثمّ نفّذ مرّةً واحدة:  gh auth login
  pause & exit /b 1
)
echo أطلب فحصًا على GitHub (%REPO%) ...
gh workflow run %WF% -R %REPO% || (
  echo فشل الطلب. إن لم تكن gh مسجّلة الدخول فنفّذ:  gh auth login
  pause & exit /b 1
)
echo أنتظر أن يبدأ GitHub التشغيل ...
timeout /t 10 /nobreak >nul
set RUN=
for /f "usebackq delims=" %%i in (`gh run list -R %REPO% -w %WF% -e workflow_dispatch -L 1 --json databaseId -q ".[0].databaseId"`) do set RUN=%%i
if not defined RUN (
  echo لم أجد التشغيل. افتح https://github.com/%REPO%/actions
  pause & exit /b 1
)
echo التشغيل %RUN%:  https://github.com/%REPO%/actions/runs/%RUN%
echo (مهمّة wake بعدها تنتظر 60 دقيقة عمدًا؛ هذه النافذة تتابع مهمّة الفحص وحدها.)
echo.
:loop
set ST=
for /f "usebackq delims=" %%s in (`gh run view %RUN% -R %REPO% --json jobs -q ".jobs[0].status"`) do set ST=%%s
echo   %time:~0,8%   مهمّة الفحص: %ST%
if "%ST%"=="completed" goto done
timeout /t 15 /nobreak >nul
goto loop
:done
set RES=
for /f "usebackq delims=" %%c in (`gh run view %RUN% -R %REPO% --json jobs -q ".jobs[0].conclusion"`) do set RES=%%c
echo.
gh run view %RUN% -R %REPO%
echo.
if "%RES%"=="success" (
  echo انتهى الفحص بنجاح. الجديد، إن وُجد، أُرسل إلى تيليغرام.
) else (
  echo انتهت مهمّة الفحص بالنتيجة: %RES%  -  افتح الرابط أعلاه واقرأ السطر الأحمر.
)
pause
