#!/usr/bin/env python3
"""
Export query targeting metrics to CSV.

Query targeting shows the ratio of documents scanned to documents returned,
indicating query efficiency. Two metrics are tracked:
- Scanned Objects / Returned Objects (documents examined)
- Scanned Keys / Returned Objects (index keys examined)

Ideal ratio is 1:1. Higher ratios indicate inefficient queries that could
benefit from better indexes.

Outputs:
- query_targeting.csv

Usage:
    python export_query_targeting.py --project-id <PID> --cluster-id <CID>
    python export_query_targeting.py --project-id <PID> --cluster-id <CID> --window-hours 24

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


# Query targeting metrics
QUERY_TARGETING_METRICS = [
    "QUERY_TARGETING_SCANNED_OBJECTS_PER_RETURNED",
    "QUERY_TARGETING_SCANNED_PER_RETURNED",
]


def extract_values(measurements, metric_name: str) -> List[float]:
    """Extract all non-null values for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            return [dp.value for dp in measurement.data_points if dp.value is not None]
    return []


def fetch_query_targeting_for_host(
    client,
    project_id: str,
    host,
    granularity: str,
    period: str,
) -> Dict[str, List[float]]:
    """Fetch query targeting metrics for a single host."""
    try:
        measurements = client.measurements.host(
            project_id=project_id,
            host_id=host.id,
            granularity=granularity,
            period=period,
            metrics=QUERY_TARGETING_METRICS,
        )

        return {
            metric: extract_values(measurements, metric)
            for metric in QUERY_TARGETING_METRICS
        }
    except Exception as e:
        print(f"  Warning: Could not get query targeting for {host.hostname}: {e}")
        return {}


