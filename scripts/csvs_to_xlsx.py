#!/usr/bin/env python3
"""
Convert multiple CSV files into a single Excel workbook with one tab per CSV.

Usage:
    python csvs_to_xlsx.py <input_directory> [output_file.xlsx]

Examples:
    python csvs_to_xlsx.py output/2025-12-02
    python csvs_to_xlsx.py output/2025-12-02 health_check_report.xlsx
"""

import argparse
import csv
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter


def sanitize_sheet_name(name: str) -> str:
    """Sanitize a string to be a valid Excel sheet name.

    Excel sheet names:
    - Max 31 characters
    - Cannot contain: \\ / * ? : [ ]
    - Cannot be blank
    """
    # Remove invalid characters
    invalid_chars = ['\\', '/', '*', '?', ':', '[', ']']
    for char in invalid_chars:
        name = name.replace(char, '_')

    # Truncate to 31 characters
    if len(name) > 31:
        name = name[:31]

    # Ensure not blank
    if not name.strip():
        name = "Sheet"

    return name


def extract_short_name(filename: str, cluster_name: str = None) -> str:
    """Extract a shorter, meaningful tab name from the CSV filename.

    Input:  mycluster_cluster_config_2025-12-02.csv
    Output: cluster_config
    """
    name = filename.replace('.csv', '')

    # Try to extract the middle part (data type)
    parts = name.split('_')

    # Remove timestamp suffix if present
    # New format: YYYY-MM-DD_HHmm (last two parts)
    # Legacy format: YYYY-MM-DD (last part only)
    if len(parts) >= 2:
        # Check for new format: last part is HHmm (4 digits) and second-to-last is YYYY-MM-DD
        if (len(parts[-1]) == 4 and parts[-1].isdigit() and
            len(parts[-2]) == 10 and parts[-2][4] == '-' and parts[-2][7] == '-'):
            parts = parts[:-2]
        # Check for legacy format: last part is YYYY-MM-DD
        elif len(parts[-1]) == 10 and parts[-1][4] == '-' and parts[-1][7] == '-':
            parts = parts[:-1]

    # If we know the cluster name, remove it from the beginning
    if cluster_name:
        cluster_parts = cluster_name.split('_')
        while parts and cluster_parts and parts[0] == cluster_parts[0]:
            parts.pop(0)
            cluster_parts.pop(0)

    # Join remaining parts
    short_name = '_'.join(parts) if parts else name

    return sanitize_sheet_name(short_name)


def csv_to_sheet(workbook: Workbook, csv_path: Path, sheet_name: str) -> int:
    """Add a CSV file as a new sheet in the workbook.

    Returns the number of data rows (excluding header).
    """
    sheet = workbook.create_sheet(title=sheet_name)

    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.reader(f)
        rows = list(reader)

    if not rows:
        return 0

    # Write data to sheet
    for row_idx, row in enumerate(rows, start=1):
        for col_idx, value in enumerate(row, start=1):
            cell = sheet.cell(row=row_idx, column=col_idx)

            # Try to convert to number if possible
            try:
                if '.' in value:
                    cell.value = float(value)
                else:
                    cell.value = int(value)
            except (ValueError, TypeError):
                cell.value = value

    # Format header row
    if rows:
        header_fill = PatternFill(start_color='E8EAED', end_color='E8EAED', fill_type='solid')
        header_font = Font(bold=True)

        for col_idx in range(1, len(rows[0]) + 1):
            cell = sheet.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font

        # Freeze header row
        sheet.freeze_panes = 'A2'

        # Auto-size columns (estimate based on content)
        for col_idx, header in enumerate(rows[0], start=1):
            max_length = len(str(header))

            # Sample first 100 rows for column width
            for row in rows[1:101]:
                if col_idx <= len(row):
                    max_length = max(max_length, len(str(row[col_idx - 1])))

            # Set column width (add padding, cap at 50)
            adjusted_width = min(max_length + 2, 50)
            sheet.column_dimensions[get_column_letter(col_idx)].width = adjusted_width

    return len(rows) - 1  # Exclude header


def parse_csv_filename(filename: str) -> tuple[str, str, str]:
    """Parse a CSV filename into cluster name, data type, and timestamp.

    Expected format: <cluster_name>_<data_type>_<YYYY-MM-DD_HHmm>.csv
    Example: mycluster_cluster_config_2025-12-02_1430.csv
             -> ('mycluster', 'cluster_config', '2025-12-02_1430')

    Also supports legacy format without time:
    Example: mycluster_cluster_config_2025-12-02.csv
             -> ('mycluster', 'cluster_config', '2025-12-02')

    Returns:
        Tuple of (cluster_name, data_type, timestamp) or (filename, '', '') if parsing fails.
    """
    name = filename.replace('.csv', '')
    parts = name.split('_')

    # Data type keywords that separate cluster name from data type
    data_types = ['cluster', 'topology', 'database', 'process', 'query',
                  'performance', 'profiler', 'opcounters', 'shard', 'disk']

    # Find timestamp part - either YYYY-MM-DD_HHmm (2 parts) or YYYY-MM-DD (1 part)
    timestamp_part = ''
    timestamp_start_idx = len(parts)

    for i, part in enumerate(parts):
        # Check for date format YYYY-MM-DD
        if len(part) == 10 and part[4] == '-' and part[7] == '-':
            timestamp_start_idx = i
            # Check if next part is time (HHmm format - 4 digits)
            if i + 1 < len(parts) and len(parts[i + 1]) == 4 and parts[i + 1].isdigit():
                timestamp_part = f"{part}_{parts[i + 1]}"
            else:
                timestamp_part = part
            break

    # Find where the data type starts
    cluster_end_idx = timestamp_start_idx
    for i, part in enumerate(parts[:timestamp_start_idx]):
        if part in data_types:
            cluster_end_idx = i
            break

    cluster_name = '_'.join(parts[:cluster_end_idx]) if cluster_end_idx > 0 else ''
    data_type = '_'.join(parts[cluster_end_idx:timestamp_start_idx])

    return (cluster_name, data_type, timestamp_part)


