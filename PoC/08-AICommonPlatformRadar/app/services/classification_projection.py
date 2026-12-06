"""SQLite transactional classification index, shared by API and batch processes.

Triggers also cover bulk SQL repairs, deletes and in-place result corrections.
Failed/obsolete runs never replace a valid result. A later successful simple
review clears the final classification until a terminal deep review arrives.
"""
from __future__ import annotations

from sqlalchemy import inspect


def install_projection(connection, criteria_version: str | None = None) -> None:
    if connection.dialect.name != "sqlite":
        return
    if not inspect(connection).has_table("classification_projection_state"):
        return
    if criteria_version is None:
        from .analyzer import CURRENT_CRITERIA_VERSION
        criteria_version = CURRENT_CRITERIA_VERSION
    version = "projection-v1:" + criteria_version
    existing = connection.exec_driver_sql(
        "SELECT criteria_version FROM classification_projection_state WHERE id=1"
    ).scalar()
    if existing == version:
        return

    # SQL literals are escaped; this is application policy, never user input.
    criteria = "'" + criteria_version.replace("'", "''") + "'"

    def eligible(alias: str) -> str:
        return f"""({alias}.run_type='simple_ai' AND {alias}.status='success') OR (
            {alias}.run_type='deep_ai' AND
            ({alias}.status='success' OR ({alias}.status='skipped' AND {alias}.model_name='rule-gate'))
            AND json_extract(CASE WHEN json_valid({alias}.result_json)
                THEN {alias}.result_json ELSE '{{}}' END, '$.criteria_version')={criteria})"""

    def code_for(notice_id: str) -> str:
        return f"""(SELECT CASE WHEN r.run_type='simple_ai' THEN NULL
            WHEN json_extract(r.result_json, '$.service_scope')='non_target' THEN '6'
            ELSE NULLIF(CAST(json_extract(r.result_json, '$.classification_code') AS TEXT), '') END
            FROM analysis_runs r WHERE r.notice_id={notice_id} AND ({eligible('r')})
            ORDER BY r.id DESC LIMIT 1)"""

    def refresh(notice_id: str) -> str:
        return f"""INSERT INTO classification_projections(notice_id, classification_code)
            SELECT n.id, {code_for('n.id')} FROM notices n WHERE n.id={notice_id}
            ON CONFLICT(notice_id) DO UPDATE SET classification_code=excluded.classification_code
            WHERE classification_projections.classification_code IS NOT excluded.classification_code;"""

    for name in ("analysis_insert", "analysis_update", "analysis_delete", "notice_delete"):
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS cp_{name}")
    connection.exec_driver_sql(f"""CREATE TRIGGER cp_analysis_insert AFTER INSERT ON analysis_runs
        WHEN {eligible('NEW')} BEGIN {refresh('NEW.notice_id')} END""")
    connection.exec_driver_sql(f"""CREATE TRIGGER cp_analysis_update
        AFTER UPDATE OF notice_id, id, run_type, status, model_name, result_json ON analysis_runs
        WHEN ({eligible('OLD')}) OR ({eligible('NEW')})
        BEGIN {refresh('OLD.notice_id')} {refresh('NEW.notice_id')} END""")
    connection.exec_driver_sql(f"""CREATE TRIGGER cp_analysis_delete AFTER DELETE ON analysis_runs
        WHEN {eligible('OLD')} BEGIN {refresh('OLD.notice_id')} END""")
    connection.exec_driver_sql("""CREATE TRIGGER cp_notice_delete AFTER DELETE ON notices
        BEGIN DELETE FROM classification_projections WHERE notice_id=OLD.id; END""")

    # One-time/versioned backfill: no analysis history replay on HTTP requests.
    connection.exec_driver_sql("DELETE FROM classification_projections")
    connection.exec_driver_sql(f"""INSERT INTO classification_projections(notice_id, classification_code)
        SELECT n.id, {code_for('n.id')} FROM notices n""")
    connection.exec_driver_sql("""INSERT INTO classification_projection_state(id, criteria_version)
        VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET criteria_version=excluded.criteria_version""", (version,))
