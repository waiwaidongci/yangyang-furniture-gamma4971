from psycopg.types.json import Jsonb


def retrieve(conn, run_id, lock=False):
    statement = "SELECT * FROM upholstery_ledgers WHERE run_id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (run_id,)).fetchone()


def save(conn, run_id, state, actor_id):
    conn.execute(
        """INSERT INTO upholstery_ledgers(run_id,state,updated_by,updated_at)
        VALUES (%s,%s,%s,now())
        ON CONFLICT(run_id) DO UPDATE SET state=EXCLUDED.state,
            updated_by=EXCLUDED.updated_by, updated_at=now()""",
        (run_id, Jsonb(state), actor_id),
    )
    return retrieve(conn, run_id)
