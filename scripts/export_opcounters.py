#!/usr/bin/env python3
"""
Export operational volume metrics (opcounters) to CSV.

Provides proper statistical analysis (min/max/mean/median/p95) from actual
time-series data - a significant improvement over manual "ballpark" Y-axis
readings from charts.

Outputs:
- cluster_opcounters.csv: Aggregated across entire cluster
- shard_opcounters.csv: Per-shard breakdown (for sharded clusters)

Usage:
    python export_opcounters.py --project-id <PID> --cluster-id <CID>
    python export_opcounters.py --project-id <PID> --cluster-id <CID> --window-hours 24

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import sys
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from config import (
    APIStats,
    Config,
    ClusterInfo,
    get_cluster_info,
    get_primaries_by_shard,
    get_output_path,
    write_csv,
    iso_timestamp,
    calculate_stats,
    hours_to_period,
    print_progress,
    DEFAULT_WINDOW_HOURS,
)


# Opcounter metrics
OPCOUNTER_METRICS = [
    "OPCOUNTER_QUERY",
    "OPCOUNTER_CMD",
    "OPCOUNTER_GETMORE",
    "OPCOUNTER_INSERT",
    "OPCOUNTER_UPDATE",
    "OPCOUNTER_DELETE",
]

# Friendly names for operations
OPERATION_NAMES = {
    "OPCOUNTER_QUERY": "query",
    "OPCOUNTER_CMD": "command",
    "OPCOUNTER_GETMORE": "getmore",
    "OPCOUNTER_INSERT": "insert",
    "OPCOUNTER_UPDATE": "update",
    "OPCOUNTER_DELETE": "delete",
}


def extract_values_with_timestamps(measurements, metric_name: str) -> List[Tuple[str, float]]:
    """Extract all non-null values with their timestamps for a metric.

    Returns:
        List of (timestamp, value) tuples
    """
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            return [(dp.timestamp, dp.value) for dp in measurement.data_points if dp.value is not None]
    return []


def extract_values(measurements, metric_name: str) -> List[float]:
    """Extract all non-null values for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            return [dp.value for dp in measurement.data_points if dp.value is not None]
    return []


def fetch_opcounters_for_host(
    client,
    project_id: str,
    host,
    granularity: str,
    period: str,
) -> Dict[str, List[Tuple[str, float]]]:
    """Fetch opcounter time-series data for a single host.

    Returns:
        {metric: [(timestamp, value), ...]}
    """
    try:
        measurements = client.measurements.host(
            project_id=project_id,
            host_id=host.id,
            granularity=granularity,
            period=period,
            metrics=OPCOUNTER_METRICS,
        )

        return {
            metric: extract_values_with_timestamps(measurements, metric)
            for metric in OPCOUNTER_METRICS
        }
    except Exception as e:
        print(f"  Warning: Could not get opcounters for {host.hostname}: {e}")
        return {}


def get_window_start(timestamp_str: str, granularity: str) -> str:
    """Calculate the window start time from the end timestamp and granularity.

    The API returns timestamps that represent the END of each measurement window.
    This function calculates the START of that window.

    Args:
        timestamp_str: ISO timestamp (end of window)
        granularity: PT1M (1 minute) or PT1H (1 hour)

    Returns:
        ISO timestamp for start of window
    """
    # Parse the timestamp
    # Handle both formats: with and without microseconds
    try:
        if '.' in timestamp_str:
            ts = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
        else:
            ts = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
    except ValueError:
        return timestamp_str  # Return as-is if parsing fails

    # Calculate window duration
    if granularity == "PT1M":
        delta = timedelta(minutes=1)
    elif granularity == "PT1H":
        delta = timedelta(hours=1)
    else:
        return timestamp_str

    # Calculate start time
    start_ts = ts - delta

    # Format back to ISO string
    return start_ts.strftime('%Y-%m-%dT%H:%M:%SZ')


