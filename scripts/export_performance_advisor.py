#!/usr/bin/env python3
"""
Export Performance Advisor index recommendations to CSV.

This script queries Performance Advisor for EACH host in the cluster and
aggregates recommendations. For sharded clusters with many nodes, the same
index may be recommended by multiple hosts with different metrics.

The aggregation strategy:
1. Query each host individually (Performance Advisor is host-level)
2. Group recommendations by namespace + index definition
3. Track which hosts/shards recommend each index
4. Calculate weighted averages for metrics

Outputs:
- performance_advisor.csv: All index recommendations with aggregation info

Usage:
    python export_performance_advisor.py --project-id <PID> --cluster-id <CID>
    python export_performance_advisor.py --project-id <PID> --cluster-id <CID> --duration 86400000

Environment variables required:
    OM_BASE_URL: Ops Manager base URL
    OM_PUBLIC_KEY: API public key
    OM_PRIVATE_KEY: API private key
"""

import argparse
import json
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
    hours_to_ms,
    print_progress,
    DEFAULT_WINDOW_HOURS,
)


def index_to_key(index_def: List[Dict[str, int]]) -> str:
    """Convert index definition to a hashable key for grouping."""
    # Sort the index fields and convert to JSON string
    return json.dumps(index_def, sort_keys=True)


def index_to_string(index_def: List[Dict[str, int]]) -> str:
    """Convert index definition to human-readable string."""
    parts = []
    for field_spec in index_def:
        for field, direction in field_spec.items():
            parts.append(f"{field}: {direction}")
    return "{ " + ", ".join(parts) + " }"


def fetch_suggestions_for_host(
    client,
    project_id: str,
    host,
    duration: Optional[int],
    since: Optional[int],
) -> Tuple[List[Dict], List[Dict]]:
    """Fetch Performance Advisor suggestions for a single host.

    Returns tuple of (suggestions, shapes).
    """
    try:
        result = client.performance_advisor.get_suggested_indexes(
            project_id=project_id,
            host_id=host.id,  # Performance Advisor uses the host ID hash
            duration=duration,
            since=since,
            as_obj=False,  # Get raw dicts for easier processing
        )

        suggestions = result.get("suggestedIndexes", [])
        shapes = result.get("shapes", [])
        return suggestions, shapes

    except Exception as e:
        print(f"  Warning: Could not get suggestions for {host.hostname}: {e}")
        return [], []


def join_suggestion_with_shape(
    suggestion: Dict,
    shapes: List[Dict],
) -> Dict[str, Any]:
    """Join a suggestion with its shape data to get full statistics.

    The Performance Advisor API returns suggestions and shapes separately.
    The suggestion's 'impact' field contains shape IDs that it would improve.
    """
    # Get the first impact shape ID (primary query pattern)
    impact_ids = suggestion.get("impact", [])
    shape_data = None

    if impact_ids:
        # Find the matching shape
        for shape in shapes:
            if shape.get("id") == impact_ids[0]:
                shape_data = shape
                break

    return {
        "namespace": suggestion.get("namespace", ""),
        "index": suggestion.get("index", []),
        "weight": suggestion.get("weight", 0),
        "suggestion_id": suggestion.get("id", ""),
        # From shape data
        "avg_ms": shape_data.get("avgMs", 0) if shape_data else None,
        "count": shape_data.get("count", 0) if shape_data else None,
        "inefficiency_score": shape_data.get("inefficiencyScore", 0) if shape_data else None,
        # Get operation stats if available
        "avg_docs_scanned": None,
        "avg_docs_returned": None,
    }

    # Try to get operation-level stats
    if shape_data and shape_data.get("operations"):
        ops = shape_data["operations"]
        if ops:
            first_op = ops[0]
            stats = first_op.get("stats", {})
            return {
                **suggestion_data,
                "avg_docs_scanned": stats.get("nScanned"),
                "avg_docs_returned": stats.get("nReturned"),
            }

    return suggestion_data


