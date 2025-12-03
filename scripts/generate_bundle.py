#!/usr/bin/env python3
"""
Generate a single-file bundle of the export scripts with opsmanager embedded.

This creates om_health_check.py - a standalone script that can be run
without installing the opsmanager package.

Usage:
    python generate_bundle.py
    python generate_bundle.py --output /path/to/om_health_check.py
"""

import argparse
import re
from datetime import datetime
from pathlib import Path


# Files to bundle in order (dependencies first)
OPSMANAGER_FILES = [
    # Core modules (no internal dependencies)
    "opsmanager/errors.py",
    "opsmanager/types.py",
    "opsmanager/pagination.py",
    "opsmanager/auth.py",
    "opsmanager/network.py",
    # Services
    "opsmanager/services/base.py",
    "opsmanager/services/clusters.py",
    "opsmanager/services/deployments.py",
    "opsmanager/services/measurements.py",
    "opsmanager/services/performance_advisor.py",
    "opsmanager/services/organizations.py",
    "opsmanager/services/projects.py",
    "opsmanager/services/alerts.py",
    # Client (depends on all services)
    "opsmanager/client.py",
]

EXPORT_SCRIPTS = [
    "config.py",
    "export_cluster_info.py",
    "export_database_sizes.py",
    "export_opcounters.py",
    "export_process_metrics.py",
    "export_query_targeting.py",
    "export_performance_advisor.py",
    "export_profiler_summary.py",
    "export_disk_stats.py",
]


def read_file(path: Path) -> str:
    """Read file contents."""
    return path.read_text()


def strip_imports(content: str, module_prefix: str) -> str:
    """Remove import statements for bundled modules, including multi-line imports."""
    lines = content.split("\n")
    result = []
    skip_until_paren_close = False

    for line in lines:
        # If we're skipping a multi-line import, check for closing paren
        if skip_until_paren_close:
            if ")" in line:
                skip_until_paren_close = False
            continue

        # Skip imports from opsmanager (will be embedded)
        if line.startswith("from opsmanager"):
            if "(" in line and ")" not in line:
                skip_until_paren_close = True
            continue
        if line.startswith("import opsmanager"):
            continue
        # Skip imports from config (will be embedded)
        if line.startswith("from config import"):
            if "(" in line and ")" not in line:
                skip_until_paren_close = True
            continue
        if line.startswith("import config"):
            continue
        # Skip relative imports within opsmanager
        if line.startswith("from ."):
            if "(" in line and ")" not in line:
                skip_until_paren_close = True
            continue
        result.append(line)

    return "\n".join(result)


def extract_module_content(content: str, module_name: str) -> str:
    """Extract code, removing only the module-level docstring and shebang."""
    lines = content.split("\n")
    result = []
    i = 0
    n = len(lines)

    # Skip shebang
    if n > 0 and lines[0].startswith("#!"):
        i = 1

    # Skip leading blank lines
    while i < n and lines[i].strip() == "":
        i += 1

    # Skip module docstring if present
    if i < n:
        stripped = lines[i].strip()
        if stripped.startswith('"""') or stripped.startswith("'''"):
            docstring_char = stripped[:3]
            if stripped.count(docstring_char) >= 2 and len(stripped) > 6:
                # Single line docstring like """text"""
                i += 1
            else:
                # Multi-line docstring
                i += 1
                while i < n and docstring_char not in lines[i]:
                    i += 1
                if i < n:
                    i += 1  # Skip the closing line

    # Skip blank lines after docstring
    while i < n and lines[i].strip() == "":
        i += 1

    # Include everything else
    result = lines[i:]
    return "\n".join(result)


