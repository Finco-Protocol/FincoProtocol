"""FINCO53N - a Storage project created from a pre-provenance (legacy) protected reference must be readable.

Production databases hold the factory references written before the FIN-VAL rate-unit contract: the Senior rate is the
legacy ratio string (e.g. "0.055") with no ``_finval_interest_rate_unit``.  Solar/Wind/DC/EV creation proves that exact
immutable factory ratio and stamps ``human_percent_v1``; the dedicated Storage creator copied the reference unchanged, so
every new Storage working copy opened as WORKING_COPY_RECOVERY_REQUIRED (INTEREST_RATE_UNIT_UNVERIFIED).  Fresh test
databases seed stamped references, which is why the defect only showed on the live database.
"""
import json

import pytest

from tests.test_finco53_bess_creator_lifecycle import BASE, USER, released  # noqa: F401  (fixtures)
from tests.test_model_decision_workspace_v2 import env  # noqa: F401

REQ = {"name": "Legacy reference battery", "technology": "storage", "country": "XC", "capacity_mw": 5.0,
       "acknowledge_preview": True}


def _reference():
    from app.services.reference_seed_service import ensure_reference_models
    from app.persistence.projects_repository import get_reference_by_template_source
    ensure_reference_models()
    return get_reference_by_template_source("generic_storage_reference")


def _legacy_reference(ratio):
    """Rewrite the protected Storage reference exactly as the pre-provenance producer stored it (raw SQL: the repository
    refuses writes to protected rows, which is the point)."""
    from app.input_adapter import RATE_UNIT_KEY
    from app.persistence.db import get_cursor
    ref = _reference()
    with get_cursor() as cur:
        row = cur.execute("SELECT baseline_snapshot_json FROM projects WHERE project_id=?", (ref.project_id,)).fetchone()
        base = json.loads(row[0])
        base["interest_rate_pct"] = ratio
        base.pop(RATE_UNIT_KEY, None)
        base.pop("_finval_interest_rate_origin", None)
        cur.execute("UPDATE projects SET baseline_snapshot_json=? WHERE project_id=?", (json.dumps(base), ref.project_id))
        for col in ("draft_snapshot_json", "saved_snapshot_json"):
            snap = json.loads(cur.execute(f"SELECT {col} FROM workspace_states WHERE project_id=?",
                                          (ref.project_id,)).fetchone()[0])
            snap["interest_rate_pct"] = ratio
            snap.pop(RATE_UNIT_KEY, None)
            snap.pop("_finval_interest_rate_origin", None)
            cur.execute(f"UPDATE workspace_states SET {col}=? WHERE project_id=?", (json.dumps(snap), ref.project_id))
    return ref


def _reference_bytes(ref):
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        return (cur.execute("SELECT baseline_snapshot_json, updated_at FROM projects WHERE project_id=?",
                            (ref.project_id,)).fetchone(),
                cur.execute("SELECT draft_snapshot_json, saved_snapshot_json FROM workspace_states WHERE project_id=?",
                            (ref.project_id,)).fetchone())


def _create(env):
    options = env.client.get(f"{BASE}/options").json()
    return env.client.post(f"{BASE}/create",
                           json={**REQ, "request_id": options["request_id"], "csrf_token": options["csrf_token"]})


def _codes():
    from app.persistence.projects_repository import list_project_records
    return {r.project_code for r in list_project_records(user_id=USER, include_archived=True)}


def test_storage_created_from_the_legacy_factory_reference_is_stamped_and_readable(released):
    from app.input_adapter import RATE_UNIT, RATE_UNIT_KEY
    from app.persistence.projects_repository import _compute_baseline_snapshot, get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    seed = _compute_baseline_snapshot("Storage", "generic_storage_reference")["interest_rate_pct"]
    ref = _legacy_reference(str(float(seed) / 100.0))          # the exact production shape: "0.055", no unit
    before = _reference_bytes(ref)
    response = _create(released)
    assert response.status_code == 200, response.text
    code = response.json()["project"]["code"]
    record = get_project_by_code(USER, code)
    ws = get_workspace_state(USER, record.project_id)
    for snap in (record.baseline_snapshot, ws.draft_snapshot, ws.saved_snapshot):
        assert snap[RATE_UNIT_KEY] == RATE_UNIT
        assert snap["interest_rate_pct"] == seed                 # the trusted seed (human percent), never the ratio
        assert snap["_finval_interest_rate_origin"]["source_contract"] == "canonical_factory_reference_ratio_v0"
        assert snap["_finval_interest_rate_origin"]["template_source"] == "generic_storage_reference"
    inputs = released.client.get("/v2/model-react/inputs", params={"project": code})
    assert inputs.status_code == 200, inputs.text[:400]
    assert inputs.json().get("code") != "WORKING_COPY_RECOVERY_REQUIRED"
    assert _reference_bytes(ref) == before                       # the protected reference is not migrated or touched


