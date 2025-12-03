#!/usr/bin/env python3
"""
Export disk partition metrics to CSV.

For each host, lists all disk partitions and exports metrics including:
- Space used/free (bytes and percentage)
- IOPS (read, write, total)
- Latency (read, write)

Outputs:
- disk_stats.csv: One row per host per partition with latest values and stats

Usage:
    python export_disk_stats.py --project-id <PID> --cluster-id <CID>
    python export_disk_stats.py --project-id <PID> --cluster-id <CID> --sample primaries
    python export_disk_stats.py --project-id <PID> --cluster-id <CID> --window-hours 24

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional

from config import (
    APIStats,
    Config,
    ClusterInfo,
    get_cluster_info,
    get_output_path,
    write_csv,
    iso_timestamp,
    calculate_stats,
    hours_to_period,
    print_progress,
    DEFAULT_WINDOW_HOURS,
)


# Disk metrics to collect
DISK_METRICS = {
    "DISK_PARTITION_SPACE_USED": "space_used_bytes",
    "DISK_PARTITION_SPACE_FREE": "space_free_bytes",
    "DISK_PARTITION_SPACE_PERCENT_USED": "space_used_pct",
    "DISK_PARTITION_SPACE_PERCENT_FREE": "space_free_pct",
    "DISK_PARTITION_IOPS_READ": "iops_read",
    "DISK_PARTITION_IOPS_WRITE": "iops_write",
    "DISK_PARTITION_IOPS_TOTAL": "iops_total",
    "DISK_PARTITION_LATENCY_READ": "latency_read_ms",
    "DISK_PARTITION_LATENCY_WRITE": "latency_write_ms",
}


def get_latest_value(measurements, metric_name: str) -> Optional[float]:
    """Extract the most recent non-null value for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            # Data points are typically ordered oldest to newest
            for dp in reversed(measurement.data_points):
                if dp.value is not None:
                    return dp.value
    return None


