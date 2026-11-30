import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

from dogstack.deployments import Deployment, ResolutionStatus, resolve_deployment


def timestamp(minute: int) -> datetime:
    return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=minute)


class DeploymentResolutionTests(unittest.TestCase):
    def setUp(self):
        self.old_blue = Deployment(
            environment="production",
            service="catalog",
            release_id="initial",
            artifact_id="catalog-v1",
            effective_from=timestamp(0),
            effective_until=timestamp(10),
            snapshot_ref="ci/v1",
            instance_id="blue",
        )
        self.old_green = replace(
            self.old_blue, effective_until=timestamp(20), instance_id="green"
        )
        self.new_blue = replace(
            self.old_blue,
            release_id="rolling-update",
            artifact_id="catalog-v2",
            effective_from=timestamp(10),
            effective_until=timestamp(30),
            snapshot_ref="ci/v2",
        )
        new_green = replace(self.new_blue, effective_from=timestamp(20), instance_id="green")
        rollback_blue = replace(
            self.old_blue,
            release_id="rollback",
            effective_from=timestamp(30),
            effective_until=None,
        )
        rollback_green = replace(rollback_blue, instance_id="green")
        self.history = (
            rollback_blue,
            new_green,
            self.old_green,
            rollback_green,
            self.old_blue,
            self.new_blue,
        )
        self.available_snapshots = {"ci/v1", "ci/v2"}

    def resolve_at(self, minute, **filters):
        return resolve_deployment(
            self.history,
            environment="production",
            service="catalog",
            at=timestamp(minute),
            snapshot_exists=self.available_snapshots.__contains__,
            **filters,
        )

    def test_replays_initial_rollout_and_rollback_intervals(self):
        for minute, release_id, artifact_id in (
            (0, "initial", "catalog-v1"),
            (9, "initial", "catalog-v1"),
            (20, "rolling-update", "catalog-v2"),
            (29, "rolling-update", "catalog-v2"),
            (30, "rollback", "catalog-v1"),
            (40, "rollback", "catalog-v1"),
        ):
            with self.subTest(minute=minute):
                result = self.resolve_at(minute)
                self.assertIs(result.status, ResolutionStatus.RESOLVED)
                self.assertEqual(len(result.candidates), 2)
                for candidate in result.candidates:
                    self.assertEqual(candidate.deployment.release_id, release_id)
                    self.assertEqual(candidate.deployment.artifact_id, artifact_id)
                    self.assertTrue(candidate.snapshot_ready)

    def test_explains_coexisting_versions_and_filters_by_identifiers(self):
        result = self.resolve_at(10)
        self.assertIs(result.status, ResolutionStatus.AMBIGUOUS)
        self.assertIn("multiple artifacts", result.reason)
        self.assertEqual(
            {candidate.deployment for candidate in result.candidates},
            {self.old_green, self.new_blue},
        )

        for filters, expected in (
            ({"instance_id": "blue"}, self.new_blue),
            ({"instance_id": "green"}, self.old_green),
            ({"artifact_id": "catalog-v1"}, self.old_green),
        ):
            with self.subTest(filters=filters):
                selected = self.resolve_at(10, **filters)
                self.assertIs(selected.status, ResolutionStatus.RESOLVED)
                self.assertEqual(
                    [candidate.deployment for candidate in selected.candidates], [expected]
                )

        mismatch = self.resolve_at(10, instance_id="blue", artifact_id="catalog-v1")
        self.assertIs(mismatch.status, ResolutionStatus.NO_DEPLOYMENT)
        self.assertEqual(mismatch.candidates, ())

    def test_keeps_pending_snapshot_as_a_candidate_during_rollout(self):
        self.available_snapshots.remove("ci/v2")
        result = self.resolve_at(10)
        self.assertIs(result.status, ResolutionStatus.AMBIGUOUS)
        readiness = {item.deployment: item.snapshot_ready for item in result.candidates}
        self.assertEqual(readiness, {self.old_green: True, self.new_blue: False})

    def test_scopes_history_by_environment_service_time_and_instance(self):
        unscoped = replace(self.old_blue, instance_id=None)
        deployments = (
            replace(unscoped, environment="staging", effective_until=None),
            replace(unscoped, service="payments", effective_until=None),
            unscoped,
        )
        exists = Mock(return_value=True)
        for minute, instance_id in ((-1, None), (10, None), (5, "blue")):
            with self.subTest(minute=minute, instance_id=instance_id):
                result = resolve_deployment(
                    deployments,
                    environment="production",
                    service="catalog",
                    at=timestamp(minute),
                    instance_id=instance_id,
                    snapshot_exists=exists,
                )
                self.assertIs(result.status, ResolutionStatus.NO_DEPLOYMENT)
                self.assertEqual(result.candidates, ())
        exists.assert_not_called()

        in_scope = resolve_deployment(
            deployments,
            environment="production",
            service="catalog",
            at=timestamp(5),
            snapshot_exists=exists,
        )
        self.assertIs(in_scope.status, ResolutionStatus.RESOLVED)
        self.assertEqual([item.deployment for item in in_scope.candidates], [unscoped])

    def test_pending_artifact_can_be_associated_and_checked_again(self):
        unpaired = replace(self.old_blue, snapshot_ref=None)
        ref = " ci://synthetic/v1?extractor=next#evidence "
        paired = replace(unpaired, snapshot_ref=ref)
        exists = Mock(side_effect=self.available_snapshots.__contains__)
        query = {"environment": "production", "service": "catalog", "at": timestamp(5)}

        pending = resolve_deployment((unpaired,), snapshot_exists=exists, **query)
        self.assertIs(pending.status, ResolutionStatus.PENDING_SNAPSHOT)
        self.assertEqual(pending.candidates[0].deployment, unpaired)
        self.assertFalse(pending.candidates[0].snapshot_ready)
        exists.assert_not_called()

        unchecked = resolve_deployment((paired,), **query)
        self.assertIs(unchecked.status, ResolutionStatus.PENDING_SNAPSHOT)

        unavailable = resolve_deployment((paired,), snapshot_exists=exists, **query)
        self.assertIs(unavailable.status, ResolutionStatus.PENDING_SNAPSHOT)
        self.assertFalse(unavailable.candidates[0].snapshot_ready)

        self.available_snapshots.add(ref)
        ready = resolve_deployment((paired,), snapshot_exists=exists, **query)
        self.assertIs(ready.status, ResolutionStatus.RESOLVED)
        self.assertTrue(ready.candidates[0].snapshot_ready)
        self.assertEqual(ready.candidates[0].deployment.snapshot_ref, ref)
        self.assertEqual(exists.call_args_list, [call(ref), call(ref)])

    def test_checks_shared_reference_once_and_ignores_duplicate_intervals(self):
        exists = Mock(return_value=True)
        result = resolve_deployment(
            (self.old_blue, self.old_green, self.old_blue),
            environment="production",
            service="catalog",
            at=timestamp(5),
            snapshot_exists=exists,
        )
        self.assertIs(result.status, ResolutionStatus.RESOLVED)
        self.assertEqual(
            [item.deployment for item in result.candidates], [self.old_blue, self.old_green]
        )
        exists.assert_called_once_with("ci/v1")

    def test_reports_multiple_snapshot_associations_for_the_same_artifact(self):
        reextracted = replace(self.old_green, snapshot_ref="ci/v1-reextracted")
        result = resolve_deployment(
            (self.old_blue, reextracted),
            environment="production",
            service="catalog",
            at=timestamp(5),
            snapshot_exists=self.available_snapshots.__contains__,
        )
        self.assertIs(result.status, ResolutionStatus.AMBIGUOUS)
        self.assertIn("different snapshot associations", result.reason)
        self.assertEqual(len(result.candidates), 2)

    def test_compares_offset_timestamps_as_instants(self):
        taipei = timezone(timedelta(hours=8))
        cutover = timestamp(10).astimezone(taipei)
        result = resolve_deployment(
            (replace(self.old_blue, effective_until=cutover), self.new_blue),
            environment="production",
            service="catalog",
            at=cutover,
            snapshot_exists=self.available_snapshots.__contains__,
        )
        self.assertIs(result.status, ResolutionStatus.RESOLVED)
        self.assertEqual([item.deployment for item in result.candidates], [self.new_blue])

    def test_rejects_ambiguous_timestamps_and_invalid_interval_bounds(self):
        naive = timestamp(0).replace(tzinfo=None)
        with self.assertRaisesRegex(ValueError, "effective_from must include a time zone"):
            replace(self.old_blue, effective_from=naive)
        with self.assertRaisesRegex(ValueError, "effective_until must include a time zone"):
            replace(self.old_blue, effective_until=naive)
        for minute in (0, -1):
            with self.subTest(minute=minute):
                with self.assertRaisesRegex(
                    ValueError, "effective_until must be after effective_from"
                ):
                    replace(self.old_blue, effective_until=timestamp(minute))
        with self.assertRaisesRegex(ValueError, "at must include a time zone"):
            resolve_deployment(
                self.history, environment="production", service="catalog", at=naive
            )
