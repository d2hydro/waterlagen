@echo off
setlocal
set "PROEF_TAG=%~1"
set "WATERLAGEN_DATASTORE="
if exist "%~dp0.datastore" set "WATERLAGEN_DATASTORE=%~dp0.datastore"

pushd "%~dp0" || exit /b 1

rem Verwijder de actieve ontwikkelomgeving voordat Pixi de productieomgeving activeert.
powershell -NoLogo -NoProfile -Command ^
    "$prefix = $env:CONDA_PREFIX; if ($prefix) {" ^
    "    $env:Path = ($env:Path -split ';' | Where-Object { $_ -ne $prefix -and $_ -notlike ($prefix + '\*') }) -join ';';" ^
    "    Get-ChildItem Env: | Where-Object Name -Match '^(CONDA_|PIXI_(PROJECT_|WORKSPACE_|ENVIRONMENT_|IN_SHELL|PROMPT)|GDAL_(DATA|DRIVER_PATH)$|PROJ_(DATA|LIB|NETWORK)$|SSL_CERT_(DIR|FILE)$)' | Remove-Item;" ^
    "};" ^
    "Remove-Item Env:PYTHONPATH, Env:PYTHONHOME -ErrorAction SilentlyContinue;" ^
    "$env:PYTHONNOUSERSITE = '1'; $env:PYTHONSAFEPATH = '1';" ^
    "if (-not (Get-Command pixi -ErrorAction SilentlyContinue)) { Write-Error 'Pixi ontbreekt op PATH.'; exit 1 };" ^
    "$tags = @(); if ($env:PROEF_TAG) { $tags += $env:PROEF_TAG };" ^
    "& pixi exec --spec python=3.13 -- python -I production/select_trial.py @tags; exit $LASTEXITCODE"
set "PROEF_EXITCODE=%ERRORLEVEL%"
popd
exit /b %PROEF_EXITCODE%