def find_max_window(data_with_timestamps: List[Tuple[str, float]], granularity: str) -> Tuple[Optional[str], Optional[str]]:
    """Find the window (start, end) where the maximum value occurred.

    Args:
        data_with_timestamps: List of (timestamp, value) tuples
        granularity: PT1M or PT1H

    Returns:
        (max_window_start, max_window_end) or (None, None) if no data
    """
    if not data_with_timestamps:
        return None, None

    # Find the data point with maximum value
    max_ts, max_val = max(data_with_timestamps, key=lambda x: x[1])

    # Calculate window start
    window_start = get_window_start(max_ts, granularity)
    window_end = max_ts

    return window_start, window_end


def build_shard_rows(
    cluster_name: str,
    cluster_id: str,
    shard_name: str,
    opcounter_data: Dict[str, Dict[str, List[Tuple[str, float]]]],
    window_hours: int,
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Build rows for shard_opcounters.csv (one row per operation type per granularity)."""
    rows = []

    for granularity, metrics_data in opcounter_data.items():
        for metric, data_with_ts in metrics_data.items():
            if not data_with_ts:
                continue

            # Extract just values for stats calculation
            values = [v for ts, v in data_with_ts]
            stats = calculate_stats(values)
            op_name = OPERATION_NAMES.get(metric, metric)

            # Find when max occurred
            max_window_start, max_window_end = find_max_window(data_with_ts, granularity)

            rows.append({
                "cluster_name": cluster_name,
                "cluster_id": cluster_id,
                "shard_name": shard_name,
                "operation_type": op_name,
                "granularity": granularity,
                "min": stats["min"],
                "max": stats["max"],
                "max_window_start": max_window_start,
                "max_window_end": max_window_end,
                "mean": stats["mean"],
                "median": stats["median"],
                "p95": stats["p95"],
                "p99": stats["p99"],
                "data_points": stats["count"],
                "time_window_hours": window_hours,
                "assessment_timestamp": assessment_timestamp,
            })

    return rows


def aggregate_cluster_stats(
    all_shard_data: Dict[str, Dict[str, Dict[str, List[Tuple[str, float]]]]],
) -> Dict[str, Dict[str, List[Tuple[str, float]]]]:
    """Aggregate opcounter data across all shards.

    For each time point, sum the values across all shards to get
    cluster-wide totals.

    Args:
        all_shard_data: {shard_name: {granularity: {metric: [(timestamp, value), ...]}}}

    Returns:
        {granularity: {metric: [(timestamp, summed_value), ...]}}
    """
    aggregated = {}

    # Get all granularities from first shard
    granularities = set()
    for shard_data in all_shard_data.values():
        granularities.update(shard_data.keys())

    for granularity in granularities:
        aggregated[granularity] = {}

        for metric in OPCOUNTER_METRICS:
            # Collect all shard data for this metric and granularity
            shard_data_lists = []
            for shard_data in all_shard_data.values():
                if granularity in shard_data and metric in shard_data[granularity]:
                    if shard_data[granularity][metric]:
                        shard_data_lists.append(shard_data[granularity][metric])

            if not shard_data_lists:
                continue

            # Find minimum length
            min_len = min(len(d) for d in shard_data_lists)

            # Sum across shards at each time point, keeping timestamp from first shard
            summed = []
            for i in range(min_len):
                # Use timestamp from first shard
                timestamp = shard_data_lists[0][i][0]
                total = sum(d[i][1] for d in shard_data_lists if i < len(d))
                summed.append((timestamp, total))

            aggregated[granularity][metric] = summed

    return aggregated


# Granularities to collect
GRANULARITIES = ["PT1M", "PT1H"]


def fetch_opcounters_multi_granularity(
    client,
    project_id: str,
    host,
    period: str,
) -> Dict[str, Dict[str, List[float]]]:
    """Fetch opcounter time-series data for a host at multiple granularities.

    Returns:
        {granularity: {metric: [values]}}
    """
    result = {}

    for granularity in GRANULARITIES:
        data = fetch_opcounters_for_host(client, project_id, host, granularity, period)
        if data:
            result[granularity] = data

    return result


def main():
    parser = argparse.ArgumentParser(
        description="Export operational volume metrics (opcounters) to CSV",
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
        help="Primary granularity (default: PT1M). Note: Both PT1M and PT1H are always collected.",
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
    print(f"Granularities: {', '.join(GRANULARITIES)}")

    assessment_timestamp = iso_timestamp()
    period = hours_to_period(args.window_hours)

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    shard_rows = []
    cluster_rows = []
    all_shard_data = {}

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")

        if cluster_info.is_sharded:
            # Sharded cluster - get opcounters from each shard's primary
            primaries = get_primaries_by_shard(
                cluster_info.hosts, cluster_info.shard_cluster_ids
            )
            print(f"Shards: {len(cluster_info.shard_cluster_ids)}")
            print(f"Primaries found: {len(primaries)}")

            total = len(primaries)
            for i, (shard_cluster_id, host) in enumerate(primaries.items(), 1):
                shard_name = host.shard_name or host.replica_set_name
                print(f"\nFetching opcounters for {shard_name} ({i}/{total})...")

                opcounter_data = fetch_opcounters_multi_granularity(
                    client,
                    args.project_id,
                    host,
                    period,
                )

                if opcounter_data:
                    all_shard_data[shard_name] = opcounter_data

                    # Build per-shard rows
                    rows = build_shard_rows(
                        cluster_info.cluster_name,
                        cluster_info.cluster_id,
                        shard_name,
                        opcounter_data,
                        args.window_hours,
                        assessment_timestamp,
                    )
                    shard_rows.extend(rows)

            # Aggregate across all shards for cluster-wide stats
            print("\nAggregating cluster-wide statistics...")
            aggregated_data = aggregate_cluster_stats(all_shard_data)

            cluster_rows = build_shard_rows(
                cluster_info.cluster_name,
                cluster_info.cluster_id,
                "ALL_SHARDS",
                aggregated_data,
                args.window_hours,
                assessment_timestamp,
            )

        else:
            # Replica set - find the primary
            primary = None
            for host in cluster_info.hosts:
                if host.is_primary:
                    primary = host
                    break

            if not primary:
                print("Error: No PRIMARY found in cluster", file=sys.stderr)
                sys.exit(1)

            print(f"\nPrimary: {primary.hostname}:{primary.port}")
            print("Fetching opcounters...")

            opcounter_data = fetch_opcounters_multi_granularity(
                client,
                args.project_id,
                primary,
                period,
            )

            if opcounter_data:
                # For replica sets, cluster and shard are the same
                cluster_rows = build_shard_rows(
                    cluster_info.cluster_name,
                    cluster_info.cluster_id,
                    primary.replica_set_name or cluster_info.cluster_name,
                    opcounter_data,
                    args.window_hours,
                    assessment_timestamp,
                )
                shard_rows = cluster_rows.copy()

        # Define columns
        columns = [
            "cluster_name", "cluster_id", "shard_name", "operation_type",
            "granularity",
            "min", "max", "max_window_start", "max_window_end",
            "mean", "median", "p95", "p99",
            "data_points", "time_window_hours",
            "assessment_timestamp",
        ]

        # Write cluster-level CSV
        cluster_path = get_output_path(
            cluster_info.cluster_name, "cluster_opcounters", args.output, args.timestamp
        )
        rows_written = write_csv(cluster_path, cluster_rows, columns)
        print(f"\nWrote: {cluster_path} ({rows_written} rows)")

        # Write shard-level CSV (for sharded clusters)
        if cluster_info.is_sharded:
            shard_path = get_output_path(
                cluster_info.cluster_name, "shard_opcounters", args.output, args.timestamp
            )
            rows_written = write_csv(shard_path, shard_rows, columns)
            print(f"Wrote: {shard_path} ({rows_written} rows)")

        # Print summary (PT1M granularity)
        print("\nCluster-wide opcounter summary (PT1M):")
        for row in cluster_rows:
            if row['granularity'] == 'PT1M':
                print(f"  {row['operation_type']:12s}: "
                      f"min={row['min']:.1f}, max={row['max']:.1f}, "
                      f"mean={row['mean']:.1f}, median={row['median']:.1f}")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
