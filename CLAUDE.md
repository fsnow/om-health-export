# Claude Session Notes - om-health-export

## Project Overview
Export health check data from MongoDB Ops Manager to CSV files.

## Dependencies
- `opsmanager` library from [python-mongodb-ops-manager](https://github.com/fsnow/python-mongodb-ops-manager)
- `requests` (required)
- `openpyxl` (only for csvs_to_xlsx.py Excel conversion)

## Test Environment
- Ops Manager URL: http://98.91.236.168:8081
- Project ID: 692625b6fdf49864879dbf61
- Cluster ID (omdemo_rs1): 69262b16fdf49864879dd479

## Key Notes

### Profiler/Slow Queries
- `export_profiler_summary.py` requires elevated API permissions (Project Data Access Read Only)
- Use `--skip profiler` if you get USER_UNAUTHORIZED errors
- The `namespaces` endpoint works with read-only but only returns namespace names, not statistics

### Single-File Bundle
- `generate_bundle.py` creates `om_health_check.py` (~230KB) with embedded opsmanager library
- For restricted environments where pip install is difficult
- Only requires `requests` to be installed

### Performance Advisor
- Operates at host level, not cluster level
- For sharded clusters, queries each host individually and aggregates
- `inefficiencyScore` = Query Targeting ratio (use directly, don't recalculate)

### Sharded Cluster Support
- All scripts auto-detect topology (replica set vs sharded cluster)
- For sharded clusters: finds all shard cluster IDs and processes each
- mongos routers have `clusterId: null` in process listings
- Shard members appear as `REPLICA_PRIMARY`/`REPLICA_SECONDARY` (not `SHARD_PRIMARY`)

## Scripts

| Script | Purpose |
|--------|---------|
| `export_all.py` | Orchestrates all export scripts |
| `export_cluster_info.py` | Cluster config and topology |
| `export_database_sizes.py` | Database size metrics |
| `export_opcounters.py` | Operational volume |
| `export_process_metrics.py` | CPU, memory, connections |
| `export_query_targeting.py` | Query targeting ratios |
| `export_performance_advisor.py` | Index recommendations |
| `export_profiler_summary.py` | Slow query summary (requires elevated permissions) |
| `export_disk_stats.py` | Disk space and IOPS |
| `csvs_to_xlsx.py` | Convert CSVs to Excel |
| `check_dependencies.py` | Verify dependencies |
| `generate_bundle.py` | Create single-file bundle |
| `config.py` | Shared configuration and utilities |
