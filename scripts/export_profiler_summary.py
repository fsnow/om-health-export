#!/usr/bin/env python3
"""
Export Profiler/slow query summary to CSV.

Uses the Performance Advisor slow query logs API to get slow query data,
then aggregates by namespace and operation type to produce a summary.

For each namespace + operation type combination:
- Slow query count
- Mean, median, P95, P99, max execution time
- Operation type (find, update, command, etc.)

Outputs:
- profiler_summary.csv

Usage:
    python export_profiler_summary.py --project-id <PID> --cluster-id <CID>
    python export_profiler_summary.py --project-id <PID> --cluster-id <CID> --window-hours 24

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from config import (
    APIStats,
    Config,
    ClusterInfo,
    get_cluster_info,
    get_output_path,
    write_csv,
    iso_timestamp,
    calculate_stats,
    hours_to_ms,
    print_progress,
    DEFAULT_WINDOW_HOURS,
)


def parse_slow_query_line(line: str) -> Optional[Dict[str, Any]]:
    """Parse a slow query log line to extract useful information.

    The log line format varies but typically contains:
    - namespace (ns)
    - operation type (command, query, update, etc.)
    - execution time (millis or durationMillis)
    """
    try:
        # Try to parse as JSON first (newer format)
        if line.strip().startswith("{"):
            data = json.loads(line)
            return {
                "namespace": data.get("ns") or data.get("namespace"),
                "operation": data.get("op") or data.get("type") or extract_operation_type(data),
                "millis": data.get("millis") or data.get("durationMillis"),
                "raw": line,
            }

        # Fallback: extract using regex patterns
        ns_match = re.search(r'ns["\s:]+([^\s,"]+)', line)
        millis_match = re.search(r'(?:millis|durationMillis)["\s:]+(\d+)', line)
        op_match = re.search(r'(?:op|type)["\s:]+["\']?(\w+)', line)

        if ns_match and millis_match:
            return {
                "namespace": ns_match.group(1),
                "operation": op_match.group(1) if op_match else "unknown",
                "millis": int(millis_match.group(1)),
                "raw": line,
            }

    except (json.JSONDecodeError, ValueError, AttributeError):
        pass

    return None


def extract_operation_type(data: Dict) -> str:
    """Extract operation type from a parsed log entry."""
    # Check for command type
    if "command" in data:
        cmd = data["command"]
        if isinstance(cmd, dict):
            # The first key is usually the command name
            for key in cmd:
                if key not in ("$db", "lsid", "$clusterTime", "$readPreference"):
                    return key
    return data.get("op", "unknown")


def fetch_slow_queries_for_host(
    client,
    project_id: str,
    host,
    duration: Optional[int],
    since: Optional[int],
    n_logs: int = 20000,
) -> List[Dict[str, Any]]:
    """Fetch slow query logs for a single host."""
    try:
        queries = client.performance_advisor.get_slow_queries(
            project_id=project_id,
            host_id=host.host_port,
            duration=duration,
            since=since,
            n_logs=n_logs,
            as_obj=False,
        )

        parsed = []
        for query in queries:
            line = query.get("line", "")
            parsed_query = parse_slow_query_line(line)
            if parsed_query:
                parsed.append(parsed_query)

        return parsed

    except Exception as e:
        print(f"  Warning: Could not get slow queries for {host.hostname}: {e}")
        return []


def aggregate_slow_queries(
    all_queries: List[Dict[str, Any]],
    cluster_name: str,
    cluster_id: str,
    window_hours: int,
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Aggregate slow queries by namespace and operation type."""

    # Group by (namespace, operation)
    grouped = defaultdict(list)

    for query in all_queries:
        ns = query.get("namespace")
        op = query.get("operation", "unknown")
        millis = query.get("millis")

        if ns and millis is not None:
            key = (ns, op)
            grouped[key].append(millis)

    # Build output rows with statistics
    rows = []

    for (namespace, operation), millis_list in grouped.items():
        if not millis_list:
            continue

        stats = calculate_stats(millis_list)

        # Parse namespace into database and collection
        if "." in namespace:
            db_name, collection = namespace.split(".", 1)
        else:
            db_name = namespace
            collection = ""

        rows.append({
            "cluster_name": cluster_name,
            "cluster_id": cluster_id,
            "database": db_name,
            "collection": collection,
            "namespace": namespace,
            "operation_type": operation,
            "slow_count": len(millis_list),
            "mean_ms": stats["mean"],
            "median_ms": stats["median"],
            "p95_ms": stats["p95"],
            "p99_ms": stats["p99"],
            "min_ms": stats["min"],
            "max_ms": stats["max"],
            "time_window_hours": window_hours,
            "assessment_timestamp": assessment_timestamp,
        })

    # Sort by slow_count descending
    rows.sort(key=lambda x: x["slow_count"], reverse=True)

    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Export Profiler/slow query summary to CSV",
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
        "--duration",
        type=int,
        help="Duration in milliseconds (default: 24 hours = 86400000)",
    )
    parser.add_argument(
        "--window-hours",
        type=int,
        default=DEFAULT_WINDOW_HOURS,
        help=f"Time window in hours (alternative to --duration, default: {DEFAULT_WINDOW_HOURS})",
    )
    parser.add_argument(
        "--since",
        type=int,
        help="Start time in milliseconds since Unix Epoch",
    )
    parser.add_argument(
        "--n-logs",
        type=int,
        default=20000,
        help="Maximum number of log lines to fetch per host (default: 20000)",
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

    # Determine duration
    duration_ms = args.duration
    if duration_ms is None:
        duration_ms = hours_to_ms(args.window_hours)

    print(f"Connecting to Ops Manager: {config.base_url}")
    print(f"Project ID: {args.project_id}")
    print(f"Cluster ID: {args.cluster_id}")
    print(f"Duration: {duration_ms} ms ({duration_ms / 1000 / 60 / 60:.1f} hours)")
    print(f"Max logs per host: {args.n_logs}")
    print(f"Sample mode: {args.sample}")

    assessment_timestamp = iso_timestamp()
    all_queries = []

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")

        # Filter hosts based on sample mode
        if args.sample == "primaries":
            hosts_to_query = [h for h in cluster_info.hosts if h.is_primary]
        elif args.sample == "data_bearing":
            hosts_to_query = [
                h for h in cluster_info.hosts
                if (h.is_primary or h.is_secondary) and "CONFIG" not in (h.type_name or "").upper()
            ]
        else:  # all
            hosts_to_query = [
                h for h in cluster_info.hosts
                if not h.is_arbiter and not h.is_mongos
            ]

        print(f"Hosts to query: {len(hosts_to_query)}")

        if not hosts_to_query:
            print("Warning: No eligible hosts found")
            sys.exit(0)

        total = len(hosts_to_query)

        for i, host in enumerate(hosts_to_query, 1):
            role = "PRIMARY" if host.is_primary else ("SECONDARY" if host.is_secondary else host.type_name)
            shard = host.shard_name or host.replica_set_name or ""
            print(f"\nQuerying {host.hostname}:{host.port} ({role}) [{i}/{total}]...")

            queries = fetch_slow_queries_for_host(
                client,
                args.project_id,
                host,
                duration_ms,
                args.since,
                args.n_logs,
            )

            if queries:
                print(f"  Found {len(queries)} slow queries")
                all_queries.extend(queries)
            else:
                print(f"  No slow queries found")

        print(f"\nTotal slow queries collected: {len(all_queries)}")

        # Aggregate queries
        print("Aggregating by namespace and operation...")
        aggregated_rows = aggregate_slow_queries(
            all_queries,
            cluster_info.cluster_name,
            cluster_info.cluster_id,
            args.window_hours,
            assessment_timestamp,
        )

        print(f"Unique namespace/operation combinations: {len(aggregated_rows)}")

        # Define columns
        columns = [
            "cluster_name", "cluster_id",
            "database", "collection", "namespace",
            "operation_type",
            "slow_count",
            "mean_ms", "median_ms", "p95_ms", "p99_ms", "min_ms", "max_ms",
            "time_window_hours", "assessment_timestamp",
        ]

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "profiler_summary", args.output, args.timestamp
        )
        rows_written = write_csv(output_path, aggregated_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary of top namespaces
        if aggregated_rows:
            print("\nTop 10 namespaces by slow query count:")
            for i, row in enumerate(aggregated_rows[:10], 1):
                print(f"  {i}. {row['namespace']} ({row['operation_type']})")
                print(f"     Count: {row['slow_count']}, "
                      f"Mean: {row['mean_ms']:.1f}ms, "
                      f"P95: {row['p95_ms']:.1f}ms, "
                      f"Max: {row['max_ms']:.1f}ms")

            # Overall statistics
            total_slow = sum(r["slow_count"] for r in aggregated_rows)
            unique_ns = len(set(r["namespace"] for r in aggregated_rows))
            print(f"\nSummary:")
            print(f"  Total slow queries: {total_slow}")
            print(f"  Unique namespaces: {unique_ns}")
            print(f"  Unique namespace/operation combos: {len(aggregated_rows)}")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