def group_csvs_by_cluster(csv_files: list[Path]) -> dict[str, list[Path]]:
    """Group CSV files by their cluster prefix.

    Returns:
        Dict mapping cluster_name to list of CSV paths.
    """
    groups = {}
    for csv_file in csv_files:
        cluster_name, _, _ = parse_csv_filename(csv_file.name)
        if not cluster_name:
            cluster_name = '_unknown'
        if cluster_name not in groups:
            groups[cluster_name] = []
        groups[cluster_name].append(csv_file)
    return groups


def create_workbook_for_cluster(
    csv_files: list[Path],
    cluster_name: str,
    output_path: Path
) -> None:
    """Create an Excel workbook from CSV files for a single cluster."""
    workbook = Workbook()
    workbook.remove(workbook.active)

    print(f"Converting {len(csv_files)} CSV files to Excel...")
    print(f"Output: {output_path}")
    print()

    used_names = set()

    for csv_file in sorted(csv_files):
        short_name = extract_short_name(csv_file.name, cluster_name)

        # Handle duplicate names
        base_name = short_name
        counter = 1
        while short_name in used_names:
            suffix = f"_{counter}"
            short_name = base_name[:31 - len(suffix)] + suffix
            counter += 1
        used_names.add(short_name)

        row_count = csv_to_sheet(workbook, csv_file, short_name)
        print(f"  {short_name}: {row_count} rows")

    workbook.save(output_path)
    print()
    print(f"Created: {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description='Convert CSV files to a multi-tab Excel workbook',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    parser.add_argument(
        'input_dir',
        help='Directory containing CSV files'
    )
    parser.add_argument(
        'output_file',
        nargs='?',
        help='Output Excel file (default: auto-generate from cluster name and date)'
    )
    parser.add_argument(
        '--cluster-name',
        help='Only process CSVs for this cluster (default: process all, grouping by cluster)'
    )

    args = parser.parse_args()

    input_dir = Path(args.input_dir)

    if not input_dir.exists():
        print(f"Error: Directory not found: {input_dir}")
        sys.exit(1)

    if not input_dir.is_dir():
        print(f"Error: Not a directory: {input_dir}")
        sys.exit(1)

    # Find all CSV files
    csv_files = sorted(input_dir.glob('*.csv'))

    if not csv_files:
        print(f"Error: No CSV files found in {input_dir}")
        sys.exit(1)

    # Group CSVs by cluster prefix
    cluster_groups = group_csvs_by_cluster(csv_files)

    # Filter to specific cluster if requested
    if args.cluster_name:
        if args.cluster_name not in cluster_groups:
            print(f"Error: No CSV files found for cluster '{args.cluster_name}'")
            print(f"Available clusters: {', '.join(sorted(cluster_groups.keys()))}")
            sys.exit(1)
        cluster_groups = {args.cluster_name: cluster_groups[args.cluster_name]}

    # If output file specified, only allow single cluster
    if args.output_file and len(cluster_groups) > 1:
        print(f"Error: Cannot specify output file when multiple clusters found.")
        print(f"Found clusters: {', '.join(sorted(cluster_groups.keys()))}")
        print(f"Use --cluster-name to select one, or let the script auto-generate filenames.")
        sys.exit(1)

    print(f"Found {len(csv_files)} CSV files for {len(cluster_groups)} cluster(s)")
    print()

    # Process each cluster
    created_files = []
    for cluster_name, cluster_csvs in sorted(cluster_groups.items()):
        # Determine output path
        if args.output_file:
            output_path = Path(args.output_file)
        else:
            # Extract date from first CSV
            _, _, date_part = parse_csv_filename(cluster_csvs[0].name)
            if date_part:
                output_name = f"{cluster_name}_{date_part}.xlsx"
            else:
                output_name = f"{cluster_name}.xlsx"
            output_path = input_dir.parent / output_name

        create_workbook_for_cluster(cluster_csvs, cluster_name, output_path)
        created_files.append(output_path)

    # Final summary
    if len(created_files) > 1:
        print("=" * 50)
        print(f"Created {len(created_files)} Excel files:")
        for f in created_files:
            print(f"  {f}")

    print()
    print("Upload to Google Drive and open with Google Sheets.")


if __name__ == '__main__':
    main()
