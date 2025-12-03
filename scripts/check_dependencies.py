#!/usr/bin/env python3
"""
Check that all required dependencies are available.

Run this script to verify the environment is correctly set up
before running the export scripts.

Usage:
    python check_dependencies.py
"""

import sys

def check_import(module_name, package_name=None):
    """Try to import a module and report success/failure."""
    package_name = package_name or module_name
    try:
        module = __import__(module_name)
        version = getattr(module, '__version__', 'unknown')
        print(f"  [OK] {package_name} (version: {version})")
        return True
    except ImportError as e:
        print(f"  [MISSING] {package_name} - {e}")
        return False

def main():
    print("Checking Python version...")
    print(f"  Python {sys.version}")

    if sys.version_info < (3, 9):
        print("  [ERROR] Python 3.9 or higher is required")
        sys.exit(1)
    else:
        print("  [OK] Python version is 3.9+")

    print("\nChecking required packages...")

    all_ok = True

    # Third-party packages
    all_ok &= check_import("requests")
    all_ok &= check_import("openpyxl")

    # The opsmanager package
    all_ok &= check_import("opsmanager")

    print("\nChecking standard library modules...")

    # Standard library (should always work, but verify)
    stdlib_modules = [
        "argparse", "csv", "json", "os", "re", "statistics",
        "subprocess", "sys", "time", "logging", "pathlib",
        "collections", "dataclasses", "datetime", "enum", "typing"
    ]

    for mod in stdlib_modules:
        try:
            __import__(mod)
            print(f"  [OK] {mod}")
        except ImportError:
            print(f"  [MISSING] {mod}")
            all_ok = False

    print("\nChecking opsmanager submodules...")

    opsmanager_modules = [
        "opsmanager.client",
        "opsmanager.types",
        "opsmanager.errors",
    ]

    for mod in opsmanager_modules:
        try:
            __import__(mod)
            print(f"  [OK] {mod}")
        except ImportError as e:
            print(f"  [MISSING] {mod} - {e}")
            all_ok = False

    print("\n" + "=" * 50)
    if all_ok:
        print("All dependencies are available!")
        print("\nTo run the export scripts:")
        print("  python scripts/export_all.py --project-id <PID> --cluster-id <CID>")
        sys.exit(0)
    else:
        print("Some dependencies are missing!")
        print("\nTo install missing packages:")
        print("  pip install -r requirements.txt")
        print("  pip install /path/to/python-mongodb-ops-manager")
        sys.exit(1)

if __name__ == "__main__":
    main()
