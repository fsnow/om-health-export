#!/usr/bin/env python3
"""
Export process-level metrics to CSV.

For each host (or selected hosts), exports detailed metrics including:
- CPU (system and process, normalized)
- Disk latency
- Page faults
- Queue depths (readers/writers)
- Connections
- Replication oplog window and lag

Outputs:
- process_metrics.csv: Normalized format (one row per host per metric)

Usage:
    python export_process_metrics.py --project-id <PID> --cluster-id <CID>
    python export_process_metrics.py --project-id <PID> --cluster-id <CID> --sample primaries
    python export_process_metrics.py --project-id <PID> --cluster-id <CID> --window-hours 24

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


# Process metrics to collect - organized by category
# These are the "base" metrics that apply to all hosts
BASE_METRICS = {
    # CPU metrics
    "SYSTEM_NORMALIZED_CPU_USER": "cpu_system_user_pct",
    "SYSTEM_NORMALIZED_CPU_KERNEL": "cpu_system_kernel_pct",
    "PROCESS_NORMALIZED_CPU_USER": "cpu_process_user_pct",
    "PROCESS_NORMALIZED_CPU_KERNEL": "cpu_process_kernel_pct",

    # Memory (note: units are KILOBYTES in API)
    "SYSTEM_MEMORY_USED": "memory_used_kb",
    "SYSTEM_MEMORY_AVAILABLE": "memory_available_kb",

    # Connections and queues
    "CONNECTIONS": "connections",
    "GLOBAL_LOCK_CURRENT_QUEUE_READERS": "queue_readers",
    "GLOBAL_LOCK_CURRENT_QUEUE_WRITERS": "queue_writers",

    # Tickets (WiredTiger) - note: singular "WRITE" not "WRITES"
    "TICKETS_AVAILABLE_READS": "tickets_read_available",
    "TICKETS_AVAILABLE_WRITE": "tickets_write_available",

    # Replication - oplog window applies to all RS members
    "OPLOG_MASTER_TIME": "oplog_window_hours",

    # Page faults
    "EXTRA_INFO_PAGE_FAULTS": "page_faults",

    # Cursors
    "CURSORS_TOTAL_OPEN": "cursors_open",

    # Resident memory
    "MEMORY_RESIDENT": "memory_resident_mb",
}

# Metrics that only apply to secondary hosts
SECONDARY_ONLY_METRICS = {
    "OPLOG_SLAVE_LAG_MASTER_TIME": "replication_lag_sec",
    "OPLOG_REPLICATION_LAG_TIME": "replication_lag_time_sec",
    "OPLOG_MASTER_LAG_TIME_DIFF": "oplog_lag_diff_sec",
}

# Combined for iteration
PROCESS_METRICS = {**BASE_METRICS, **SECONDARY_ONLY_METRICS}

# Metrics that need unit conversion
METRICS_TO_CONVERT = {
    "OPLOG_MASTER_TIME": lambda x: x / 3600 if x else None,  # seconds to hours
}


def extract_values(measurements, metric_name: str) -> List[float]:
    """Extract all non-null values for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            values = [dp.value for dp in measurement.data_points if dp.value is not None]

            # Apply conversion if needed
            if metric_name in METRICS_TO_CONVERT and values:
                converter = METRICS_TO_CONVERT[metric_name]
                values = [converter(v) for v in values if v is not None]

            return values
    return []


def fetch_metrics_for_host(
    client,
    project_id: str,
    host,
    granularity: str,
    period: str,
) -> Dict[str, List[float]]:
    """Fetch all process metrics for a single host.

    Fetches base metrics for all hosts, and secondary-only metrics
    only for secondary hosts.
    """
    result = {}

    # Determine which metrics to fetch
    metrics_to_fetch = list(BASE_METRICS.keys())
    if host.is_secondary:
        metrics_to_fetch.extend(SECONDARY_ONLY_METRICS.keys())

    try:
        measurements = client.measurements.host(
            project_id=project_id,
            host_id=host.id,
            granularity=granularity,
            period=period,
            metrics=metrics_to_fetch,
        )

        for metric in metrics_to_fetch:
            values = extract_values(measurements, metric)
            if values:
                result[metric] = values

    except Exception as e:
        print(f"  Warning: Could not get metrics for {host.hostname}: {e}")

    return result


