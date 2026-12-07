"""Принадлежность сохранённых контестов группам Codeforces."""


def save_group(conn, contest_id, group_id):
    if not group_id:
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS contest_groups (
            contest_id INTEGER PRIMARY KEY,
            group_id TEXT NOT NULL
        )
    """)
    conn.execute("""
        INSERT INTO contest_groups VALUES (?, ?)
        ON CONFLICT(contest_id) DO UPDATE SET group_id = excluded.group_id
    """, (int(contest_id), group_id))


def load_groups(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='contest_groups' AND type='table'").fetchone():
        return {}
    return dict(conn.execute("SELECT contest_id, group_id FROM contest_groups"))
