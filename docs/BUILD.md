# Build

1. Install Python 3.11 x64 and Visual Studio 2022 Build Tools with **Desktop development with C++**, x64 MSVC, CMake tools, and Windows 10 SDK 10.0.19041. The official workload/components are documented by [Microsoft](https://learn.microsoft.com/en-us/visualstudio/install/workload-component-id-vs-build-tools?view=visualstudio).
2. In PowerShell, run `Set-ExecutionPolicy -Scope Process Bypass` if required, then `./setup.ps1`.
3. Open **x64 Native Tools Command Prompt for VS 2022** (or Developer PowerShell), activate `.venv`, then run `build.bat`.
4. Run `run.bat`.

## Create the executable distribution

After the native backend has been built, run `powershell -ExecutionPolicy Bypass -File package.ps1`. This creates the standalone `dist/USB-Turbo-Transfer.exe`. The GUI starts isolated WPD helper processes through the same executable. The package script pins PyInstaller 6.22.3 and installs it into `.venv` when it is not already present.

The equivalent preset workflow, from the same activated x64 developer prompt, is `cmake --preset windows-x64-release` followed by `cmake --build --preset windows-x64-release`. The preset resolves Python and pybind11 from the project `.venv`.

`scripts/diagnostics.ps1` reports OS/PnP and application-level WPD enumeration without opening storage. `scripts/benchmark.ps1` wraps the Python buffer-size benchmark for an existing dataset folder.

The setup script requires a 64-bit Python 3.11 interpreter, installs the exact Python package versions in `requirements.lock.txt` into the project `.venv`, and does not install Python packages globally. It stops if venv creation or pip installation fails. The native build expects MSVC and Windows SDK to already be installed. A system-level Visual Studio installation is not performed silently by this script. `run.bat` checks that the Python 3.11 native WPD module exists and prints the required build step instead of launching into a predictable import failure.

## Build validation

`build.bat` checks the toolchain, configures x64 CMake/Ninja, builds the `_wpd_backend` module, then runs the unit suite. CMake/Ninja are installed in `.venv` and must be on `PATH`; the Visual Studio developer prompt configures the MSVC environment.

