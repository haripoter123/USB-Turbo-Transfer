# Dependencies

| Component | Version | Source | License / purpose |
| --- | --- | --- | --- |
| Python | 3.11 x64 | python.org | Runtime and GUI orchestration |
| PySide6 Essentials | 6.12.1 | PyPI / Qt Project | Desktop GUI widgets/core; LGPL/GPL/commercial options |
| pybind11 | 3.1.0 | PyPI / GitHub | Python-to-C++ binding; BSD-3-Clause |
| `cmake` Python wheel | 4.2.0 | PyPI / Kitware | Wheel: Apache-2.0; upstream CMake project: BSD-3-Clause |
| Ninja | 1.13.0 | PyPI / Ninja | Build executor; Apache-2.0 |
| MSVC / Windows SDK | VS 2022 x64 toolset; Windows 10 SDK 10.0.19041 | Microsoft Visual Studio Installer | Compiler, linker, WPD headers/import libs |
| pytest | 8.3.5 | PyPI | Unit tests; MIT |
| pytest-qt | 4.4.0 | PyPI | Qt tests; MIT |

Runtime dependency intent is in `requirements.txt`; the complete resolved Python environment is pinned in `requirements.lock.txt` and installed by `setup.ps1`. System toolchain versions are recorded in the build report because the Visual Studio bootstrapper services supported updates. No vcpkg/Conan native dependency is required; the backend links the Windows WPD SDK library.

## Locked transitive Python packages

The lock also includes `colorama 0.4.6` (BSD-3-Clause), `iniconfig 2.3.1` (MIT), `packaging 26.4` (Apache-2.0 OR BSD-2-Clause), `pluggy 1.7.0` (MIT), and `shiboken6 6.12.1` (same LGPL/GPL/commercial licensing alternatives as Qt for Python). These support pytest, pytest-qt, or the PySide6 runtime. Their versions are pinned in `requirements.lock.txt`.