def transform_export_script(content: str, script_name: str) -> str:
    """Transform an export script to be callable as a function.

    Changes:
    - Rename main() to export_<name>_main()
    - Remove if __name__ == "__main__" block
    - Add a run_export_<name>(args) function
    """
    base_name = script_name.replace("export_", "").replace(".py", "")
    func_name = f"export_{base_name}"

    # Replace main() definition
    content = re.sub(
        r'^def main\(\):',
        f'def {func_name}_main():',
        content,
        flags=re.MULTILINE
    )

    # Remove the if __name__ block
    content = re.sub(
        r'\nif __name__ == "__main__":\n    main\(\)\n?',
        '',
        content
    )

    return content


def generate_bundle(opsmanager_dir: Path, scripts_dir: Path, output_path: Path):
    """Generate the single-file bundle."""

    sections = []

    # Header
    sections.append(f'''#!/usr/bin/env python3
"""
MongoDB Ops Manager Health Check Export - Single File Bundle

This is a self-contained script that includes all dependencies
(except the 'requests' library which must be installed separately).

Generated: {datetime.now().isoformat()}

Usage:
    python om_health_check.py --project-id <PID> --cluster-id <CID>
    python om_health_check.py --project-id <PID> --cluster-id <CID> --window-hours 24
    python om_health_check.py --project-id <PID> --cluster-id <CID> --only cluster_info opcounters
    python om_health_check.py --project-id <PID> --cluster-id <CID> --skip profiler

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key

Requirements:
    pip install requests
"""

# =============================================================================
# STANDARD LIBRARY IMPORTS
# =============================================================================
import argparse
import csv
import json
import logging
import os
import re
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import (
    Any, Callable, Dict, Generator, Generic, Iterator, List,
    Optional, Tuple, Type, TypeVar, Union, TYPE_CHECKING
)
from urllib.parse import urljoin

# =============================================================================
# EXTERNAL DEPENDENCIES (must be installed)
# =============================================================================
try:
    import requests
    from requests.auth import HTTPDigestAuth
except ImportError:
    print("ERROR: 'requests' library is required. Install with: pip install requests")
    sys.exit(1)

''')

    # Bundle opsmanager modules
    sections.append("# " + "=" * 77)
    sections.append("# OPSMANAGER LIBRARY (embedded)")
    sections.append("# " + "=" * 77 + "\n")

    for file_path in OPSMANAGER_FILES:
        full_path = opsmanager_dir / file_path
        if not full_path.exists():
            print(f"Warning: {full_path} not found, skipping")
            continue

        content = read_file(full_path)
        content = strip_imports(content, "opsmanager")
        content = extract_module_content(content, file_path)

        module_name = file_path.replace("/", ".").replace(".py", "")
        sections.append(f"# --- {module_name} ---\n")
        sections.append(content)
        sections.append("\n")

    # Bundle export scripts
    sections.append("\n# " + "=" * 77)
    sections.append("# EXPORT SCRIPTS")
    sections.append("# " + "=" * 77 + "\n")

    for file_name in EXPORT_SCRIPTS:
        full_path = scripts_dir / file_name
        if not full_path.exists():
            print(f"Warning: {full_path} not found, skipping")
            continue

        content = read_file(full_path)
        content = strip_imports(content, "")

        if file_name == "config.py":
            content = extract_module_content(content, file_name)
            sections.append(f"# --- config ---\n")
            sections.append(content)
        elif file_name.startswith("export_"):
            content = extract_module_content(content, file_name)
            content = transform_export_script(content, file_name)
            base_name = file_name.replace(".py", "")
            sections.append(f"\n# --- {base_name} ---\n")
            sections.append(content)

        sections.append("\n")

    # Add the main entry point
    sections.append('''
# =============================================================================
# MAIN ENTRY POINT
# =============================================================================

EXPORT_SCRIPTS = [
    {
        "name": "cluster_info",
        "func": "export_cluster_info_main",
        "description": "Cluster configuration and topology",
        "needs_window": False,
        "needs_granularity": False,
        "needs_sample": False,
    },
    {
        "name": "database_sizes",
        "func": "export_database_sizes_main",
        "description": "Database size metrics",
        "needs_window": False,
        "needs_granularity": False,
        "needs_sample": False,
    },
    {
        "name": "opcounters",
        "func": "export_opcounters_main",
        "description": "Operational volume (opcounters)",
        "needs_window": True,
        "needs_granularity": True,
        "needs_sample": False,
    },
    {
        "name": "process_metrics",
        "func": "export_process_metrics_main",
        "description": "Process-level metrics (CPU, memory, connections)",
        "needs_window": True,
        "needs_granularity": True,
        "needs_sample": True,
    },
    {
        "name": "query_targeting",
        "func": "export_query_targeting_main",
        "description": "Query targeting ratios",
        "needs_window": True,
        "needs_granularity": True,
        "needs_sample": False,
    },
    {
        "name": "performance_advisor",
        "func": "export_performance_advisor_main",
        "description": "Performance Advisor index recommendations",
        "needs_window": True,
        "needs_granularity": False,
        "needs_sample": False,
    },
    {
        "name": "profiler",
        "func": "export_profiler_summary_main",
        "description": "Profiler slow query summary",
        "needs_window": True,
        "needs_granularity": False,
        "needs_sample": False,
    },
    {
        "name": "disk_stats",
        "func": "export_disk_stats_main",
        "description": "Disk partition space and IOPS",
        "needs_window": True,
        "needs_granularity": True,
        "needs_sample": True,
    },
]


def run_export(script_info: dict, args) -> Tuple[bool, str]:
    """Run an export function and capture its output."""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    # Build sys.argv for the export script
    script_args = [
        "export_script",
        "--project-id", args.project_id,
        "--cluster-id", args.cluster_id,
        "--output", args.output,
    ]

    if args.timestamp:
        script_args.extend(["--timestamp", args.timestamp])

    if script_info["needs_window"]:
        script_args.extend(["--window-hours", str(args.window_hours)])

    if script_info["needs_granularity"]:
        script_args.extend(["--granularity", args.granularity])

    if script_info["needs_sample"]:
        script_args.extend(["--sample", args.sample])

    # Save and replace sys.argv
    old_argv = sys.argv
    sys.argv = script_args

    # Capture output
    stdout_capture = io.StringIO()
    stderr_capture = io.StringIO()

    try:
        # Get the function by name
        func = globals()[script_info["func"]]

        with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
            func()

        output = stdout_capture.getvalue()
        if stderr_capture.getvalue():
            output += "\\n" + stderr_capture.getvalue()

        return True, output

    except SystemExit as e:
        output = stdout_capture.getvalue()
        if stderr_capture.getvalue():
            output += "\\n" + stderr_capture.getvalue()
        # Exit code 0 is success
        return e.code == 0 or e.code is None, output

    except Exception as e:
        output = stdout_capture.getvalue()
        if stderr_capture.getvalue():
            output += "\\n" + stderr_capture.getvalue()
        output += f"\\nError: {e}"
        return False, output

    finally:
        sys.argv = old_argv


def main():
    parser = argparse.ArgumentParser(
        description="MongoDB Ops Manager Health Check Export (Single File Bundle)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--project-id",
        required=True,
        help="Ops Manager Project (Group) ID",
    )
    parser.add_argument(
        "--cluster-id",
        required=True,
        help="Cluster ID (SHARDED_REPLICA_SET or REPLICA_SET)",
    )
    parser.add_argument(
        "--window-hours",
        type=int,
        default=24,
        help="Time window in hours for metrics (default: 24)",
    )
    parser.add_argument(
        "--granularity",
        default="PT1M",
        help="Metrics granularity (default: PT1M for 1 minute)",
    )
    parser.add_argument(
        "--sample",
        default="all",
        choices=["all", "primaries", "data_bearing"],
        help="Which hosts to sample for process metrics (default: all)",
    )
    parser.add_argument(
        "--output",
        help="Output directory (default: ./output/)",
    )
    parser.add_argument(
        "--skip",
        nargs="+",
        default=[],
        help="Scripts to skip (e.g., --skip profiler performance_advisor)",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        help="Only run these scripts (e.g., --only cluster_info opcounters)",
    )
    parser.add_argument(
        "--continue-on-error",
        action="store_true",
        help="Continue running remaining scripts if one fails",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only show summary, not individual script output",
    )

    args = parser.parse_args()

    # Generate timestamp for this run
    run_timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    args.timestamp = run_timestamp

    # Determine output directory
    if args.output:
        output_dir = str(Path(args.output).resolve())
    else:
        output_dir = str((Path.cwd() / "output").resolve())

    args.output = output_dir
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    # Filter scripts
    scripts_to_run = []
    for script in EXPORT_SCRIPTS:
        name = script["name"]
        if args.only and name not in args.only:
            continue
        if name in args.skip:
            continue
        scripts_to_run.append(script)

    if not scripts_to_run:
        print("No scripts to run after applying --skip and --only filters")
        sys.exit(1)

    # Print header
    print("=" * 60)
    print("MongoDB Ops Manager Health Check Export")
    print("=" * 60)
    print(f"Project ID:    {args.project_id}")
    print(f"Cluster ID:    {args.cluster_id}")
    print(f"Time window:   {args.window_hours} hours")
    print(f"Granularity:   {args.granularity}")
    print(f"Timestamp:     {run_timestamp}")
    print(f"Output:        {output_dir}")
    print(f"Scripts:       {len(scripts_to_run)} of {len(EXPORT_SCRIPTS)}")
    print("=" * 60)

    # Track results
    results = []

    for i, script in enumerate(scripts_to_run, 1):
        name = script["name"]
        description = script["description"]

        print(f"\\n[{i}/{len(scripts_to_run)}] {description}...")

        success, output = run_export(script, args)

        results.append({
            "name": name,
            "description": description,
            "success": success,
            "output": output,
        })

        if success:
            print(f"     SUCCESS")
            if not args.quiet:
                for line in output.split("\\n"):
                    if "Wrote:" in line:
                        print(f"     {line.strip()}")
        else:
            print(f"     FAILED")
            if not args.quiet:
                for line in output.split("\\n")[-10:]:
                    if line.strip():
                        print(f"     {line}")

            if not args.continue_on_error:
                print("\\nStopping due to error. Use --continue-on-error to continue.")
                break

    # Print summary
    print("\\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)

    success_count = sum(1 for r in results if r["success"])
    failed_count = sum(1 for r in results if not r["success"])

    for r in results:
        status = "OK" if r["success"] else "FAILED"
        print(f"  [{status:6s}] {r['description']}")

    print("-" * 60)
    print(f"  Total: {success_count} succeeded, {failed_count} failed")

    if failed_count == 0:
        print(f"\\nAll exports completed successfully!")
        print(f"Output files are in: {output_dir}/")
    else:
        print(f"\\nSome exports failed. Check output above for details.")
        sys.exit(1)


if __name__ == "__main__":
    main()
''')

    # Write the bundle
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(sections))
    print(f"Generated: {output_path}")
    print(f"Size: {output_path.stat().st_size:,} bytes")


def main():
    parser = argparse.ArgumentParser(description="Generate single-file bundle")
    parser.add_argument(
        "--output",
        default="om_health_check.py",
        help="Output file path (default: om_health_check.py)",
    )
    parser.add_argument(
        "--opsmanager-dir",
        default=str(Path.home() / "github/fsnow/python-mongodb-ops-manager"),
        help="Path to opsmanager package directory",
    )
    parser.add_argument(
        "--scripts-dir",
        default=str(Path(__file__).parent),
        help="Path to export scripts directory",
    )

    args = parser.parse_args()

    opsmanager_dir = Path(args.opsmanager_dir)
    scripts_dir = Path(args.scripts_dir)
    output_path = Path(args.output)

    if not output_path.is_absolute():
        output_path = scripts_dir.parent / output_path

    generate_bundle(opsmanager_dir, scripts_dir, output_path)


if __name__ == "__main__":
    main()
