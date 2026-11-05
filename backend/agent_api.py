from fastapi import APIRouter

from .agents.workflow import RepositoryWorkflow
from .agents.planning_agent import PlanningAgent
from .agents.planning_schema import PlanningDecision
from .models import RoutedAgentAnswer, AgentQuestionRequest
from .repository_urls import parse_public_github_repository_url

agent_router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


@agent_router.post("/plan", response_model=PlanningDecision)
async def plan_repository_question(request: AgentQuestionRequest) -> PlanningDecision:
    """Inspect a validated plan without invoking any repository tools or specialists."""
    parse_public_github_repository_url(request.repository_url)
    return await PlanningAgent().plan(request.question)


@agent_router.post("/ask", response_model=RoutedAgentAnswer)
async def ask_repository_agent(request: AgentQuestionRequest) -> RoutedAgentAnswer:
    repository = parse_public_github_repository_url(request.repository_url)
    return await RepositoryWorkflow(repository).answer(request.question)
