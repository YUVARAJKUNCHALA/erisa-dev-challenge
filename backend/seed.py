"""Import the bundled fictional CSVs in dependency order; safe to repeat."""
from pathlib import Path
from app import database, startup
from imports import import_data

root = Path(__file__).resolve().parent.parent
startup()
with database() as conn:
    for kind in ('accounts', 'claims', 'payments', 'activities'):
        report = import_data(conn, kind, (root / 'data' / f'{kind}.csv').read_bytes())
        print(f"{kind}: {report['added']} added, {report['updated']} updated, {report['skipped']} unchanged, {len(report['errors'])} rejected, {len(report['warnings'])} warnings")
        for item in report['errors']:
            print(f"  line {item['row']}: {item['message']}")
