#!/usr/bin/env python3
"""
Run all health check export scripts for a cluster.

This wrapper script runs all export scripts in sequence, collecting
data for a complete health check assessment.

Outputs (all in output/<date>/<cluster_name>_*):
- cluster_config.csv
- topology.csv
- database_sizes.csv
- cluster_opcounters.csv
- shard_opcounters.csv (sharded clusters only)
- process_metrics.csv
- query_targeting.csv
- performance_advisor.csv
- profiler_summary.csv
- disk_stats.csv

Usage:
    python export_all.py --project-id <PID> --cluster-id <CID>
    python export_all.py --project-id <PID> --cluster-id <CID> --window-hours 24
    python export_all.py --project-id <PID> --cluster-id <CID> --skip profiler

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path


# Scripts to run in order
SCRIPTS = [
    {
        "name": "cluster_info",
        "script": "export_cluster_info.py",
        "description": "Cluster configuration and topology",
        "args": [],
    },
    {
        "name": "database_sizes",
        "script": "export_database_sizes.py",
        "description": "Database size metrics",
        "args": [],
    },
    {
        "name": "opcounters",
        "script": "export_opcounters.py",
        "description": "Operational volume (opcounters)",
        "args": ["--window-hours", "{window_hours}", "--granularity", "{granularity}"],
    },
    {
        "name": "process_metrics",
        "script": "export_process_metrics.py",
        "description": "Process-level metrics (CPU, memory, connections)",
        "args": ["--window-hours", "{window_hours}", "--granularity", "{granularity}", "--sample", "{sample}"],
    },
    {
        "name": "query_targeting",
        "script": "export_query_targeting.py",
        "description": "Query targeting ratios",
        "args": ["--window-hours", "{window_hours}", "--granularity", "{granularity}"],
    },
    {
        "name": "performance_advisor",
        "script": "export_performance_advisor.py",
        "description": "Performance Advisor index recommendations",
        "args": ["--window-hours", "{window_hours}"],
    },
    {
        "name": "profiler",
        "script": "export_profiler_summary.py",
        "description": "Profiler slow query summary",
        "args": ["--window-hours", "{window_hours}"],
    },
    {
        "name": "disk_stats",
        "script": "export_disk_stats.py",
        "description": "Disk partition space and IOPS",
        "args": ["--window-hours", "{window_hours}", "--granularity", "{granularity}", "--sample", "{sample}"],
    },
]


def run_script(
    script_path: Path,
    project_id: str,
    cluster_id: str,
    output_dir: str,
    extra_args: list,
    config_file: str = None,
    timestamp: str = None,
) -> tuple[bool, str]:
    """Run an export script and return success status and output."""

    cmd = [
        sys.executable,
        str(script_path),
        "--project-id", project_id,
        "--cluster-id", cluster_id,
        "--output", output_dir,
    ]

    if config_file:
        cmd.extend(["--config", config_file])

    if timestamp:
        cmd.extend(["--timestamp", timestamp])

    cmd.extend(extra_args)

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,  # 10 minute timeout per script
        )

        output = result.stdout
        if result.stderr:
            output += "\n" + result.stderr

        return result.returncode == 0, output

    except subprocess.TimeoutExpired:
        return False, "Script timed out after 10 minutes"
    except Exception as e:
        return False, f"Error running script: {e}"


def main():
    parser = argparse.ArgumentParser(
        description="Run all health check export scripts for a cluster",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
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
        help="Output directory (default: ./output/<date>/)",
    )
    parser.add_argument(
        "--config",
        help="Path to YAML config file (alternative to env vars)",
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

    # Generate timestamp for this run (all scripts will use the same timestamp)
    run_timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")

    # Determine output directory (use absolute path to avoid nesting issues)
    if args.output:
        output_dir = str(Path(args.output).resolve())
    else:
        date_str = run_timestamp.split("_")[0]
        output_dir = str((Path.cwd() / "output" / date_str).resolve())

    # Determine scripts directory
    scripts_dir = Path(__file__).parent

    # Filter scripts based on --skip and --only
    scripts_to_run = []
    for script in SCRIPTS:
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
    print(f"Scripts:       {len(scripts_to_run)} of {len(SCRIPTS)}")
    print("=" * 60)

    # Track results
    results = []

    for i, script in enumerate(scripts_to_run, 1):
        name = script["name"]
        script_file = script["script"]
        description = script["description"]

        print(f"\n[{i}/{len(scripts_to_run)}] {description}...")

        # Build extra args with substitutions
        extra_args = []
        for arg in script["args"]:
            formatted = arg.format(
                window_hours=args.window_hours,
                granularity=args.granularity,
                sample=args.sample,
            )
            extra_args.append(formatted)

        script_path = scripts_dir / script_file

        success, output = run_script(
            script_path=script_path,
            project_id=args.project_id,
            cluster_id=args.cluster_id,
            output_dir=output_dir,
            extra_args=extra_args,
            config_file=args.config,
            timestamp=run_timestamp,
        )

        results.append({
            "name": name,
            "description": description,
            "success": success,
            "output": output,
        })

        if success:
            print(f"     SUCCESS")
            if not args.quiet:
                # Show just the "Wrote:" lines
                for line in output.split("\n"):
                    if "Wrote:" in line:
                        print(f"     {line.strip()}")
        else:
            print(f"     FAILED")
            if not args.quiet:
                # Show error output
                for line in output.split("\n")[-10:]:
                    if line.strip():
                        print(f"     {line}")

            if not args.continue_on_error:
                print("\nStopping due to error. Use --continue-on-error to continue.")
                break

    # Print summary
    print("\n" + "=" * 60)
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
        print(f"\nAll exports completed successfully!")
        print(f"Output files are in: {output_dir}/")
    else:
        print(f"\nSome exports failed. Check output above for details.")
        sys.exit(1)


if __name__ == "__main__":
    main()