def test_storage_from_a_stamped_reference_keeps_its_explicit_unit(released):
    from app.input_adapter import RATE_UNIT, RATE_UNIT_KEY
    from app.persistence.projects_repository import get_project_by_code
    response = _create(released)
    assert response.status_code == 200, response.text
    snap = get_project_by_code(USER, response.json()["project"]["code"]).baseline_snapshot
    assert snap[RATE_UNIT_KEY] == RATE_UNIT
    assert snap["_finval_interest_rate_origin"]["source_contract"] == RATE_UNIT


@pytest.mark.parametrize("ratio", ["0.06", "5.5", "0.0550001"])
def test_unproven_legacy_storage_rate_is_refused_without_creating_anything(released, ratio):
    ref = _legacy_reference(ratio)
    before, codes = _reference_bytes(ref), _codes()
    response = _create(released)
    assert response.status_code == 400, response.text[:400]
    body = response.json()
    assert body["code"] == "CREATE_REFUSED"
    assert "RATE_UNIT_PROVENANCE_AMBIGUOUS" in json.dumps(body)
    assert _codes() == codes                                     # no working copy, no partial row
    assert _reference_bytes(ref) == before


# ---------------------------------------------------------------- one lineage, two stored encodings (ProjectInputSet.to_snapshot)

ORIGIN = "_finval_interest_rate_origin"


def test_discard_after_a_storage_save_restores_the_saved_copy(released, monkeypatch):
    """The Storage save writes the draft through ``ProjectInputSet.to_snapshot`` (lineage JSON-encoded) while the saved
    snapshot holds the dict: discarding the draft is the SAME lineage, not a replacement (was HTTP 500)."""
    from app.persistence.workspace_repository import get_workspace_state
    from tests.test_fable_pr1_legacy_csrf import _issue
    from tests.test_finco53g_bess_activation import _legacy_client, _project
    record = _project(released, name="Discard battery")
    before = get_workspace_state(USER, record.project_id)
    assert isinstance(before.draft_snapshot[ORIGIN], str) and isinstance(before.saved_snapshot[ORIGIN], dict)
    assert before.draft_snapshot != before.saved_snapshot
    client, _ = _legacy_client(monkeypatch)
    response = client.post("/scenarios/state/discard", data={
        "active_project": record.project_code,
        "csrf_token": _issue(client, record.project_code, "workspace-draft-discard-v1")})
    assert response.status_code == 200, response.text[:300]
    after = get_workspace_state(USER, record.project_id)
    assert after.saved_snapshot == before.saved_snapshot
    assert after.draft_snapshot[ORIGIN] == before.draft_snapshot[ORIGIN]        # the stored record is never rewritten
    assert json.loads(after.draft_snapshot[ORIGIN]) == after.saved_snapshot[ORIGIN]
    assert {**after.draft_snapshot, ORIGIN: None} == {**after.saved_snapshot, ORIGIN: None}


@pytest.mark.parametrize("stored_encoded", [False, True])
@pytest.mark.parametrize("sent_encoded", [False, True])
def test_the_same_lineage_is_kept_and_a_different_one_is_refused_in_either_encoding(stored_encoded, sent_encoded):
    from app.input_adapter import RATE_UNIT, RATE_UNIT_KEY, RateUnitProvenanceError, preserve_rate_provenance
    from app.workbook.input_set import ProjectInputSet
    lineage = {"version": 1, "source_contract": "canonical_factory_reference_ratio_v0", "source_project_id": "ref",
               "template_source": "generic_storage_reference"}

    def snap(origin, encoded):
        value = {"interest_rate_pct": "5.5", RATE_UNIT_KEY: RATE_UNIT, ORIGIN: origin}
        return ProjectInputSet.from_snapshot(value).to_snapshot() if encoded else value

    stored = snap(lineage, stored_encoded)
    kept = preserve_rate_provenance(stored, snap(lineage, sent_encoded))
    assert kept[ORIGIN] == stored[ORIGIN] and kept[RATE_UNIT_KEY] == RATE_UNIT      # stored form kept as it stands
    # The encoding never reaches the content hash.
    assert (ProjectInputSet.from_snapshot(kept).content_hash == ProjectInputSet.from_snapshot(stored).content_hash)
    assert preserve_rate_provenance(stored, {"interest_rate_pct": "5.5"})[ORIGIN] == stored[ORIGIN]  # absent: re-applied
    for forged in ({**lineage, "source_project_id": "other"}, {**lineage, "extra": 1}, {}):
        with pytest.raises(RateUnitProvenanceError):
            preserve_rate_provenance(stored, snap(forged, sent_encoded))
    for malformed in ("", "not json", "[]", "null"):
        with pytest.raises(RateUnitProvenanceError):
            preserve_rate_provenance(stored, {**stored, ORIGIN: malformed})