def aggregate_recommendations(
    all_host_results: Dict[str, List[Dict]],
    cluster_name: str,
    cluster_id: str,
    duration_ms: Optional[int],
    since_timestamp: Optional[int],
    assessment_timestamp: str,
) -> List[Dict[str, Any]]:
    """Aggregate recommendations across all hosts.

    Groups by namespace + index definition and tracks which hosts/shards
    recommend each index.
    """
    # Group by namespace + index key
    grouped = defaultdict(lambda: {
        "hosts": [],
        "shards": set(),
        "total_count": 0,
        "total_weight": 0,
        "avg_ms_values": [],
        "inefficiency_scores": [],
        "sample_suggestion": None,
    })

    for host_info, recommendations in all_host_results.items():
        hostname, shard_name, host_type = host_info

        for rec in recommendations:
            namespace = rec["namespace"]
            index_key = index_to_key(rec["index"])
            key = (namespace, index_key)

            group = grouped[key]
            group["hosts"].append(hostname)
            if shard_name:
                group["shards"].add(shard_name)
            group["total_count"] += rec.get("count") or 0
            group["total_weight"] += rec.get("weight") or 0

            if rec.get("avg_ms") is not None:
                group["avg_ms_values"].append((rec["avg_ms"], rec.get("count") or 1))
            if rec.get("inefficiency_score") is not None:
                group["inefficiency_scores"].append(
                    (rec["inefficiency_score"], rec.get("count") or 1)
                )

            if group["sample_suggestion"] is None:
                group["sample_suggestion"] = rec

    # Build output rows
    rows = []
    for (namespace, index_key), group in grouped.items():
        sample = group["sample_suggestion"]
        if not sample:
            continue

        # Parse namespace into database and collection
        db_name, collection = namespace.split(".", 1) if "." in namespace else (namespace, "")

        # Calculate weighted average for avg_ms
        weighted_avg_ms = None
        if group["avg_ms_values"]:
            total_weight = sum(w for _, w in group["avg_ms_values"])
            if total_weight > 0:
                weighted_avg_ms = sum(v * w for v, w in group["avg_ms_values"]) / total_weight

        # Calculate weighted average for inefficiency score
        weighted_inefficiency = None
        if group["inefficiency_scores"]:
            total_weight = sum(w for _, w in group["inefficiency_scores"])
            if total_weight > 0:
                weighted_inefficiency = sum(v * w for v, w in group["inefficiency_scores"]) / total_weight

        rows.append({
            "cluster_name": cluster_name,
            "cluster_id": cluster_id,
            "database": db_name,
            "collection": collection,
            "namespace": namespace,
            "index_json": json.dumps(sample["index"]),
            "index_readable": index_to_string(sample["index"]),
            "weight": group["total_weight"],
            "execution_count": group["total_count"],
            "avg_ms": weighted_avg_ms,
            "inefficiency_score": weighted_inefficiency,
            "avg_docs_scanned": sample.get("avg_docs_scanned"),
            "avg_docs_returned": sample.get("avg_docs_returned"),
            "recommending_hosts_count": len(group["hosts"]),
            "recommending_hosts": ", ".join(sorted(set(group["hosts"]))),
            "recommending_shards": ", ".join(sorted(group["shards"])) if group["shards"] else None,
            "duration_ms": duration_ms,
            "since_timestamp": since_timestamp,
            "assessment_timestamp": assessment_timestamp,
        })

    # Sort by weight (descending)
    rows.sort(key=lambda x: x["weight"], reverse=True)

    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Export Performance Advisor index recommendations to CSV",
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

    assessment_timestamp = iso_timestamp()

    # Set up API stats tracking
    api_stats = APIStats(verbose=args.verbose) if (args.verbose or args.show_stats) else None

    # Store results by (hostname, shard_name, host_type)
    all_host_results: Dict[Tuple[str, str, str], List[Dict]] = {}

    with config.create_client(api_stats=api_stats) as client:
        # Get cluster information
        print("\nFetching cluster topology...")
        cluster_info = get_cluster_info(client, args.project_id, args.cluster_id)

        print(f"Cluster: {cluster_info.cluster_name}")
        print(f"Type: {cluster_info.cluster_type.value}")
        print(f"Total hosts: {len(cluster_info.hosts)}")

        # Filter out arbiters (no Performance Advisor data) and mongos
        hosts_to_query = [
            h for h in cluster_info.hosts
            if not h.is_arbiter and not h.is_mongos
        ]
        print(f"Hosts to query: {len(hosts_to_query)}")

        if not hosts_to_query:
            print("Warning: No eligible hosts found")
            sys.exit(0)

        total = len(hosts_to_query)
        total_suggestions = 0

        for i, host in enumerate(hosts_to_query, 1):
            role = "PRIMARY" if host.is_primary else ("SECONDARY" if host.is_secondary else host.type_name)
            shard = host.shard_name or host.replica_set_name or ""
            print(f"\nQuerying {host.hostname}:{host.port} ({role}) [{i}/{total}]...")

            suggestions, shapes = fetch_suggestions_for_host(
                client,
                args.project_id,
                host,
                duration_ms,
                args.since,
            )

            if suggestions:
                print(f"  Found {len(suggestions)} suggestions")
                total_suggestions += len(suggestions)

                # Join suggestions with shapes
                enriched = []
                for suggestion in suggestions:
                    joined = {
                        "namespace": suggestion.get("namespace", ""),
                        "index": suggestion.get("index", []),
                        "weight": suggestion.get("weight", 0),
                        "suggestion_id": suggestion.get("id", ""),
                        "avg_ms": None,
                        "count": None,
                        "inefficiency_score": None,
                        "avg_docs_scanned": None,
                        "avg_docs_returned": None,
                    }

                    # Find matching shape
                    impact_ids = suggestion.get("impact", [])
                    if impact_ids:
                        for shape in shapes:
                            if shape.get("id") == impact_ids[0]:
                                joined["avg_ms"] = shape.get("avgMs")
                                joined["count"] = shape.get("count")
                                joined["inefficiency_score"] = shape.get("inefficiencyScore")

                                # Get operation stats
                                ops = shape.get("operations", [])
                                if ops:
                                    stats = ops[0].get("stats", {})
                                    joined["avg_docs_scanned"] = stats.get("nScanned")
                                    joined["avg_docs_returned"] = stats.get("nReturned")
                                break

                    enriched.append(joined)

                host_key = (host.hostname, shard, host.type_name)
                all_host_results[host_key] = enriched
            else:
                print(f"  No suggestions")

        print(f"\nTotal suggestions across all hosts: {total_suggestions}")

        # Aggregate recommendations
        print("Aggregating recommendations...")
        aggregated_rows = aggregate_recommendations(
            all_host_results,
            cluster_info.cluster_name,
            cluster_info.cluster_id,
            duration_ms,
            args.since,
            assessment_timestamp,
        )

        print(f"Unique recommendations after aggregation: {len(aggregated_rows)}")

        # Define columns
        columns = [
            "cluster_name", "cluster_id",
            "database", "collection", "namespace",
            "index_json", "index_readable",
            "weight", "execution_count",
            "avg_ms", "inefficiency_score",
            "avg_docs_scanned", "avg_docs_returned",
            "recommending_hosts_count", "recommending_hosts", "recommending_shards",
            "duration_ms", "since_timestamp", "assessment_timestamp",
        ]

        # Write CSV
        output_path = get_output_path(
            cluster_info.cluster_name, "performance_advisor", args.output, args.timestamp
        )
        rows_written = write_csv(output_path, aggregated_rows, columns)
        print(f"\nWrote: {output_path} ({rows_written} rows)")

        # Print summary of top recommendations
        if aggregated_rows:
            print("\nTop 10 index recommendations by weight:")
            for i, row in enumerate(aggregated_rows[:10], 1):
                print(f"  {i}. {row['namespace']}")
                print(f"     Index: {row['index_readable']}")
                avg_ms_str = f"{row['avg_ms']:.1f}" if row['avg_ms'] else 'N/A'
                print(f"     Weight: {row['weight']}, Executions: {row['execution_count']}, "
                      f"Avg ms: {avg_ms_str}")
                if row['recommending_shards']:
                    print(f"     Shards: {row['recommending_shards']}")

    # Print API statistics if requested
    if api_stats and args.show_stats:
        api_stats.print_summary()


if __name__ == "__main__":
    main()