def build_query_targeting_row(
    cluster_name: str,
    cluster_id: str,
    host,
    metrics_data: Dict[str, List[float]],
    window_hours: int,
    granularity: str,
    assessment_timestamp: str,
) -> Dict[str, Any]:
    """Build a row for query_targeting.csv."""

    # Determine role and shard
    if host.is_primary:
        role = "PRIMARY"
    elif host.is_secondary:
        role = "SECONDARY"
    elif host.is_mongos:
        role = "MONGOS"
    else:
        role = host.replica_state_name or "UNKNOWN"

    shard_name = host.shard_name or host.replica_set_name

    # Calculate stats for objects ratio
    objects_values = metrics_data.get("QUERY_TARGETING_SCANNED_OBJECTS_PER_RETURNED", [])
    objects_stats = calculate_stats(objects_values)

    # Calculate stats for keys ratio
    keys_values = metrics_data.get("QUERY_TARGETING_SCANNED_PER_RETURNED", [])
    keys_stats = calculate_stats(keys_values)

    return {
        "cluster_name": cluster_name,
        "cluster_id": cluster_id,
        "shard_name": shard_name,
        "hostname": host.hostname,
        "host_id": host.id,
        "role": role,
        # Objects ratio (documents scanned / documents returned)
        "objects_ratio_min": objects_stats["min"],
        "objects_ratio_max": objects_stats["max"],
        "objects_ratio_mean": objects_stats["mean"],
        "objects_ratio_median": objects_stats["median"],
        "objects_ratio_p95": objects_stats["p95"],
        "objects_ratio_p99": objects_stats["p99"],
        "objects_data_points": objects_stats["count"],
        # Keys ratio (index keys scanned / documents returned)
        "keys_ratio_min": keys_stats["min"],
        "keys_ratio_max": keys_stats["max"],
        "keys_ratio_mean": keys_stats["mean"],
        "keys_ratio_median": keys_stats["median"],
        "keys_ratio_p95": keys_stats["p95"],
        "keys_ratio_p99": keys_stats["p99"],
        "keys_data_points": keys_stats["count"],
        # Metadata
        "time_window_hours": window_hours,
        "granularity": granularity,
        "assessment_timestamp": assessment_timestamp,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Export query targeting metrics to CSV",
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
        default="primaries",
        choices=["all", "primaries", "data_bearing"],
        help="Which hosts to sample: primaries (default), all, data_bearing",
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

        # Filter hosts based on sample mode
        if args.sample == "primaries":
            hosts_to_process = [h for h in cluster_info.hosts if h.is_primary]
        elif args.sample == "data_bearing":
            hosts_to_process = [
                h for h in cluster_info.hosts
                if (h.is_primary or h.is_secondary) and "CONFIG" not in (h.type_name or "").upper()
            ]
        else:  # all
            # Query targeting doesn't apply to arbiters or mongos
            hosts_to_process = [
                h for h in cluster_info.hosts
                if not h.is_arbiter and not h.is_mongos
            ]

        print(f"Hosts to process: {len(hosts_to_process)}")

        if not hosts_to_process:
            print("Warning: No hosts match the sample criteria")
            sys.exit(0)

        total = len(hosts_to_process)
        for i, host in enumerate(hosts_to_process, 1):
            role = "PRIMARY" if host.is_primary else ("SECONDARY" if host.is_secondary else host.type_name)
            shard = host.shard_name or host.replica_set_name or ""
            print(f"\nFetching query targeting for {host.hostname} ({role}) [{i}/{total}]...")

            metrics_data = fetch_query_targeting_for_host(
                client,
                args.project_id,
                host,
                args.granularity,
                period,
            )

            if metrics_data:
                row = build_query_targeting_row(
                    cluster_info.cluster_name,
                    cluster_info.cluster_id,
                    host,
                    metrics_data,
                    args.window_hours,
                    args.granularity,
                    assessment_timestamp,
                )
                all_rows.append(row)

        # Define columns
        columns = [
            "cluster_name", "cluster_id", "shard_name", "hostname", "host_id", "role",
            "objects_ratio_min", "objects_ratio_max", "objects_ratio_mean",
            "objects_ratio_median", "objects_ratio_p95", "objects_ratio_p99",
            "objects_data_points",
            "keys_ratio_min", "keys_ratio_max", "keys_ratio_mean",
            "keys_ratio_median", "keys_ratio_p95", "keys_ratio_p99",
            "keys_data_points",
            "time_window_hours", "granularity", "assessment_timestamp",
        ]

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "query_targeting", args.output, args.timestamp
        )
        rows_written = write_csv(output_path, all_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary
        if all_rows:
            print("\nQuery targeting summary:")
            print("  Objects ratio (docs scanned / docs returned):")

            # Find worst offenders
            worst_objects = sorted(
                [r for r in all_rows if r["objects_ratio_max"] is not None],
                key=lambda x: x["objects_ratio_max"],
                reverse=True
            )[:5]

            for row in worst_objects:
                print(f"    {row['hostname']:40s} max={row['objects_ratio_max']:.1f}, "
                      f"mean={row['objects_ratio_mean']:.1f}")

            print("\n  Keys ratio (keys scanned / docs returned):")
            worst_keys = sorted(
                [r for r in all_rows if r["keys_ratio_max"] is not None],
                key=lambda x: x["keys_ratio_max"],
                reverse=True
            )[:5]

            for row in worst_keys:
                print(f"    {row['hostname']:40s} max={row['keys_ratio_max']:.1f}, "
                      f"mean={row['keys_ratio_mean']:.1f}")

            # Overall cluster stats
            all_obj_means = [r["objects_ratio_mean"] for r in all_rows if r["objects_ratio_mean"]]
            all_key_means = [r["keys_ratio_mean"] for r in all_rows if r["keys_ratio_mean"]]

            if all_obj_means:
                cluster_obj_avg = sum(all_obj_means) / len(all_obj_means)
                print(f"\n  Cluster avg objects ratio: {cluster_obj_avg:.2f}")
            if all_key_means:
                cluster_key_avg = sum(all_key_means) / len(all_key_means)
                print(f"  Cluster avg keys ratio: {cluster_key_avg:.2f}")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
