@echo off
setlocal
cd /d "%~dp0"
set "PATH=%CD%\.venv\Scripts;%PATH%"
set "PYTHONPATH=%CD%\src\python"
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.ps1 first.
  exit /b 1
)
where cmake >nul 2>nul || (
  echo CMake was not found. Run setup.ps1 or install CMake 3.25+.
  exit /b 1
)
where cl >nul 2>nul || (
  echo MSVC compiler was not found. Open a Visual Studio 2022 x64 Native Tools prompt.
  exit /b 1
)
cmake -S . -B build\native -G Ninja -DCMAKE_BUILD_TYPE=Release -DPython_EXECUTABLE="%CD%\.venv\Scripts\python.exe" -Dpybind11_DIR="%CD%\.venv\Lib\site-packages\pybind11\share\cmake\pybind11"
if errorlevel 1 exit /b %errorlevel%
cmake --build build\native --config Release
if errorlevel 1 exit /b %errorlevel%
".venv\Scripts\python.exe" -m pytest
exit /b %errorlevel%
