"""Process only the exact operator control command already submitted canonically."""

from sqlalchemy import create_engine, text
from futures_agent_os.adapters.grok_operator import OperatorProcessor
from pathlib import Path
import json
import sys

act = sys.argv[1]
assert act in {"pause", "resume"}
request = "arch008-dependency-skip-" + act + "-20261112"
engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
with engine.begin() as c:
    rows = (
        c.execute(
            text(
                "SELECT request_id,command FROM fao.grok_operator_command WHERE status='PENDING' ORDER BY submitted_at,request_id FOR UPDATE"
            )
        )
        .mappings()
        .all()
    )
    assert [dict(r) for r in rows] == [{"request_id": request, "command": act}]
    assert OperatorProcessor().process_pending(c, limit=1) == 1
    r = dict(
        c.execute(
            text("SELECT request_id,status,processed_at,result FROM fao.grok_operator_command WHERE request_id=:r"),
            {"r": request},
        )
        .mappings()
        .one()
    )
    assert r["status"] == "COMPLETED"
Path(__file__).with_name(act + ".json").write_text(json.dumps(r, default=str, indent=2) + "\n")
print(json.dumps(r, default=str))
