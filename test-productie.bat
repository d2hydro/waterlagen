@echo off
setlocal
set "PROEF_BOUNDS=101000 425000 109000 430000"
set "PROEF_RUN_ID=wswo-dordrecht-proef"
set "WATERLAGEN_DATASTORE=%~dp0.datastore"

pushd "%~dp0" || exit /b 1

rem Verwijder de actieve ontwikkelomgeving voordat Pixi de productieomgeving activeert.
powershell -NoLogo -NoProfile -Command ^
    "$prefix = $env:CONDA_PREFIX; if ($prefix) {" ^
    "    $env:Path = ($env:Path -split ';' | Where-Object { $_ -ne $prefix -and $_ -notlike ($prefix + '\*') }) -join ';';" ^
    "    Get-ChildItem Env: | Where-Object Name -Match '^(CONDA_|PIXI_(PROJECT_|WORKSPACE_|ENVIRONMENT_|IN_SHELL|PROMPT)|GDAL_(DATA|DRIVER_PATH)$|PROJ_(DATA|LIB|NETWORK)$|SSL_CERT_(DIR|FILE)$)' | Remove-Item;" ^
    "};" ^
    "Remove-Item Env:PYTHONPATH, Env:PYTHONHOME -ErrorAction SilentlyContinue;" ^
    "$env:PYTHONNOUSERSITE = '1'; $env:PYTHONSAFEPATH = '1';" ^
    "$bounds = $env:PROEF_BOUNDS -split '\s+';" ^
    "if (-not (Get-Command pixi -ErrorAction SilentlyContinue)) { Write-Error 'Pixi ontbreekt op PATH.'; exit 1 };" ^
    "& pixi run --locked --manifest-path production/pixi.toml python -I production/proefproductie.py --bounds @bounds --run-id $env:PROEF_RUN_ID; exit $LASTEXITCODE"
set "PROEF_EXITCODE=%ERRORLEVEL%"
popd
exit /b %PROEF_EXITCODE%
