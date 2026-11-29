"""agent-trajectories-v1: pinned parquet -> rows.jsonl under the private root. Needs pyarrow, not lcc:

    uv run -q --no-project --with pyarrow==22.0.0 python -I export_rows.py [--root DIR]

Refuses to run if a data file's sha256 differs from the pin. Reads only traj_id, instance_id, model and messages
(never `resolved` or `patch`); rows are written in file order, row-group order, row order.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

REVISION = "08e109b4a59eaeebf80e4675cd125d42e7ac99a4"
FILES = {  # sha256 measured 2026-11-29; equal to the Hub's LFS sha256 for this revision
    "tool-00000-of-00008.parquet": "ac76e9efe75978f83d4daec98a55604587dd58b0f1509364893b8778cbf5b487",
    "tool-00001-of-00008.parquet": "2d3a4fcdb89bf4ec4485a1abc41d92645a446d115705cbe882dd5fe148afec3a",
    "tool-00002-of-00008.parquet": "13a95587cfc2fac8e2d6130b25167c02362add1cf969888574328a49dc8ad319",
    "tool-00003-of-00008.parquet": "677831f640fb14e5b7bc02fd2aa729c05cd2068750777eaf877084de03157594",
    "tool-00004-of-00008.parquet": "e41ffbd3f9d1571917ac5b9f4d0108ded4799d9776f597a054203467135a5715",
    "tool-00005-of-00008.parquet": "487a3a6bc8d00c4d2e6ace23da10a82c03349ada8b0f6758d5abf8c7f7fa61d4",
    "tool-00006-of-00008.parquet": "c20d2fc45e67af5d5c6d4c91ca7dfeac69cbaf40442bc2bfe7bac528a99e4b59",
    "tool-00007-of-00008.parquet": "29b684a990ec25345e9c7ade1b8287a6e41fa7fbabd4734f45420ed29280c868",
}
COLUMNS = ["traj_id", "instance_id", "model", "messages"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("TRAJ_ROOT", Path.home() / ".lcc/bench/agent-trajectories-v1"))
    root = Path(ap.parse_args().root)
    import pyarrow as pa
    import pyarrow.parquet as pq

    tmp = root / "rows.jsonl.tmp"
    n = 0
    with tmp.open("w", encoding="utf-8") as out:
        for name in FILES:
            data = (root / "data" / name).read_bytes()  # hashed and parsed from the same bytes
            if hashlib.sha256(data).hexdigest() != FILES[name]:
                raise SystemExit(f"{name}: sha256 differs from the pin; refusing to run")
            f = pq.ParquetFile(pa.BufferReader(data))
            for g in range(f.num_row_groups):
                for row in f.read_row_group(g, columns=COLUMNS).to_pylist():
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    n += 1
    tmp.replace(root / "rows.jsonl")
    print(f"rows: {n}")


if __name__ == "__main__":
    main()
