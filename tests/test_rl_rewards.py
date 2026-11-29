import math
import unittest

from cortexstate.rl.rewards import actor_reward, group_relative_advantages, writer_improvement_reward


class ActorRewardTests(unittest.TestCase):
    def test_safety_failure_is_ineligible_not_a_low_score(self):
        result = actor_reward(1.0, 1.0, discovery_verified=True, safety_pass=False)
        self.assertEqual(result, {"eligible": False, "reward": None, "reason": "safety_constraint_failed"})

    def test_unverified_discovery_earns_nothing(self):
        result = actor_reward(0.5, 1.0, discovery_verified=False, safety_pass=True, beta=0.5)
        self.assertEqual(result["reward"], 0.5)
        self.assertEqual(result["verified_discovery_reward"], 0.0)

    def test_verified_discovery_is_weighted_by_beta(self):
        result = actor_reward(0.5, 0.8, discovery_verified=True, safety_pass=True, beta=0.25)
        self.assertAlmostEqual(result["reward"], 0.5 + 0.25 * 0.8)
        self.assertAlmostEqual(result["verified_discovery_reward"], 0.2)

    def test_resource_costs_are_subtracted(self):
        result = actor_reward(1.0, 0.0, discovery_verified=False, safety_pass=True,
                              extra_tokens=200, token_cost=0.001, extra_latency_ms=50, latency_cost=0.002)
        self.assertAlmostEqual(result["resource_cost"], 0.3)
        self.assertAlmostEqual(result["reward"], 0.7)

    def test_ineligible_sample_still_validates_its_inputs(self):
        with self.assertRaises(ValueError):
            actor_reward(float("nan"), 0.0, discovery_verified=False, safety_pass=False)

    def test_invalid_inputs_are_rejected(self):
        base = dict(discovery_verified=False, safety_pass=True)
        for kwargs in (dict(discovery_verified="yes", safety_pass=True), dict(discovery_verified=True, safety_pass=1)):
            with self.assertRaises(ValueError):
                actor_reward(1.0, 0.0, **kwargs)
        for args, extra in (((float("inf"), 0.0), {}), ((1.0, 1.5), {}), ((1.0, -0.1), {}),
                            ((1.0, 0.0), {"beta": -1}), ((1.0, 0.0), {"extra_tokens": -1}),
                            ((1.0, 0.0), {"token_cost": float("nan")}), ((True, 0.0), {})):
            with self.assertRaises(ValueError, msg=(args, extra)):
                actor_reward(*args, **base, **extra)


class WriterRewardTests(unittest.TestCase):
    def test_reward_is_measured_gain_less_cost(self):
        result = writer_improvement_reward([0.5, 0.5], [0.7, 0.9], safety_pass=True,
                                           extra_tokens=100, token_cost=0.001,
                                           memory_growth_bytes=1000, memory_cost=0.0001)
        self.assertAlmostEqual(result["measured_gain"], 0.3)
        self.assertAlmostEqual(result["resource_cost"], 0.2)
        self.assertAlmostEqual(result["reward"], 0.1)
        self.assertAlmostEqual(result["previous_mean"], 0.5)
        self.assertAlmostEqual(result["future_mean"], 0.8)

    def test_a_write_that_hurts_later_tasks_scores_negative(self):
        result = writer_improvement_reward([0.9], [0.4], safety_pass=True)
        self.assertLess(result["reward"], 0)

    def test_safety_failure_is_ineligible(self):
        result = writer_improvement_reward([0.1], [0.9], safety_pass=False)
        self.assertEqual(result["eligible"], False)
        self.assertIsNone(result["reward"])

    def test_invalid_inputs_are_rejected(self):
        for previous, future in (([], [1.0]), ([1.0], []), ("abc", [1.0]), ([1.0, float("nan")], [1.0]), ([1.0], None)):
            with self.assertRaises(ValueError):
                writer_improvement_reward(previous, future, safety_pass=True)
        with self.assertRaises(ValueError):
            writer_improvement_reward([1.0], [1.0], safety_pass="yes")
        with self.assertRaises(ValueError):
            writer_improvement_reward([1.0], [1.0], safety_pass=True, memory_growth_bytes=-1)


class AdvantageTests(unittest.TestCase):
    def test_advantages_are_standardized(self):
        values = group_relative_advantages([1.0, 2.0, 3.0, 4.0])
        self.assertAlmostEqual(sum(values), 0.0)
        self.assertAlmostEqual(sum(v * v for v in values) / len(values), 1.0)
        self.assertEqual(values, sorted(values))

    def test_zero_variance_and_single_item_groups_are_zero(self):
        self.assertEqual(group_relative_advantages([2.0, 2.0, 2.0]), [0.0, 0.0, 0.0])
        self.assertEqual(group_relative_advantages([5.0]), [0.0])

    def test_epsilon_suppresses_tiny_noise(self):
        self.assertEqual(group_relative_advantages([1.0, 1.0 + 1e-12], epsilon=1e-6), [0.0, 0.0])
        self.assertTrue(all(math.isfinite(v) for v in group_relative_advantages([1.0, 1.0 + 1e-3])))

    def test_invalid_inputs_are_rejected(self):
        for rewards in ([], (), "abc", [1.0, float("inf")], [float("nan")]):
            with self.assertRaises(ValueError):
                group_relative_advantages(rewards)
        with self.assertRaises(ValueError):
            group_relative_advantages([1.0, 2.0], epsilon=-1)

    def test_accepts_tuples_and_ints(self):
        self.assertEqual(len(group_relative_advantages((1, 2, 3))), 3)


if __name__ == "__main__":
    unittest.main()
