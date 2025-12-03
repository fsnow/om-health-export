"""
Configuration and shared utilities for health check export scripts.

This module provides:
- Configuration loading from YAML files and environment variables
- Shared utility functions for CSV output, statistics, and cluster detection
- Common constants and defaults
"""

import csv
import os
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass, field

from opsmanager import OpsManagerClient
from opsmanager.types import Host, Cluster, ClusterType


# Default configuration values
DEFAULT_RATE_LIMIT = 2.0  # requests per second (conservative for production)
DEFAULT_TIMEOUT = 30.0  # seconds
DEFAULT_WINDOW_HOURS = 24
DEFAULT_GRANULARITY = "PT1M"  # 1 minute


class APIStats:
    """Track API call statistics for monitoring rate limiting effectiveness."""

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.call_count = 0
        self.start_time: Optional[float] = None
        self.call_times: List[float] = []  # timestamps of each call

    def on_request(self, method: str, url: str, kwargs: Dict) -> None:
        """Callback invoked before each API request."""
        now = time.time()

        if self.start_time is None:
            self.start_time = now

        self.call_count += 1
        self.call_times.append(now)

        if self.verbose:
            # Extract just the path from URL for cleaner output
            path = url.split("/api/public/v1.0/")[-1] if "/api/public/v1.0/" in url else url
            print(f"  API [{self.call_count}]: {method} {path}")

    def on_response(self, response) -> None:
        """Callback invoked after each API response."""
        pass  # Could track response times, status codes, etc.

    def get_summary(self) -> Dict[str, Any]:
        """Get summary statistics."""
        if not self.call_times or self.start_time is None:
            return {
                "total_calls": 0,
                "elapsed_seconds": 0,
                "actual_rate": 0,
            }

        elapsed = time.time() - self.start_time
        actual_rate = self.call_count / elapsed if elapsed > 0 else 0

        # Calculate intervals between consecutive calls
        intervals = []
        for i in range(1, len(self.call_times)):
            intervals.append(self.call_times[i] - self.call_times[i - 1])

        avg_interval = sum(intervals) / len(intervals) if intervals else 0
        min_interval = min(intervals) if intervals else 0
        max_interval = max(intervals) if intervals else 0

        return {
            "total_calls": self.call_count,
            "elapsed_seconds": round(elapsed, 2),
            "actual_rate": round(actual_rate, 2),
            "avg_interval_ms": round(avg_interval * 1000, 1),
            "min_interval_ms": round(min_interval * 1000, 1),
            "max_interval_ms": round(max_interval * 1000, 1),
        }

    def print_summary(self) -> None:
        """Print a summary of API call statistics."""
        stats = self.get_summary()

        if stats["total_calls"] == 0:
            print("\nAPI Statistics: No calls made")
            return

        print(f"\n{'=' * 50}")
        print("API Statistics")
        print(f"{'=' * 50}")
        print(f"  Total API calls:    {stats['total_calls']}")
        print(f"  Elapsed time:       {stats['elapsed_seconds']:.1f} seconds")
        print(f"  Actual rate:        {stats['actual_rate']:.2f} calls/second")
        if stats['total_calls'] > 1:
            print(f"  Avg interval:       {stats['avg_interval_ms']:.0f} ms")
            print(f"  Min interval:       {stats['min_interval_ms']:.0f} ms")
            print(f"  Max interval:       {stats['max_interval_ms']:.0f} ms")
        print(f"{'=' * 50}")