def build_metric_rows(
    cluster_name: str,
    cluster_id: str,
    host,
    metrics_data: Dict[str, List[float]],
    window_hours: int,
    granularity: str,
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Build rows for process_metrics.csv (one row per metric)."""
    rows = []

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

    for api_metric, friendly_name in PROCESS_METRICS.items():
        values = metrics_data.get(api_metric, [])
        if not values:
            continue

        stats = calculate_stats(values)

        rows.append({
            "cluster_name": cluster_name,
            "cluster_id": cluster_id,
            "shard_name": shard_name,
            "rs_name": host.replica_set_name,
            "hostname": host.hostname,
            "host_id": host.id,
            "role": role,
            "type_name": host.type_name,
            "metric_name": friendly_name,
            "min": stats["min"],
            "max": stats["max"],
            "mean": stats["mean"],
            "median": stats["median"],
            "p95": stats["p95"],
            "p99": stats["p99"],
            "data_points": stats["count"],
            "time_window_hours": window_hours,
            "granularity": granularity,
            "assessment_timestamp": assessment_timestamp,
        })

    return rows


def filter_hosts(hosts, sample_mode: str):
    """Filter hosts based on sample mode."""
    if sample_mode == "all":
        # Exclude arbiters (they don't have meaningful metrics)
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
        description="Export process-level metrics to CSV",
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
        help="Which hosts to sample: all (default), primaries, data_bearing, or hostname pattern",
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

        total = len(hosts_to_process)
        for i, host in enumerate(hosts_to_process, 1):
            role = "PRIMARY" if host.is_primary else ("SECONDARY" if host.is_secondary else host.type_name)
            print(f"\nProcessing {host.hostname} ({role}) [{i}/{total}]...")

            metrics_data = fetch_metrics_for_host(
                client,
                args.project_id,
                host,
                args.granularity,
                period,
            )

            if metrics_data:
                rows = build_metric_rows(
                    cluster_info.cluster_name,
                    cluster_info.cluster_id,
                    host,
                    metrics_data,
                    args.window_hours,
                    args.granularity,
                    assessment_timestamp,
                )
                all_rows.extend(rows)
                print(f"  Metrics collected: {len(rows)}")

        # Define columns
        columns = [
            "cluster_name", "cluster_id", "shard_name", "rs_name",
            "hostname", "host_id", "role", "type_name",
            "metric_name",
            "min", "max", "mean", "median", "p95", "p99",
            "data_points", "time_window_hours", "granularity",
            "assessment_timestamp",
        ]

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "process_metrics", args.output, args.timestamp
        )
        rows_written = write_csv(output_path, all_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary by metric type
        if all_rows:
            print("\nMetrics summary (cluster-wide):")
            metrics_summary = {}
            for row in all_rows:
                metric = row["metric_name"]
                if metric not in metrics_summary:
                    metrics_summary[metric] = {
                        "max_values": [],
                        "mean_values": [],
                    }
                if row["max"] is not None:
                    metrics_summary[metric]["max_values"].append(row["max"])
                if row["mean"] is not None:
                    metrics_summary[metric]["mean_values"].append(row["mean"])

            for metric, data in sorted(metrics_summary.items()):
                max_of_max = max(data["max_values"]) if data["max_values"] else None
                avg_of_mean = sum(data["mean_values"]) / len(data["mean_values"]) if data["mean_values"] else None
                if max_of_max is not None:
                    print(f"  {metric:30s}: max={max_of_max:.2f}, avg_mean={avg_of_mean:.2f}")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
