#!/usr/bin/env python3
"""
Export database size metrics to CSV.

For each database on each shard/replica set PRIMARY, exports:
- Data size, storage size, index size
- Collection count, object count, index count

Outputs:
- database_sizes.csv

Usage:
    python export_database_sizes.py --project-id <PID> --cluster-id <CID>
    python export_database_sizes.py --project-id <PID> --cluster-id <CID> --output ./output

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
    get_primaries_by_shard,
    get_output_path,
    write_csv,
    iso_timestamp,
    print_progress,
)


# Database metrics to fetch
DATABASE_METRICS = [
    "DATABASE_DATA_SIZE",
    "DATABASE_STORAGE_SIZE",
    "DATABASE_INDEX_SIZE",
    "DATABASE_COLLECTION_COUNT",
    "DATABASE_OBJECT_COUNT",
    "DATABASE_INDEX_COUNT",
]


def get_latest_value(measurements, metric_name: str) -> Optional[float]:
    """Extract the most recent non-null value for a metric."""
    for measurement in measurements.measurements:
        if measurement.name == metric_name:
            # Find the last non-null value
            for dp in reversed(measurement.data_points):
                if dp.value is not None:
                    return dp.value
    return None


def fetch_database_sizes(
    client,
    project_id: str,
    host,
    cluster_name: str,
    shard_name: Optional[str],
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Fetch database sizes for a single host."""
    rows = []

    # Get list of databases on this host
    try:
        databases = client.deployments.list_databases(project_id, host.id)
    except Exception as e:
        print(f"  Warning: Could not list databases on {host.hostname}: {e}")
        return rows

    for db in databases:
        db_name = db.database_name

        # Skip system databases that don't have meaningful size metrics
        # - local: replication oplog, not useful for sizing
        # - config: only meaningful in sharded clusters, empty on replica sets
        if db_name in ("local", "config"):
            continue

        try:
            # Fetch metrics for this database
            # Use a short period since we only need the latest value
            measurements = client.measurements.database(
                project_id=project_id,
                host_id=host.id,
                database_name=db_name,
                granularity="PT1H",
                period="PT1H",
                metrics=DATABASE_METRICS,
            )

            row = {
                "cluster_name": cluster_name,
                "cluster_id": host.cluster_id,
                "shard_name": shard_name or host.replica_set_name,
                "hostname": host.hostname,
                "host_id": host.id,
                "database_name": db_name,
                "data_size_bytes": get_latest_value(measurements, "DATABASE_DATA_SIZE"),
                "storage_size_bytes": get_latest_value(measurements, "DATABASE_STORAGE_SIZE"),
                "index_size_bytes": get_latest_value(measurements, "DATABASE_INDEX_SIZE"),
                "collection_count": get_latest_value(measurements, "DATABASE_COLLECTION_COUNT"),
                "object_count": get_latest_value(measurements, "DATABASE_OBJECT_COUNT"),
                "index_count": get_latest_value(measurements, "DATABASE_INDEX_COUNT"),
                "assessment_timestamp": assessment_timestamp,
            }
            rows.append(row)

        except Exception as e:
            print(f"  Warning: Could not get metrics for {db_name} on {host.hostname}: {e}")

    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Export database size metrics to CSV",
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

    assessment_timestamp = iso_timestamp()
    all_rows = []

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")

        if cluster_info.is_sharded:
            # Sharded cluster - get primaries for each shard
            primaries = get_primaries_by_shard(
                cluster_info.hosts, cluster_info.shard_cluster_ids
            )
            print(f"Shards: {len(cluster_info.shard_cluster_ids)}")
            print(f"Primaries found: {len(primaries)}")

            total = len(primaries)
            for i, (shard_cluster_id, host) in enumerate(primaries.items(), 1):
                shard_name = host.shard_name or host.replica_set_name
                print(f"\nProcessing shard {shard_name} ({i}/{total})...")
                print(f"  Primary: {host.hostname}:{host.port}")

                rows = fetch_database_sizes(
                    client,
                    args.project_id,
                    host,
                    cluster_info.cluster_name,
                    shard_name,
                    assessment_timestamp,
                )
                all_rows.extend(rows)
                print(f"  Databases: {len(rows)}")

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
            print("Fetching database sizes...")

            rows = fetch_database_sizes(
                client,
                args.project_id,
                primary,
                cluster_info.cluster_name,
                None,
                assessment_timestamp,
            )
            all_rows.extend(rows)
            print(f"Databases: {len(rows)}")

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "database_sizes", args.output, args.timestamp
        )

        columns = [
            "cluster_name", "cluster_id", "shard_name",
            "hostname", "host_id", "database_name",
            "data_size_bytes", "storage_size_bytes", "index_size_bytes",
            "collection_count", "object_count", "index_count",
            "assessment_timestamp",
        ]

        rows_written = write_csv(output_path, all_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary
        if all_rows:
            total_data = sum(r["data_size_bytes"] or 0 for r in all_rows)
            total_storage = sum(r["storage_size_bytes"] or 0 for r in all_rows)
            total_index = sum(r["index_size_bytes"] or 0 for r in all_rows)

            print(f"\nSummary:")
            print(f"  Total data size: {total_data / 1024 / 1024 / 1024:.2f} GB")
            print(f"  Total storage size: {total_storage / 1024 / 1024 / 1024:.2f} GB")
            print(f"  Total index size: {total_index / 1024 / 1024 / 1024:.2f} GB")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
