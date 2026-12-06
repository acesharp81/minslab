import json

from sqlalchemy import create_engine, delete, event, select, update
from sqlalchemy.orm import Session

from app.db import Base
from app.models import AnalysisRun, ClassificationProjection, Notice
from app.routers.notices import current_classification_notice_ids, projected_classification_condition
from app.services.analyzer import CURRENT_CRITERIA_VERSION
from app.services.classification_projection import install_projection


def run(notice_id, code="2", **overrides):
    values = dict(notice_id=notice_id, run_type="deep_ai", status="success",
                  model_name="test", input_hash="x" * 64,
                  result_json=json.dumps({"criteria_version": CURRENT_CRITERIA_VERSION,
                                          "classification_code": code}))
    values.update(overrides)
    return AnalysisRun(**values)


def fixture(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'projection.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        n = Notice(stage="prenotice", notice_no="test", title="AI 구축")
        db.add(n)
        db.commit()
        return engine, n.id


def code(db, notice_id):
    return db.scalar(select(ClassificationProjection.classification_code).where(
        ClassificationProjection.notice_id == notice_id))


def test_projection_tracks_inserts_failures_simple_and_rollback(tmp_path):
    engine, nid = fixture(tmp_path)
    with Session(engine) as db:
        db.add(run(nid))
        db.commit()
        assert code(db, nid) == "2"
        db.add(run(nid, "1", status="failed"))
        db.commit()
        assert code(db, nid) == "2"
        db.add(run(nid, run_type="simple_ai"))
        db.flush()
        assert code(db, nid) is None
        db.rollback()
        assert code(db, nid) == "2"
        db.add(run(nid, run_type="simple_ai"))
        db.commit()
        assert code(db, nid) is None
        db.add(run(nid, "6", model_name="rule-gate", status="skipped"))
        db.commit()
        assert code(db, nid) == "6"


def test_bulk_corrections_deletes_and_cross_connection_visibility(tmp_path):
    engine, nid = fixture(tmp_path)
    with Session(engine) as db:
        old = run(nid, "2")
        latest = run(nid, "1")
        db.add_all([old, latest])
        db.commit()
        latest_id = latest.id
    with Session(engine) as db:
        assert current_classification_notice_ids(db) == {"1": frozenset({nid})}
        db.execute(update(AnalysisRun).where(AnalysisRun.id == latest_id).values(
            result_json=json.dumps({"criteria_version": CURRENT_CRITERIA_VERSION,
                                    "classification_code": "5", "service_scope": "non_target"})))
        db.commit()
        assert code(db, nid) == "6"
        db.execute(delete(AnalysisRun).where(AnalysisRun.id == latest_id))
        db.commit()
        assert code(db, nid) == "2"
        db.execute(delete(Notice).where(Notice.id == nid))
        db.commit()
        assert current_classification_notice_ids(db) == {}


def test_criteria_upgrade_rebuilds_once_and_ignores_malformed_json(tmp_path):
    engine, nid = fixture(tmp_path)
    with Session(engine) as db:
        db.add_all([run(nid), run(nid, result_json="not json"), run(nid, result_json=json.dumps({
            "criteria_version": "next-version", "classification_code": "1"}))])
        db.commit()
        assert code(db, nid) == "2"
    with engine.begin() as connection:
        install_projection(connection, "next-version")
    with Session(engine) as db:
        assert code(db, nid) == "1"
    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, sql, p, ctx, many: statements.append(sql))
    with engine.begin() as connection:
        install_projection(connection, "next-version")
    assert not any("DELETE FROM classification_projections" in sql for sql in statements)


def test_dashboard_filter_uses_index_without_history_json(tmp_path):
    engine, nid = fixture(tmp_path)
    with Session(engine) as db:
        db.add(run(nid))
        db.commit()
        query = select(Notice.id).where(projected_classification_condition(db, {"2", "3", "4"}))
        sql = str(query.compile(engine, compile_kwargs={"literal_binds": True}))
        assert db.scalars(query).all() == [nid]
        assert "analysis_runs" not in sql
        plan = db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql).all()
        assert any("ix_classification_code_notice" in str(row) for row in plan)


def test_same_classification_and_failed_runs_do_not_write_projection(tmp_path):
    engine, nid = fixture(tmp_path)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE projection_writes(n INTEGER)")
        conn.exec_driver_sql("CREATE TRIGGER count_projection_writes AFTER UPDATE ON classification_projections "
                             "BEGIN INSERT INTO projection_writes VALUES (1); END")
    with Session(engine) as db:
        db.add(run(nid))
        db.commit()
        db.add_all([run(nid), run(nid, "1", status="failed")])
        db.commit()
        assert db.connection().exec_driver_sql("SELECT COUNT(*) FROM projection_writes").scalar() == 0
        db.add(run(nid, "1"))
        db.commit()
        assert db.connection().exec_driver_sql("SELECT COUNT(*) FROM projection_writes").scalar() == 1
