from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.services.insight_projections import InsightProjections, month_range


def test_month_range_and_public_calendar_versions():
    key = month_range(date(2026, 12, 31))
    assert key == (date(2026, 11, 29), date(2027, 1, 2))
    assert month_range(date(2026, 2, 1)) == (date(2026, 2, 1), date(2026, 2, 28))
    c = MagicMock()
    c.execute.return_value.fetchone.side_effect = [(1,), (1,), (2,)]
    view = InsightProjections()
    with patch("app.services.insight_projections.ScheduleRepository") as repo:
        fetch = repo.return_value.list_schedule_range
        fetch.side_effect = [[{"id": 1}], [{"id": 2}], [{"id": 3}]]
        view.calendar(c, *key, warm=True)[0]["id"] = 9
        assert view.calendar(c, *key) == [{"id": 1}]
        assert view.calendar(c, *key) == [{"id": 2}]
        assert view.calendar(c, key[0], key[0]) == [{"id": 3}]
        assert fetch.call_count == 3


def test_cross_changes_with_either_input_and_isolates_committee():
    source = b'{"items":[]}'
    issues = {"items": [{"latest_legislative_meeting": {"committee_name": "A"}}]}
    view = InsightProjections()
    with patch("app.services.insight_projections.build_specific_cross_institution_flow",
               side_effect=lambda rows, data: {"count": len(data["items"])}) as build:
        assert view.cross(source, issues) == view.cross(source, issues)
        assert view.cross(source, issues, "B") == {"count": 0}
        assert view.cross(source, issues) == {"count": 1}
        assert build.call_count == 2
        view.cross(source + b" ", issues)
        view.cross(source + b" ", issues.copy())
        assert build.call_count == 4


def test_credit_comparison_and_deployment_allowlists():
    root = Path(__file__).resolve().parents[2] / "scripts"
    spec = spec_from_file_location("credits", root / "check_credit_env.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    active = ["OPENAI_CREDIT_MONTH_START_RENEWAL=true", "OPENAI_CREDIT_MONTHLY_BUDGET_USD=100"]
    expected = module.normalize(["OPENAI_CREDIT_MONTH_START_RENEWAL='true'",
                                 'OPENAI_CREDIT_MONTHLY_BUDGET_USD="100"'])
    assert module.changes(expected, active) == []
    assert module.changes(expected[1:], active) == ["OPENAI_CREDIT_MONTH_START_RENEWAL"]
    for name in ("deploy_api.sh", "deploy_secure_workers.sh"):
        script = (root / name).read_text()
        assert script.index("check_credit_env.py") < script.index("docker stop")
        assert all(k in script for k in module.CREDIT_KEYS)