def extract_values(measurements, metric_name: str) -> List[float]:
    """Extract all non-null values for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            return [dp.value for dp in measurement.data_points if dp.value is not None]
    return []


def fetch_disk_metrics(
    client,
    project_id: str,
    host_id: str,
    partition_name: str,
    granularity: str,
    period: str,
) -> Dict[str, Any]:
    """Fetch all disk metrics for a single partition."""
    result = {}

    try:
        measurements = client.measurements.disk(
            project_id=project_id,
            host_id=host_id,
            partition_name=partition_name,
            granularity=granularity,
            period=period,
            metrics=list(DISK_METRICS.keys()),
        )

        for api_metric, friendly_name in DISK_METRICS.items():
            values = extract_values(measurements, api_metric)
            if values:
                stats = calculate_stats(values)
                result[friendly_name] = {
                    "latest": get_latest_value(measurements, api_metric),
                    "min": stats["min"],
                    "max": stats["max"],
                    "mean": stats["mean"],
                    "data_points": stats["count"],
                }

    except Exception as e:
        print(f"    Warning: Could not get disk metrics: {e}")

    return result


def build_disk_row(
    cluster_name: str,
    cluster_id: str,
    host,
    partition_name: str,
    metrics_data: Dict[str, Any],
    window_hours: int,
    assessment_timestamp: str,
) -> Dict[str, Any]:
    """Build a row for disk_stats.csv."""

    # Determine role
    if host.is_primary:
        role = "PRIMARY"
    elif host.is_secondary:
        role = "SECONDARY"
    elif host.is_arbiter:
        role = "ARBITER"
    elif host.is_mongos:
        role = "MONGOS"
    elif "CONFIG" in (host.type_name or "").upper():
        role = "CONFIG"
    else:
        role = host.replica_state_name or "UNKNOWN"

    shard_name = host.shard_name or host.replica_set_name
    if "CONFIG" in (host.type_name or "").upper():
        shard_name = "configRS"

    row = {
        "cluster_name": cluster_name,
        "cluster_id": cluster_id,
        "shard_name": shard_name,
        "rs_name": host.replica_set_name,
        "hostname": host.hostname,
        "host_id": host.id,
        "role": role,
        "partition_name": partition_name,
    }

    # Add metrics - latest value and stats for each
    for friendly_name in DISK_METRICS.values():
        if friendly_name in metrics_data:
            data = metrics_data[friendly_name]
            row[f"{friendly_name}_latest"] = data["latest"]
            row[f"{friendly_name}_min"] = data["min"]
            row[f"{friendly_name}_max"] = data["max"]
            row[f"{friendly_name}_mean"] = data["mean"]
        else:
            row[f"{friendly_name}_latest"] = None
            row[f"{friendly_name}_min"] = None
            row[f"{friendly_name}_max"] = None
            row[f"{friendly_name}_mean"] = None

    row["time_window_hours"] = window_hours
    row["assessment_timestamp"] = assessment_timestamp

    return row


def filter_hosts(hosts, sample_mode: str):
    """Filter hosts based on sample mode."""
    if sample_mode == "all":
        # Exclude arbiters (they don't have meaningful disk metrics)
        return [h for h in hosts if not h.is_arbiter]

    elif sample_mode == "primaries":
        return [h for h in hosts if h.is_primary]

    elif sample_mode == "data_bearing":
        # Primaries and secondaries (exclude arbiters, mongos, config servers)
        return [
            h for h in hosts
            if (h.is_primary or h.is_secondary) and "CONFIG" not in (h.type_name or "").upper()
        ]

    else:
        # Treat as hostname pattern
        return [h for h in hosts if sample_mode in h.hostname]


def main():
    parser = argparse.ArgumentParser(
        description="Export disk partition metrics to CSV",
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
        default=DEFAULT_WINDOW_HOURS,
        help=f"Time window in hours (default: {DEFAULT_WINDOW_HOURS})",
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
        help="Which hosts to sample: all (default), primaries, data_bearing",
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
        "--timestamp",
        help="Timestamp for output filenames (YYYY-MM-DD_HHmm format, default: now)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show verbose output including each API call",
    )
    parser.add_argument(
        "--show-stats",
        action="store_true",
        help="Show API call statistics at the end",
    )

    args = parser.parse_args()

    # Load configuration
    try:
        if args.config:
            config = Config.from_yaml(args.config)
        else:
            config = Config.from_env()
    except ValueError as e:
        print(f"Configuration error: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"Connecting to Ops Manager: {config.base_url}")
    print(f"Project ID: {args.project_id}")
    print(f"Cluster ID: {args.cluster_id}")
    print(f"Time window: {args.window_hours} hours")
    print(f"Granularity: {args.granularity}")
    print(f"Sample mode: {args.sample}")

    assessment_timestamp = iso_timestamp()
    period = hours_to_period(args.window_hours)

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    all_rows = []

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")
        print(f"Total hosts: {len(cluster_info.hosts)}")

        # Filter hosts based on sample mode
        hosts_to_process = filter_hosts(cluster_info.hosts, args.sample)
        print(f"Hosts to process: {len(hosts_to_process)}")

        if not hosts_to_process:
            print("Warning: No hosts match the sample criteria")
            sys.exit(0)

        total_hosts = len(hosts_to_process)
        for i, host in enumerate(hosts_to_process, 1):
            role = "PRIMARY" if host.is_primary else ("SECONDARY" if host.is_secondary else host.type_name)
            print(f"\nProcessing {host.hostname} ({role}) [{i}/{total_hosts}]...")

            # Get list of disk partitions for this host
            try:
                disks = client.deployments.list_disks(
                    project_id=args.project_id,
                    host_id=host.id,
                )
            except Exception as e:
                print(f"  Warning: Could not list disks for {host.hostname}: {e}")
                continue

            if not disks:
                print(f"  No disk partitions found")
                continue

            print(f"  Found {len(disks)} partition(s)")

            for disk in disks:
                partition_name = disk.partition_name
                print(f"    Fetching metrics for {partition_name}...")

                metrics_data = fetch_disk_metrics(
                    client,
                    args.project_id,
                    host.id,
                    partition_name,
                    args.granularity,
                    period,
                )

                if metrics_data:
                    row = build_disk_row(
                        cluster_info.cluster_name,
                        cluster_info.cluster_id,
                        host,
                        partition_name,
                        metrics_data,
                        args.window_hours,
                        assessment_timestamp,
                    )
                    all_rows.append(row)

        # Define columns - base info plus metrics columns
        columns = [
            "cluster_name", "cluster_id", "shard_name", "rs_name",
            "hostname", "host_id", "role", "partition_name",
        ]

        # Add metric columns (latest, min, max, mean for each)
        for friendly_name in DISK_METRICS.values():
            columns.extend([
                f"{friendly_name}_latest",
                f"{friendly_name}_min",
                f"{friendly_name}_max",
                f"{friendly_name}_mean",
            ])

        columns.extend(["time_window_hours", "assessment_timestamp"])

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "disk_stats", args.output, args.timestamp
        )
        rows_written = write_csv(output_path, all_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary
        if all_rows:
            print("\nDisk space summary (latest values):")
            for row in all_rows:
                used_pct = row.get("space_used_pct_latest")
                used_bytes = row.get("space_used_bytes_latest")
                free_bytes = row.get("space_free_bytes_latest")

                if used_pct is not None:
                    # Convert bytes to GB for readability
                    used_gb = used_bytes / (1024**3) if used_bytes else 0
                    free_gb = free_bytes / (1024**3) if free_bytes else 0
                    total_gb = used_gb + free_gb

                    print(f"  {row['hostname']}:{row['partition_name']}")
                    print(f"    Used: {used_gb:.1f} GB / {total_gb:.1f} GB ({used_pct:.1f}%)")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
