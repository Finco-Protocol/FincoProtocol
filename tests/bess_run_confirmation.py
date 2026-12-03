"""FINCO53C test helper: the Storage Run cost/tax confirmation gate (closed-release candidate).

A Storage Run is refused (typed, nothing written) until the user confirms the exact effective hard CAPEX, fixed OPEX and CIT
inputs. The helper performs that confirmation the way a user does: it reads the digest from the typed refusal, saves
``project_setup.bess.run_confirmation`` through the canonical typed field service (CAS pinned), then Runs again. It never
bypasses the gate: a refusal is required whenever no valid confirmation is saved, and a Run after confirmation must commit.
"""
import json
import re

FIELD = "project_setup.bess.run_confirmation"
_DIGEST = re.compile(r"digest=([0-9a-f]{64})")


def refusal_digest(text: str) -> str | None:
    if "BESS_RUN_CONFIRMATION_" not in text:
        return None
    match = _DIGEST.search(text)
    assert match, text[:1500]
    return match.group(1)


def save_confirmation(env, project_code: str, digest: str, user: str = "decision-user", raw: str | None = None):
    """Save the confirmation for the ACTIVE scope (base case or active scenario) through the canonical typed field service."""
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.scenarios_repository import get_scenario
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook import bess_config
    from app.workbook.registry import WORKBOOK
    from app.workbook.update_service import WorkbookUpdateService
    from tests.test_model_financing_f2 import _workbook_tokens
    record = get_project_by_code(user, project_code)
    ws = get_workspace_state(user, record.project_id)
    active = ws.active_scenario_id or None
    rec = get_scenario(active, user) if active else None
    scope = bess_config.confirmation_scope(active, rec is None or rec.is_base_case)
    if raw is None:
        try:
            scopes = bess_config.confirmation_map((ws.draft_snapshot or {}).get(bess_config.RUN_CONFIRMATION_KEY))
        except ValueError:
            scopes = {}
        scopes[scope] = digest
        raw = json.dumps({"version": 2, "scopes": scopes})
    tokens = _workbook_tokens(env, project_code)
    return WorkbookUpdateService.apply_draft_update(
        ws=ws, field_id=FIELD, raw_value=raw,
        content_hash=tokens["content_hash"], workbook_version=WORKBOOK.version, project_record=record)


def post_storage_run(env, project_code: str, user: str = "decision-user"):
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens
    return post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                           data=dict(project=project_code, **_workbook_tokens(env, project_code)))


def run_confirmed(env, project_code: str, user: str = "decision-user", post=None):
    """Run; on the typed confirmation refusal, confirm the values the refusal names and Run again. Returns the final response."""
    post = post or (lambda: post_storage_run(env, project_code, user))
    response = post()
    digest = refusal_digest(response.text)
    if digest is None:
        return response
    save_confirmation(env, project_code, digest, user)
    response = post()
    assert refusal_digest(response.text) is None, response.text[:1500]
    return response


def run_storage(env, record, user: str = "decision-user"):
    """``tests.test_model_financing_f2.run`` for Storage: the same commit assertions, after the explicit confirmation step."""
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    response = run_confirmed(env, record.project_code, user)
    assert response.status_code == 200
    ws = get_workspace_state(user, record.project_id)
    assert ws.last_runtime_summary, response.text[:1500]
    assert not ws.dirty
    return ws, WorkbookService.get_runtime_result(ws)
