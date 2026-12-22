@echo off
chcp 65001 >nul
rem مراقب المواقع: يطلب من GitHub فحصًا الآن ويعرض سيره في هذه النافذة.
rem البوت يعمل على GitHub Actions وحده؛ هذه النافذة لا تفحص شيئًا من هذا الحاسوب.
setlocal
set REPO=abomhmmod/sitewatch
set WF=sitewatch.yml
title مراقب المواقع - فحص الآن على GitHub
where gh >nul 2>&1 || (
  echo أداة GitHub ^(gh^) غير مثبّتة. ثبّتها من https://cli.github.com ثمّ نفّذ مرّةً واحدة:  gh auth login
  pause & exit /b 1
)
rem رقم آخر تشغيلٍ قبل الطلب، فلا يُحسب القديم جديدًا
set OLD=
for /f "usebackq delims=" %%i in (`gh run list -R %REPO% -w %WF% -e workflow_dispatch -L 1 --json databaseId -q ".[0].databaseId"`) do set OLD=%%i
echo أطلب فحصًا على GitHub (%REPO%) ...
gh workflow run %WF% -R %REPO% || (
  echo فشل الطلب. إن لم تكن gh مسجّلة الدخول فنفّذ:  gh auth login
  pause & exit /b 1
)
echo أنتظر أن يبدأ GitHub التشغيل ...
set N=0
:find
timeout /t 5 /nobreak >nul
set RUN=
for /f "usebackq delims=" %%i in (`gh run list -R %REPO% -w %WF% -e workflow_dispatch -L 1 --json databaseId -q ".[0].databaseId"`) do set RUN=%%i
if defined RUN if not "%RUN%"=="%OLD%" goto found
set /a N+=1
if %N% LSS 12 goto find
echo قُبل الطلب، ولم يظهر التشغيل بعد دقيقة. تابعه في https://github.com/%REPO%/actions
pause & exit /b 1
:found
echo التشغيل %RUN%:  https://github.com/%REPO%/actions/runs/%RUN%
echo ^(مهمّة wake بعدها تنتظر عمدًا؛ هذه النافذة تتابع مهمّة الفحص وحدها.^)
echo.
set MISS=0
:loop
set ST=
for /f "usebackq delims=" %%s in (`gh run view %RUN% -R %REPO% --json jobs -q ".jobs[0].status"`) do set ST=%%s
if not defined ST goto miss
set MISS=0
echo   %time:~0,8%   مهمّة الفحص: %ST%
if "%ST%"=="completed" goto done
timeout /t 15 /nobreak >nul
goto loop
:miss
set /a MISS+=1
echo   %time:~0,8%   لم يردّ GitHub ^(%MISS% من 5^)
if %MISS% GEQ 5 (
  echo انقطع الاتّصال بـGitHub، والفحص ماضٍ هناك وحده. تابعه في الرابط أعلاه.
  pause & exit /b 1
)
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
  echo انتهت بالنتيجة: %RES%  -  افتح الرابط أعلاه واقرأ السطر الأحمر.
)
pause