@dataclass
class Config:
    """Configuration for Ops Manager API access."""
    base_url: str
    public_key: str
    private_key: str
    rate_limit: float = DEFAULT_RATE_LIMIT
    timeout: float = DEFAULT_TIMEOUT
    verify_ssl: bool = True

    @classmethod
    def from_env(cls) -> "Config":
        """Load configuration from environment variables.

        Required environment variables:
            OM_BASE_URL: Ops Manager base URL
            OM_PUBLIC_KEY: API public key
            OM_PRIVATE_KEY: API private key

        Optional environment variables:
            OM_RATE_LIMIT: Requests per second (default: 2.0)
            OM_TIMEOUT: Request timeout in seconds (default: 30.0)
            OM_VERIFY_SSL: Verify SSL certificates (default: true)
        """
        base_url = os.environ.get("OM_BASE_URL")
        public_key = os.environ.get("OM_PUBLIC_KEY")
        private_key = os.environ.get("OM_PRIVATE_KEY")

        if not all([base_url, public_key, private_key]):
            missing = []
            if not base_url:
                missing.append("OM_BASE_URL")
            if not public_key:
                missing.append("OM_PUBLIC_KEY")
            if not private_key:
                missing.append("OM_PRIVATE_KEY")
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")

        return cls(
            base_url=base_url,
            public_key=public_key,
            private_key=private_key,
            rate_limit=float(os.environ.get("OM_RATE_LIMIT", DEFAULT_RATE_LIMIT)),
            timeout=float(os.environ.get("OM_TIMEOUT", DEFAULT_TIMEOUT)),
            verify_ssl=os.environ.get("OM_VERIFY_SSL", "true").lower() == "true",
        )

    @classmethod
    def from_yaml(cls, path: str) -> "Config":
        """Load configuration from a YAML file.

        Expected YAML structure:
            base_url: https://ops-manager.example.com
            public_key: your-public-key
            private_key: your-private-key
            rate_limit: 2.0  # optional
            timeout: 30.0    # optional
            verify_ssl: true # optional
        """
        try:
            import yaml
        except ImportError:
            raise ImportError("PyYAML is required for YAML config files. Install with: pip install pyyaml")

        with open(path, "r") as f:
            data = yaml.safe_load(f)

        return cls(
            base_url=data["base_url"],
            public_key=data["public_key"],
            private_key=data["private_key"],
            rate_limit=data.get("rate_limit", DEFAULT_RATE_LIMIT),
            timeout=data.get("timeout", DEFAULT_TIMEOUT),
            verify_ssl=data.get("verify_ssl", True),
        )

    def create_client(
        self,
        api_stats: Optional["APIStats"] = None,
    ) -> OpsManagerClient:
        """Create an OpsManagerClient from this configuration.

        Args:
            api_stats: Optional APIStats instance to track API calls.
        """
        client = OpsManagerClient(
            base_url=self.base_url,
            public_key=self.public_key,
            private_key=self.private_key,
            rate_limit=self.rate_limit,
            timeout=self.timeout,
            verify_ssl=self.verify_ssl,
        )

        if api_stats:
            client.on_request(api_stats.on_request)
            client.on_response(api_stats.on_response)

        return client


@dataclass
class ClusterInfo:
    """Information about a cluster and its topology."""
    cluster_id: str
    cluster_name: str
    cluster_type: ClusterType
    is_sharded: bool
    # For sharded clusters: list of shard cluster IDs
    shard_cluster_ids: List[str] = field(default_factory=list)
    # For sharded clusters: config server replica set cluster ID
    config_cluster_id: Optional[str] = None
    # All hosts in the cluster
    hosts: List[Host] = field(default_factory=list)


def get_cluster_info(
    client: OpsManagerClient,
    project_id: str,
    cluster_id: str,
) -> ClusterInfo:
    """Get comprehensive cluster information including topology detection.

    This handles both replica sets and sharded clusters, finding all
    related shard cluster IDs for sharded clusters.

    Args:
        client: OpsManagerClient instance
        project_id: Project (group) ID
        cluster_id: Cluster ID (can be SHARDED_REPLICA_SET or REPLICA_SET)

    Returns:
        ClusterInfo with topology details
    """
    # Get the target cluster
    target_cluster = client.clusters.get(project_id, cluster_id)

    if not target_cluster.is_sharded:
        # Simple replica set - just get hosts for this cluster
        hosts = client.deployments.list_hosts(project_id, cluster_id=cluster_id)
        return ClusterInfo(
            cluster_id=cluster_id,
            cluster_name=target_cluster.cluster_name,
            cluster_type=target_cluster.type_name,
            is_sharded=False,
            hosts=hosts,
        )

    # Sharded cluster - need to find all shard cluster IDs
    # The API returns separate entries for:
    # - SHARDED_REPLICA_SET (parent)
    # - REPLICA_SET entries for each shard (same name as parent)
    # - CONFIG_SERVER_REPLICA_SET for config servers
    all_clusters = client.clusters.list(project_id)

    shard_cluster_ids = []
    config_cluster_id = None

    for cluster in all_clusters:
        if cluster.cluster_name == target_cluster.cluster_name:
            if cluster.type_name == ClusterType.REPLICA_SET:
                # This is a shard
                shard_cluster_ids.append(cluster.id)
            # Note: CONFIG_SERVER_REPLICA_SET type would be handled here
            # but the ClusterType enum may not include it - check raw response

    # Also check for config server by looking at raw data
    raw_clusters = client.clusters.list(project_id, as_obj=False)
    for cluster in raw_clusters:
        if cluster.get("clusterName") == target_cluster.cluster_name:
            if cluster.get("typeName") == "CONFIG_SERVER_REPLICA_SET":
                config_cluster_id = cluster.get("id")

    # Get all hosts for the entire project, then filter
    # (more efficient than querying each shard separately)
    all_hosts = client.deployments.list_hosts(project_id)

    # Filter to hosts belonging to this sharded cluster
    # Hosts in shards have cluster_id matching shard cluster IDs
    # Config server hosts have cluster_id matching config_cluster_id
    # Mongos routers have cluster_id = None but belong to the sharded cluster
    relevant_cluster_ids = set(shard_cluster_ids)
    if config_cluster_id:
        relevant_cluster_ids.add(config_cluster_id)

    cluster_hosts = []
    for host in all_hosts:
        if host.cluster_id in relevant_cluster_ids:
            cluster_hosts.append(host)
        elif host.is_mongos:
            # Mongos routers don't have a cluster_id but belong to the sharded cluster
            # We include all mongos in the project (typically they belong to one sharded cluster)
            cluster_hosts.append(host)

    return ClusterInfo(
        cluster_id=cluster_id,
        cluster_name=target_cluster.cluster_name,
        cluster_type=target_cluster.type_name,
        is_sharded=True,
        shard_cluster_ids=shard_cluster_ids,
        config_cluster_id=config_cluster_id,
        hosts=cluster_hosts,
    )


