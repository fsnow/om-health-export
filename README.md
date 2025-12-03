# MongoDB Ops Manager Health Check Export

Export health check data from MongoDB Ops Manager to CSV files for analysis.

## Features

- Export cluster configuration and topology
- Database size metrics
- Operational volume (opcounters) with multiple granularities
- Process-level metrics (CPU, memory, connections)
- Query targeting ratios
- Performance Advisor index recommendations
- Disk partition space and IOPS
- Optional Excel conversion

## Requirements

- Python 3.9+
- `requests` library
- `opsmanager` library (from [python-mongodb-ops-manager](https://github.com/fsnow/python-mongodb-ops-manager))
- `openpyxl` library (only for Excel conversion)

## Installation

```bash
# Clone this repo
git clone https://github.com/fsnow/om-health-export.git
cd om-health-export

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Install opsmanager library
pip install /path/to/python-mongodb-ops-manager
# OR
pip install git+https://github.com/fsnow/python-mongodb-ops-manager.git

# Verify installation
python scripts/check_dependencies.py
```

## Usage

### Environment Variables

```bash
export OM_BASE_URL="https://ops-manager.example.com:8080"
export OM_PUBLIC_KEY="your_public_key"
export OM_PRIVATE_KEY="your_private_key"
```

### Run All Exports

```bash
python scripts/export_all.py --project-id <PROJECT_ID> --cluster-id <CLUSTER_ID>
```

### Options

```
--project-id      Ops Manager Project (Group) ID (required)
--cluster-id      Cluster ID (required)
--window-hours    Time window in hours for metrics (default: 24)
--granularity     Metrics granularity: PT1M, PT1H (default: PT1M)
--sample          Host sampling: all, primaries, data_bearing (default: all)
--output          Output directory (default: ./output/)
--skip            Scripts to skip (e.g., --skip profiler performance_advisor)
--only            Only run specific scripts (e.g., --only cluster_info opcounters)
--continue-on-error  Continue if a script fails
--quiet           Only show summary output
```

### Examples

```bash
# Basic export
python scripts/export_all.py --project-id 123abc --cluster-id 456def

# Skip profiler (requires elevated permissions)
python scripts/export_all.py --project-id 123abc --cluster-id 456def --skip profiler

# Only export topology and opcounters
python scripts/export_all.py --project-id 123abc --cluster-id 456def --only cluster_info opcounters

# 48-hour window with hourly granularity
python scripts/export_all.py --project-id 123abc --cluster-id 456def --window-hours 48 --granularity PT1H
```

### Convert to Excel

```bash
python scripts/csvs_to_xlsx.py ./output
```

## Output Files

| File | Description |
|------|-------------|
| `cluster_config.csv` | Cluster configuration summary |
| `topology.csv` | All hosts with roles, versions, settings |
| `database_sizes.csv` | Database size metrics (data, storage, index) |
| `cluster_opcounters.csv` | Operational volume aggregated across cluster |
| `shard_opcounters.csv` | Per-shard opcounters (sharded clusters only) |
| `process_metrics.csv` | CPU, memory, connections per host |
| `query_targeting.csv` | Query targeting efficiency ratios |
| `performance_advisor.csv` | Index recommendations |
| `profiler_summary.csv` | Slow query summary (requires permissions) |
| `disk_stats.csv` | Disk space and IOPS per partition |

## Single-File Bundle

For environments where installing packages is difficult (air-gapped networks, restricted pip access), a single-file bundle is available that embeds all dependencies except `requests`.

### Generate Bundle

```bash
python scripts/generate_bundle.py --output om_health_check.py
```

### Use Bundle

```bash
# Only requires: pip install requests
python om_health_check.py --project-id <PID> --cluster-id <CID>
```

The bundle produces identical output to `export_all.py`.

## API Permissions

Most exports work with **Project Read Only** API key permissions. However:

- `profiler_summary` requires elevated permissions (Project Data Access Read Only or higher)
- Use `--skip profiler` if you get `USER_UNAUTHORIZED` errors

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
| `export_profiler_summary.py` | Slow query summary |
| `export_disk_stats.py` | Disk space and IOPS |
| `csvs_to_xlsx.py` | Convert CSVs to Excel |
| `check_dependencies.py` | Verify dependencies |
| `generate_bundle.py` | Create single-file bundle |
| `config.py` | Shared configuration and utilities |

## License

Apache 2.0
