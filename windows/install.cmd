@echo off
rem Voice Notes: install from this folder.  install.cmd [-Check] [-Yes] [-NoLlm]
rem (install.ps1 is UTF-8 without BOM; Windows PowerShell 5.1 needs to be told so)
setlocal
cd /d "%~dp0.."
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$global:LASTEXITCODE = 0; & ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path (Get-Location) 'windows\install.ps1')))) -Here %*; exit $global:VnExit"
set CODE=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %CODE%