def get_primaries_by_shard(
    hosts: List[Host],
    shard_cluster_ids: List[str],
) -> Dict[str, Host]:
    """Get primary host for each shard.

    Args:
        hosts: List of all hosts in the cluster
        shard_cluster_ids: List of shard cluster IDs

    Returns:
        Dict mapping shard cluster ID to primary Host
    """
    primaries = {}
    for host in hosts:
        if host.is_primary and host.cluster_id in shard_cluster_ids:
            primaries[host.cluster_id] = host
    return primaries


def calculate_stats(values: List[float]) -> Dict[str, Optional[float]]:
    """Calculate statistics for a list of values.

    Args:
        values: List of numeric values (None values are filtered out)

    Returns:
        Dict with min, max, mean, median, p95, p99 (None if insufficient data)
    """
    # Filter out None values
    clean_values = [v for v in values if v is not None]

    if not clean_values:
        return {
            "min": None,
            "max": None,
            "mean": None,
            "median": None,
            "p95": None,
            "p99": None,
            "count": 0,
        }

    sorted_values = sorted(clean_values)
    n = len(sorted_values)

    # Calculate percentiles
    def percentile(p: float) -> float:
        k = (n - 1) * p / 100
        f = int(k)
        c = f + 1 if f + 1 < n else f
        return sorted_values[f] + (k - f) * (sorted_values[c] - sorted_values[f])

    return {
        "min": min(sorted_values),
        "max": max(sorted_values),
        "mean": statistics.mean(sorted_values),
        "median": statistics.median(sorted_values),
        "p95": percentile(95) if n >= 2 else sorted_values[-1],
        "p99": percentile(99) if n >= 2 else sorted_values[-1],
        "count": n,
    }


def get_output_path(
    cluster_name: str,
    data_type: str,
    output_dir: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Path:
    """Generate output file path following naming convention.

    Format: <cluster_name>_<data_type>_<YYYY-MM-DD_HHmm>.csv

    Args:
        cluster_name: Name of the cluster
        data_type: Type of data (e.g., "cluster_config", "topology")
        output_dir: Output directory (default: ./output/<date>/)
        timestamp: Timestamp string in YYYY-MM-DD_HHmm format (default: now)

    Returns:
        Path object for the output file
    """
    if timestamp is None:
        timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")

    # Extract date portion for directory
    date_str = timestamp.split("_")[0] if "_" in timestamp else timestamp

    if output_dir is None:
        output_dir = Path("output") / date_str
    else:
        output_dir = Path(output_dir)

    # Create directory if it doesn't exist
    output_dir.mkdir(parents=True, exist_ok=True)

    # Sanitize cluster name for filename
    safe_name = cluster_name.replace("/", "_").replace("\\", "_").replace(" ", "_")

    filename = f"{safe_name}_{data_type}_{timestamp}.csv"
    return output_dir / filename


def generate_run_timestamp() -> str:
    """Generate a timestamp string for a single export run.

    Format: YYYY-MM-DD_HHmm (e.g., 2025-12-02_1430)

    This should be called once at the start of export_all and passed
    to all individual scripts to ensure consistent filenames.
    """
    return datetime.now().strftime("%Y-%m-%d_%H%M")


def write_csv(
    path: Path,
    rows: List[Dict[str, Any]],
    fieldnames: Optional[List[str]] = None,
) -> int:
    """Write rows to a CSV file.

    Args:
        path: Output file path
        rows: List of dicts to write
        fieldnames: Column order (default: keys from first row)

    Returns:
        Number of rows written
    """
    if not rows:
        print(f"Warning: No data to write to {path}")
        return 0

    if fieldnames is None:
        fieldnames = list(rows[0].keys())

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return len(rows)


def iso_timestamp() -> str:
    """Return current timestamp in ISO 8601 format."""
    return datetime.utcnow().isoformat() + "Z"


def hours_to_period(hours: int) -> str:
    """Convert hours to ISO 8601 period string.

    Examples:
        24 -> "P1D"
        48 -> "P2D"
        12 -> "PT12H"
        1 -> "PT1H"
    """
    if hours % 24 == 0:
        days = hours // 24
        return f"P{days}D"
    else:
        return f"PT{hours}H"


def hours_to_ms(hours: int) -> int:
    """Convert hours to milliseconds."""
    return hours * 60 * 60 * 1000


def print_progress(current: int, total: int, prefix: str = "") -> None:
    """Print progress indicator."""
    pct = (current / total * 100) if total > 0 else 0
    print(f"\r{prefix}[{current}/{total}] {pct:.1f}%", end="", flush=True)
    if current >= total:
        print()  # Newline when complete
