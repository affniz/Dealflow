"""Approving a proposal twice at the same moment applies it once.

This needs two real database sessions in two threads, so unlike the other tests it commits its
own rows (and deletes them afterwards) instead of running in a rolled-back transaction.
"""

import threading
import time
import uuid
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine
from sqlmodel import Session, col, delete, select

from app.agent import proposals
from app.agent.tools import ToolContext, ToolError, UpdateDeal, propose_update_deal
from app.models import (
    Activity,
    AgentProposal,
    Deal,
    DealEvent,
    Pipeline,
    ProposalStatus,
    Role,
    Stage,
    User,
)
from tests.conftest import API


@pytest.fixture
def committed_proposal(engine: Engine):  # noqa: ANN201
    tag = uuid.uuid4().hex[:8]
    with Session(engine) as s:
        user = User(email=f"race-{tag}@example.com", role=Role.agent, hashed_password="x")
        pipeline = Pipeline(name=f"Race {tag}")
        s.add_all([user, pipeline])
        s.flush()
        stage = Stage(name="Lead", pipeline_id=pipeline.id)  # type: ignore[arg-type]
        s.add(stage)
        s.flush()
        deal = Deal(title="Race", stage_id=stage.id, pipeline_id=pipeline.id, owner_id=user.id)  # type: ignore[arg-type]
        s.add(deal)
        s.flush()
        proposal = AgentProposal(
            source="copilot",
            user_id=user.id,  # type: ignore[arg-type]
            deal_id=deal.id,
            action="log_activity",
            params={
                "type": "note",
                "subject": "Called them",
                "body": None,
                "due_at": None,
                "done": True,
                "deal_id": deal.id,
                "contact_id": None,
                "company_id": None,
            },
            summary="Log a note",
        )
        s.add(proposal)
        s.commit()
        ids = {"user": user.id, "pipeline": pipeline.id, "deal": deal.id, "proposal": proposal.id}
    yield ids
    with Session(engine) as s:
        s.exec(delete(Activity).where(col(Activity.owner_id) == ids["user"]))
        s.exec(delete(AgentProposal).where(col(AgentProposal.id) == ids["proposal"]))
        s.exec(delete(DealEvent).where(col(DealEvent.deal_id) == ids["deal"]))
        s.exec(delete(Deal).where(col(Deal.id) == ids["deal"]))
        s.exec(delete(Stage).where(col(Stage.pipeline_id) == ids["pipeline"]))
        s.exec(delete(Pipeline).where(col(Pipeline.id) == ids["pipeline"]))
        s.exec(delete(User).where(col(User.id) == ids["user"]))
        s.commit()


def test_two_simultaneous_approvals_apply_the_change_once(engine, committed_proposal, monkeypatch):
    ids = committed_proposal
    applying = threading.Event()
    real_apply = proposals._apply

    def slow_apply(session, p, user):  # noqa: ANN001, ANN202
        # the first approval is mid-change when the second one arrives
        applying.set()
        time.sleep(0.5)
        real_apply(session, p, user)

    monkeypatch.setattr(proposals, "_apply", slow_apply)
    outcomes: list[object] = []

    def approve() -> None:
        with Session(engine) as s:
            user = s.get(User, ids["user"])
            try:
                outcomes.append(proposals.decide(s, user, ids["proposal"], approve=True).status)  # type: ignore[arg-type]
            except HTTPException as exc:
                outcomes.append(exc.status_code)

    first = threading.Thread(target=approve)
    first.start()
    assert applying.wait(5)
    second = threading.Thread(target=approve)
    second.start()
    first.join(10)
    second.join(10)

    assert sorted(map(str, outcomes)) == ["409", ProposalStatus.approved.value]
    with Session(engine) as s:
        notes = s.exec(select(Activity).where(Activity.owner_id == ids["user"])).all()
        assert len(notes) == 1


@pytest.fixture
def deal_and_user(client, login, session, stages):  # noqa: ANN001, ANN201
    h = login(Role.agent, "values@example.com")
    r = client.post(f"{API}/deals", headers=h, json={"title": "Big one", "stage_id": stages[0]})
    user = session.exec(select(User).where(User.email == "values@example.com")).one()
    return h, r.json()["id"], user


@pytest.mark.parametrize("value", ["1000000000000", "99999999999999999", "NaN", "Infinity", "-1"])
def test_a_value_a_deal_cant_have_isnt_proposed(session, deal_and_user, value):  # noqa: ANN001
    _, deal_id, user = deal_and_user
    ctx = ToolContext(session=session, user=user, source="copilot")
    inp = UpdateDeal(
        deal_id=deal_id, title=None, value=value, expected_close_date=None, reason="They asked"
    )
    with pytest.raises(ToolError, match="value"):
        propose_update_deal(ctx, inp)


def test_approving_applies_the_largest_value_and_date(client, session, deal_and_user):  # noqa: ANN001
    h, deal_id, user = deal_and_user
    ctx = ToolContext(session=session, user=user, source="copilot")
    inp = UpdateDeal(
        deal_id=deal_id,
        title=None,
        value="999999999999.99",
        expected_close_date=date(2027, 1, 15),
        reason="They asked",
    )
    made = propose_update_deal(ctx, inp)
    r = client.post(f"{API}/proposals/{made['proposal_id']}/approve", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    deal = client.get(f"{API}/deals/{deal_id}", headers=h).json()
    assert (deal["value"], deal["expected_close_date"]) == ("999999999999.99", "2027-01-15")


def test_approving_an_impossible_value_marks_it_failed(client, session, deal_and_user):  # noqa: ANN001
    """One proposed before the limit was checked: say why, rather than crash."""
    h, deal_id, user = deal_and_user
    p = AgentProposal(
        source="copilot",
        user_id=user.id,
        deal_id=deal_id,
        action="update_deal",
        params={"value": "99999999999999999.00"},
        summary="Change the value",
    )
    session.add(p)
    session.commit()
    r = client.post(f"{API}/proposals/{p.id}/approve", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "failed" and "value" in r.json()["error"]
