"""Offline design check. Run with python3 docs/verification/dot_insight_sql.py.

All observations, cases and ranks are synthetic. No provider or site I/O.
"""
import sqlite3


def build_sample():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE version(
            report INTEGER, rev INTEGER, visible INTEGER, active INTEGER,
            report_day TEXT, case_id INTEGER, rank_score INTEGER,
            PRIMARY KEY(report, rev)
        );
        CREATE TABLE published(report INTEGER PRIMARY KEY, rev INTEGER);
        CREATE VIEW eligible AS
            SELECT v.* FROM version v JOIN published p USING(report, rev)
            WHERE visible=1 AND active=1;
    """)
    # Cases 1..100, then 20 additional reports about the first 20 cases.
    for i in range(1, 121):
        db.execute("INSERT INTO version VALUES (?,1,1,1,'2026-12-24',?,?)",
                   (i, (i - 1) % 100 + 1, 200 - i))
        db.execute("INSERT INTO published VALUES (?,1)", (i,))
    db.executescript("""
        INSERT INTO version VALUES
            (1,0,1,1,'2026-12-24',900,900),
            (2,2,0,1,'2026-12-24',901,901),
            (121,1,0,1,'2026-12-24',902,902),
            (122,1,1,0,'2026-12-24',903,903),
            (123,1,1,1,'2026-12-25',904,904);
        INSERT INTO published VALUES (121,1),(122,1),(123,1);
        CREATE TEMP VIEW scoped AS SELECT * FROM eligible
            WHERE report_day >= '2026-12-01' AND report_day < '2026-12-25';
    """)
    return db


def check_coverage(db):
    facts = "SELECT count(*), count(DISTINCT case_id) FROM scoped"
    # rank_score stands in for ordering by relevance. The LIMIT applies only to citations.
    evidence = "SELECT report, rev, case_id FROM scoped ORDER BY rank_score DESC, report LIMIT ?"
    for k in (3, 10, 50, 120):
        total = db.execute(facts).fetchone()
        citations = db.execute(evidence, (k,)).fetchall()
        assert total == (120, 100)
        assert len(citations) == k
        assert all(rev == 1 and case <= 100 for _, rev, case in citations)
        print(f"k={k}: reports={total[0]} cases={total[1]} citations={len(citations)}"
              f" cases_in_citations={len({r[2] for r in citations})}")
    db.execute("DELETE FROM published WHERE report=1")
    assert db.execute(facts).fetchone() == (119, 100)  # case 1 is still cited by report 101
    assert all(row[0] != 1 for row in db.execute(evidence, (120,)))
    db.execute("DELETE FROM published WHERE report=101")
    assert db.execute(facts).fetchone() == (118, 99)
    print("unpublish: reports=118 cases=99")


def check_market(db):
    # Fictitious consecutive sessions. Integer cents avoid floating point boundary error.
    db.executescript("""
        CREATE TABLE sessions(day TEXT PRIMARY KEY, prev TEXT);
        INSERT INTO sessions VALUES
          ('2026-12-17',NULL),('2026-12-18','2026-12-17'),('2026-12-21','2026-12-18'),
          ('2026-12-22','2026-12-21'),('2026-12-23','2026-12-22');
        CREATE TABLE quotes(day TEXT, price INTEGER, currency TEXT, kind TEXT);
        INSERT INTO quotes VALUES
          ('2026-12-17',10000,'USD','close'),('2026-12-18',9500,'USD','close'),
          ('2026-12-18',9500,'USD','close'),('2026-12-21',9026,'USD','close'),
          ('2026-12-22',8000,'USD','forecast'),('2026-12-22',7000,'KRW','close'),
          ('2026-12-23',7000,'USD','close');
        CREATE VIEW prices AS SELECT day, min(price) cents FROM quotes
          WHERE currency='USD' AND kind='close' AND price>0
          GROUP BY day HAVING count(DISTINCT price)=1;
    """)
    query = """
        SELECT s.day, CASE
          WHEN p.cents IS NULL OR q.cents IS NULL THEN 'unknown'
          WHEN 100*q.cents <= 95*p.cents THEN 'drop'
          ELSE 'other' END
        FROM sessions s LEFT JOIN prices p ON p.day=s.prev
        LEFT JOIN prices q ON q.day=s.day
        WHERE s.day BETWEEN ? AND ? ORDER BY s.day
    """
    window = ('2026-12-18', '2026-12-23')
    rows = db.execute(query, window).fetchall()
    assert [label for _, label in rows] == ['drop', 'other', 'unknown', 'unknown']
    print("market:", rows)
    db.execute("INSERT INTO quotes VALUES ('2026-12-18',9700,'USD','close')")
    assert all(x == 'unknown' for _, x in db.execute(query, window))
    print("conflicting quote: excluded for both affected sessions")


if __name__ == "__main__":
    connection = build_sample()
    try:
        check_coverage(connection)
        check_market(connection)
    finally:
        connection.close()
