"""Step 1 - ingestion: load all four CSVs into one DuckDB store (staging).

Row identity: `_rn` is the physical line number in the source file (header = line 1), also
for rows that follow a malformed line, so every ledger entry can be found in the original file.
(Records with line breaks inside quoted fields would shift this; the real files have none.)

* Every column is loaded as text; nothing is parsed or dropped silently here.
* Only allow-listed columns are read; absent optional columns become NULL.
* Physically malformed lines (wrong column count, bad quoting) are not loaded
  but are recorded by DuckDB; normalize.py copies them into the reject ledger.
"""
import csv
from pathlib import Path

import duckdb

from .config import SCHEMA
from .errors import PipelineInputError


def _q(path) -> str:
    return str(path).replace("'", "''")


def ingest(con, data_dir) -> dict:
    data_dir = Path(data_dir)
    if not data_dir.is_dir():
        raise PipelineInputError(f"Data folder not found: {data_dir}")
    counts = {}
    con.execute("CREATE TABLE malformed_lines (source_file VARCHAR, line BIGINT)")
    for table, spec in SCHEMA.items():
        path = data_dir / f"{table}.csv"
        if not path.is_file():
            raise PipelineInputError(f"Missing file: {path} (expected patients.csv, "
                                     "conditions.csv, medications.csv, observations.csv)")
        try:
            with open(path, newline="", encoding="utf-8-sig") as fh:
                header = next(csv.reader(fh), [])
        except UnicodeDecodeError:
            raise PipelineInputError(f"{path.name}: not UTF-8 text. Re-save the file as UTF-8 and run again.")
        names = [h.strip().lstrip("\ufeff").lower() for h in header]
        if len(set(names)) != len(names):
            raise PipelineInputError(f"{path.name}: duplicate column names in the header: {header}")
        by_lower = {h.strip().lstrip("\ufeff").lower(): h for h in header}
        missing = [c for c in spec["required"] if c.lower() not in by_lower]
        if missing:
            raise PipelineInputError(
                f"{path.name}: required column(s) missing: {', '.join(missing)}. "
                f"Found: {', '.join(header)}")
        cols_def = ", ".join("'" + h.lstrip("\ufeff").replace("'", "''") + "': 'VARCHAR'" for h in header)
        select = []
        for col in spec["required"] + spec["optional"]:
            actual = by_lower.get(col.lower())
            select.append(f'"{actual}" AS "{col}"' if actual else f'NULL::VARCHAR AS "{col}"')
        try:
            con.execute(f"""
                CREATE TABLE stg_raw AS
                SELECT row_number() OVER () AS _rn, {', '.join(select)}
                FROM read_csv('{_q(path)}', auto_detect=false, header=true, columns={{{cols_def}}},
                              delim=',', quote='"', escape='"', ignore_errors=true, strict_mode=false,
                              store_rejects=true, rejects_table='csv_rej_{table}',
                              rejects_scan='csv_scan_{table}')
            """)
        except duckdb.Error as e:
            raise PipelineInputError(f"{path.name}: could not be read as CSV ({str(e).splitlines()[0]})")
        # _rn counts only the rows that loaded; turn it into the physical file line
        duck_lines = [r[0] for r in con.execute(
            f"SELECT DISTINCT line FROM csv_rej_{table} ORDER BY line").fetchall()] \
            if _exists(con, f"csv_rej_{table}") else []
        bad_lines = duck_lines
        if duck_lines:
            py_lines = _physical_bad_lines(path, len(header))
            if len(py_lines) == len(duck_lines):
                bad_lines = py_lines
        for line in bad_lines:
            con.execute("INSERT INTO malformed_lines VALUES (?, ?)", [f"{table}.csv", line])
        con.execute("CREATE OR REPLACE TEMP TABLE thr (c BIGINT)")
        for j, line in enumerate(bad_lines):
            con.execute("INSERT INTO thr VALUES (?)", [line - 2 - j])   # loaded rows before this bad line
        con.execute(f"""CREATE TABLE stg_{table} AS
                        SELECT r._rn + 1 + (SELECT count(*) FROM thr WHERE thr.c < r._rn) AS _rn,
                               r.* EXCLUDE (_rn)
                        FROM stg_raw r""")
        con.execute("DROP TABLE stg_raw")
        counts[table] = con.execute(f"SELECT count(*) FROM stg_{table}").fetchone()[0]
    return counts


def _physical_bad_lines(path, ncols):
    """Physical start line of every record whose column count is wrong (header = line 1).

    DuckDB's own reject line numbers drift when a file mixes \\n and \\r\\n endings, so the
    positions come from csv.reader.line_num; DuckDB is only used to cross-check the count.
    """
    found = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        prev = reader.line_num
        for row in reader:
            if row and len(row) != ncols:
                found.append(prev + 1)
            prev = reader.line_num
    return found


def _exists(con, name) -> bool:
    return con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = ?", [name]).fetchone()[0] > 0
