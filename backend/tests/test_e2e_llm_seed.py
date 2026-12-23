import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.team import Team
from app.seed.e2e_llm import E2E_LLM_PRICES, seed_e2e_llm
from app.team import e2e_reply
from app.team.parking import price
from tests.test_team_messages import setup


@pytest.mark.usefixtures("enable_team_messaging")
@pytest.mark.parametrize("model_name", E2E_LLM_PRICES)
async def test_live_seed_prices_each_listed_model_for_a_team_wakeup(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, tmp_path, model_name: str
):
    monkeypatch.setattr(settings, "e2e_llm_base_url", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(settings, "e2e_llm_api_key", "proxy-token")
    monkeypatch.setattr(settings, "e2e_llm_model", model_name)
    monkeypatch.setattr(e2e_reply, "live_root", lambda: tmp_path)
    root, _child, _peer = await setup(db)
    model = await seed_e2e_llm(db)
    assert model is not None
    run = await db.get_one(ConversationRun, root.fence.run_id)
    (await db.get_one(Agent, run.agent_id)).model_id = model.id
    team = await db.get_one(Team, root.team_id)
    team.budget = cap = settings.team_messaging_budget
    await db.flush()

    quote = await price(db, team, run)

    assert model.max_output_tokens == 8192
    assert cap and 0 < quote.maximum <= cap
