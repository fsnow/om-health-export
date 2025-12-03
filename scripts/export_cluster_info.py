#!/usr/bin/env python3
"""
Export cluster configuration and topology to CSV.

Outputs:
- cluster_config.csv: General cluster configuration
- topology.csv: Detailed member topology

Usage:
    python export_cluster_info.py --project-id <PID> --cluster-id <CID>
    python export_cluster_info.py --project-id <PID> --cluster-id <CID> --output ./output

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import sys
from datetime import datetime
from typing import Any, Dict, List

from config import (
    APIStats,
    Config,
    ClusterInfo,
    get_cluster_info,
    get_output_path,
    write_csv,
    iso_timestamp,
    print_progress,
)


def build_cluster_config_row(
    cluster_info: ClusterInfo,
    project_id: str,
    assessment_timestamp: str,
) -> Dict[str, Any]:
    """Build a row for cluster_config.csv."""

    # Count node types
    num_mongos = sum(1 for h in cluster_info.hosts if h.is_mongos)
    num_csrs = sum(1 for h in cluster_info.hosts if "CONFIG" in (h.type_name or "").upper())
    num_shards = len(cluster_info.shard_cluster_ids) if cluster_info.is_sharded else 0

    # Get MongoDB version from first host (should be consistent across cluster)
    mongodb_version = None
    fcv = None  # FCV not directly available from API, would need admin command
    for host in cluster_info.hosts:
        if host.version:
            mongodb_version = host.version
            break

    # Detect auth and SSL from hosts
    auth_enabled = None
    ssl_enabled = None
    for host in cluster_info.hosts:
        if host.ssl_enabled is not None:
            ssl_enabled = host.ssl_enabled
        if host.auth_mechanism_name is not None:
            auth_enabled = host.auth_mechanism_name not in ("NONE", "")
        break

    return {
        "cluster_name": cluster_info.cluster_name,
        "cluster_id": cluster_info.cluster_id,
        "project_id": project_id,
        "cluster_type": cluster_info.cluster_type.value if cluster_info.cluster_type else "UNKNOWN",
        "mongodb_version": mongodb_version,
        "fcv": fcv,
        "num_shards": num_shards,
        "num_mongos": num_mongos,
        "num_csrs": num_csrs,
        "num_total_hosts": len(cluster_info.hosts),
        "auth_enabled": auth_enabled,
        "ssl_enabled": ssl_enabled,
        "backup_enabled": None,  # Would need backup API
        "assessment_timestamp": assessment_timestamp,
    }


def build_topology_rows(
    cluster_info: ClusterInfo,
    project_id: str,
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Build rows for topology.csv."""
    rows = []

    for host in cluster_info.hosts:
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
            if "PRIMARY" in (host.type_name or "").upper():
                role = "CONFIG_PRIMARY"
            else:
                role = "CONFIG_SECONDARY"
        else:
            role = host.replica_state_name or "UNKNOWN"

        # Determine shard name
        shard_name = host.shard_name
        if not shard_name and "CONFIG" in (host.type_name or "").upper():
            shard_name = "configRS"

        rows.append({
            "cluster_name": cluster_info.cluster_name,
            "cluster_id": cluster_info.cluster_id,
            "rs_name": host.replica_set_name,
            "shard_name": shard_name,
            "hostname": host.hostname,
            "port": host.port,
            "host_id": host.id,
            "process_id": host.host_port,
            "role": role,
            "type_name": host.type_name,
            "version": host.version,
            "hidden": host.hidden,
            "hidden_secondary": host.hidden_secondary,
            "arbiter": host.is_arbiter,
            "slave_delay_sec": host.slave_delay_sec,
            "last_ping": host.last_ping,
            "uptime_msec": host.uptime_msec,
            "data_size_bytes": host.last_data_size_bytes,
            "index_size_bytes": host.last_index_size_bytes,
            "ssl_enabled": host.ssl_enabled,
            "profiler_enabled": host.profiler_enabled,
            "logs_enabled": host.logs_enabled,
            "alerts_enabled": host.alerts_enabled,
            "assessment_timestamp": assessment_timestamp,
        })

    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Export cluster configuration and topology to CSV",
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
    print(f"Rate limit: {config.rate_limit} req/sec")

    assessment_timestamp = iso_timestamp()

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")
        print(f"Total hosts: {len(cluster_info.hosts)}")

        if cluster_info.is_sharded:
            print(f"Shards: {len(cluster_info.shard_cluster_ids)}")

        # Build cluster config row
        config_row = build_cluster_config_row(
            cluster_info, args.project_id, assessment_timestamp
        )

        # Build topology rows
        topology_rows = build_topology_rows(
            cluster_info, args.project_id, assessment_timestamp
        )

        # Write CSVs
        config_path = get_output_path(
            cluster_info.cluster_name, "cluster_config", args.output, args.timestamp
        )
        topology_path = get_output_path(
            cluster_info.cluster_name, "topology", args.output, args.timestamp
        )

        # Define column order for cluster_config
        config_columns = [
            "cluster_name", "cluster_id", "project_id", "cluster_type",
            "mongodb_version", "fcv", "num_shards", "num_mongos", "num_csrs",
            "num_total_hosts", "auth_enabled", "ssl_enabled", "backup_enabled",
            "assessment_timestamp",
        ]

        # Define column order for topology
        topology_columns = [
            "cluster_name", "cluster_id", "rs_name", "shard_name",
            "hostname", "port", "host_id", "process_id",
            "role", "type_name", "version",
            "hidden", "hidden_secondary", "arbiter", "slave_delay_sec",
            "last_ping", "uptime_msec",
            "data_size_bytes", "index_size_bytes",
            "ssl_enabled", "profiler_enabled", "logs_enabled", "alerts_enabled",
            "assessment_timestamp",
        ]

        write_csv(config_path, [config_row], config_columns)
        print(f"\nWrote: {config_path}")

        rows_written = write_csv(topology_path, topology_rows, topology_columns)
        print(f"Wrote: {topology_path} ({rows_written} hosts)")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
