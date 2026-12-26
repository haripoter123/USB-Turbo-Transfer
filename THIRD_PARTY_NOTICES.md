# Third-party notices

## Runtime and build dependencies

- **Python 3.11** — Python Software Foundation License; https://www.python.org/
- **PySide6 Essentials 6.12.1 / Qt 6 and shiboken6 6.12.1** — LGPL-3.0-only, GPL-2.0-only, GPL-3.0-only, or commercial licensing options; https://www.qt.io/licensing/
- **pybind11 3.1.0** — BSD 3-Clause; https://github.com/pybind/pybind11
- **CMake Python wheel 4.2.0** — Apache 2.0 for the PyPI wheel; CMake upstream is BSD 3-Clause; https://pypi.org/project/cmake/4.2.0/ and https://cmake.org/licensing/
- **Ninja 1.13.0** — Apache 2.0; https://github.com/ninja-build/ninja
- **pytest 8.3.5** — MIT; https://github.com/pytest-dev/pytest
- **pytest-qt 4.4.0** — MIT; https://github.com/pytest-dev/pytest-qt
- **colorama 0.4.6** — BSD 3-Clause; https://github.com/tartley/colorama
- **iniconfig 2.3.1** — MIT; https://github.com/pytest-dev/iniconfig
- **packaging 26.4** — Apache 2.0 or BSD 2-Clause; https://github.com/pypa/packaging
- **pluggy 1.7.0** — MIT; https://github.com/pytest-dev/pluggy
- **Microsoft Visual C++ Build Tools / Windows SDK** — Microsoft software license terms; https://visualstudio.microsoft.com/license-terms/

The native backend uses Windows WPD APIs supplied by Windows and adds no separately shipped WPD library. Review Qt's applicable LGPL obligations before distributing a bundled application.
## Build-only packaging tool

- PyInstaller 6.22.3 is installed by `package.ps1` into the project virtual environment when required. It is a build-time tool, not a Python runtime dependency. PyInstaller is distributed under GPLv2 with a special exception for distributing its bootloader with applications; see the license and exception included in the PyInstaller source distribution.

