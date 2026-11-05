import unittest

from backend.agents.planning_schema import PlanningDecision
from evals.planning import CASES, score


def task(identifier, agent, dependencies=()):
    return dict(id=identifier, agent=agent, objective="Investigate", reasoning_tier="medium",
                depends_on=list(dependencies))


class PlanningEvaluationTests(unittest.TestCase):
    def test_parallel_scoring_ignores_ids_and_order_but_rejects_serialization(self):
        tasks = [task("t4", "repository_analyst"), task("t2", "code_changes_analyst")]
        value = dict(outcome="plan", tasks=tasks, message=None)
        self.assertTrue(all(score(CASES[1], PlanningDecision.model_validate(value)).values()))
        tasks[1]["depends_on"] = ["t4"]
        self.assertFalse(score(CASES[1], PlanningDecision.model_validate(value))["dependencies"])

    def test_join_requires_both_roots_and_correct_specialist(self):
        tasks = [task("t4", "repository_analyst"), task("t2", "code_changes_analyst"),
                 task("t5", "code_changes_analyst", ["t4", "t2"])]
        value = dict(outcome="plan", tasks=tasks, message=None)
        self.assertTrue(all(score(CASES[2], PlanningDecision.model_validate(value)).values()))
        tasks[2]["depends_on"] = ["t4"]
        self.assertFalse(score(CASES[2], PlanningDecision.model_validate(value))["dependencies"])

    def test_clarification_does_not_pass_as_a_multiagent_plan(self):
        decision = PlanningDecision(outcome="clarify", tasks=[], message="Which objective?")
        self.assertFalse(all(score(CASES[1], decision).values()))

    def test_dataset_has_unique_ids(self):
        self.assertEqual(len(CASES), len({case["id"] for case in CASES}))
