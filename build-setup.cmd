@echo off
cd /d "%~dp0"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /win32icon:guruauto.ico /resource:install.ps1,install.ps1 /out:GuruAuto-Setup.exe setup.cs && echo Built GuruAuto-Setup.exe
