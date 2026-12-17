from __future__ import annotations

import importlib.util
import hashlib
import json
import pathlib
import re
import tempfile
import unittest
import urllib.parse
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "deploy-worker.yml"
OBSERVATION_WORKFLOW = ROOT / ".github" / "workflows" / "settle-observations.yml"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
HISTORICAL_REPLAY_WORKFLOW = ROOT / ".github" / "workflows" / "historical-replay.yml"
VERIFY_SCRIPT = ROOT / "scripts" / "verify_deployment.py"
WRANGLER = ROOT / "wrangler.jsonc"
README = ROOT / "README.md"
PINNED_ACTIONS = {
    "checkout": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "setup-python": "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97",
    "setup-node": "actions/setup-node@820762786026740c76f36085b0efc47a31fe5020",
    "cache-restore": "actions/cache/restore@55cc8345863c7cc4c66a329aec7e433d2d1c52a9",
    "cache-save": "actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9",
    "upload-artifact": "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
    "download-artifact": "actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c",
}


def load_verify_module():
    spec = importlib.util.spec_from_file_location("verify_deployment_under_test", VERIFY_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load verify_deployment.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def realtime_fixture(*, price: float = 10.0, volume_unit: str = "share") -> dict:
    return {
        "price": price,
        "change_pct": 1.0,
        "previous_close": round(price / 1.01, 4),
        "volume": 1000,
        "volume_unit": volume_unit,
        "session": "closed",
        "source": "fixture scheduled quote",
        "source_as_of": "2026-08-21T15:06:00+08:00",
        "fetched_at": "2026-08-21T15:07:01+08:00",
    }


def snapshot_fixture(*, generated_at: str = "2026-08-21T15:07:00+08:00") -> dict:
    return {
        "generated_at": generated_at,
        "snapshot_key": "2026-08-22_2026-08-21_150700.json",
        "model_version": "model-2026-08-22",
        "schema_version": "selector-snapshot-v2",
        "selector_mode": "legacy_active_v2_dual_low_shadow",
        "target_date": "2026-08-22",
        "signal_date": "2026-08-21",
        "forecast_end_date": "2026-09-04",
        "global_decision": {
            "contract_version": "global-10d-v1",
            "decision_scope": "global_10d",
            "action_basis": "strict_cross_market_gate_v1",
            "action": "NO_VALID_PICK",
        },
        "markets": {
            "a_share": {
                "decision": {
                    "blocked_candidate": {
                        "code": "603757",
                        "realtime": realtime_fixture(volume_unit="lot"),
                    }
                }
            },
            "hk": {
                "decision": {
                    "primary": {"code": "0941.HK", "realtime": realtime_fixture()}
                }
            },
            "us": {
                "decision": {
                    "primary": {"code": "NTNX", "realtime": realtime_fixture()}
                }
            },
        },
    }


def source_snapshot_fixture(payload: dict) -> tuple[str, int]:
    content = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(content).hexdigest(), len(content)


def live_payload_fixture(local: dict, market: str, code: str, quote: dict) -> dict:
    source_sha256, source_byte_size = source_snapshot_fixture(local)
    return {
        "contract_version": "live-quote-v1",
        "source_index_contract_version": "worker-live-index-v1",
        "source_snapshot_sha256": source_sha256,
        "source_snapshot_byte_size": source_byte_size,
        "ok": True,
        "data_mode": "SCHEDULED_SNAPSHOT",
        "quote_mode": "SCHEDULED_SNAPSHOT",
        "market": market,
        "code": code,
        "price": quote["price"],
        "provider": "github_actions_snapshot",
        "provider_class": "SCHEDULED_SNAPSHOT",
        "source": quote.get("source") or "fixture scheduled quote",
        "source_as_of": quote["source_as_of"],
        "fetched_at": quote["fetched_at"],
        "volume_unit": quote["volume_unit"],
        "session": quote.get("session") or "closed",
        "session_label": "fixture",
        "price_kind": "last_close",
        "quote_status": "LAST_CLOSE",
        "freshness": "last_close",
        "is_realtime": False,
        "is_stale": False,
        "realtime_guaranteed": False,
        "snapshot_as_of": local["generated_at"],
        "snapshot_key": local["snapshot_key"],
        "rate_limit_status": "enforced",
        "cache_ttl_seconds": 10,
        "kline": [],
    }


def observation_performance_fixture(**overrides) -> dict:
    payload = {
        "schema_version": "model-observation-performance-v1",
        "track": "MODEL_OBSERVATION",
        "status": "NO_SAMPLE",
        "cohort_count": 0,
        "prediction_count": 0,
        "pending_maturity_count": 0,
        "pending_data_count": 0,
        "settled_count": 0,
        "untracked_count": 0,
        "invalid_cohort_count": 0,
        "invalid_batch_count": 0,
        "invalid_outcome_count": 0,
        "included_in_shadow_research": False,
        "included_in_executable_performance": False,
        "authorizes_production": False,
        "authorization_status": "DIAGNOSTIC_ONLY_MANUAL_REVIEW_REQUIRED",
    }
    payload.update(overrides)
    return payload


def scheduler_gate_fixture(local: dict, status: dict, **overrides) -> dict:
    payload = {
        "ok": True,
        "contract_version": "scheduler-health-v2",
        "snapshot_key": local["snapshot_key"],
        "generated_at": local["generated_at"],
        "generation_started_at": None,
        "published_at": "2026-08-21T07:08:00+00:00",
        "publication_backend": "embedded",
        "source_invocation_slot": None,
        "effective_checkpoint": None,
        "effective_invocation_slot": None,
        "scheduler_start_delay_seconds": None,
        "generation_delay_seconds": None,
        "publication_delay_seconds": 60,
        "publication_slo_seconds": 2700,
        "publication_within_slo": None,
        "missed_checkpoints_24h": None,
        "checkpoint_coverage_status": "INITIALIZING_24H_LEDGER",
        "checkpoint_evidence_contract_version": "scheduler-checkpoint-ledger-v1",
        "checkpoint_evidence_ready": False,
        "scheduler_readiness": "INITIALIZING",
        "expected_checkpoints_24h": 8,
        "published_on_time_24h": 0,
        "late_recoveries_24h": 0,
        "ledger_started_at": None,
        "evidence_lag_batches": 1,
        "scheduler_slo": {
            "contract_version": "scheduler-slo-v1",
            "guaranteed": False,
            "public_data_source_sla": False,
            "target_publication_within_minutes": 45,
            "coverage_window_hours": 24,
        },
        "recovery_mode": "none",
        "scheduler_enabled": True,
        "scheduler_primary_enabled": True,
        "scheduler_primary_provider": "github_actions",
        "cloudflare_dispatch_enabled": False,
        "cloudflare_dispatch_optional": True,
        "cloudflare_dispatch_gap": "OPTIONAL_DISPATCH_DISABLED",
        "unattended_refresh_ready": status["unattended_refresh_ready"],
        "scheduler_gap": None,
    }
    payload.update(overrides)
    return payload


def ui_delivery_fixtures(
    local: dict,
    *,
    current_allowed: bool = True,
    freshness_state: str | None = None,
) -> tuple[dict[str, dict], dict[str, dict]]:
    source_sha256, source_byte_size = source_snapshot_fixture(local)
    production = local.get("production_decision") or {}
    production_action = production.get("action") or "NO_QUALIFIED_PICK"
    global_action = (local.get("global_decision") or {}).get("action") or "NO_VALID_PICK"
    raw_count = production.get("qualified_candidate_count")
    qualified_count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0
    historical_count = qualified_count if production_action == "QUALIFIED_PICK" else 0
    snapshot_use = {
        "contract_version": "snapshot-use-v1",
        "mode": "CURRENT_RESEARCH" if current_allowed else "HISTORICAL_RESEARCH_ONLY",
        "freshness_state": freshness_state or ("fresh" if current_allowed else "stale"),
        "current_decision_allowed": current_allowed,
        "execution_review_allowed": bool(
            current_allowed and global_action == "REVIEW_EXECUTABLE_PICK"
        ),
        "blocker_codes": [] if current_allowed else ["SNAPSHOT_NOT_FRESH"],
        "evaluated_at": "2026-08-21T07:08:00.000Z",
        "snapshot_key": local["snapshot_key"],
        "source_snapshot_sha256": source_sha256,
        "source_snapshot_byte_size": source_byte_size,
    }
    effective = {
        "production_action": production_action if current_allowed else "HISTORICAL_ONLY",
        "global_action": global_action if current_allowed else "NO_VALID_PICK",
        "current_qualified_candidate_count": historical_count if current_allowed else 0,
        "historical_qualified_candidate_count": historical_count,
    }

    def asset(contract_version: str, **extra) -> dict:
        return {
            "contract_version": contract_version,
            "snapshot_key": local["snapshot_key"],
            "generated_at": local["generated_at"],
            "source_snapshot": {
                "sha256": source_sha256,
                "byte_size": source_byte_size,
            },
            **extra,
        }

    candidate_role_contract_version = "candidate-role-v1"
    candidate_rows = []
    if production_action == "QUALIFIED_PICK":
        for index in range(historical_count):
            candidate_id = "cand_" + hashlib.sha256(
                f"{local['snapshot_key']}:{index}".encode()
            ).hexdigest()[:20]
            production_role = "PRIMARY" if index == 0 else "QUALIFIED"
            candidate_rows.append({
                "id": candidate_id,
                "market": "us",
                "code": f"FIXTURE{index + 1:02d}",
                "role_contract_version": candidate_role_contract_version,
                "decision_roles": {
                    "production": production_role,
                    "legacy": "NONE",
                    "research": "NONE",
                },
                "decision_role": (
                    "production_primary" if index == 0 else "production_qualified"
                ),
            })
    qualified_candidate_ids = [row["id"] for row in candidate_rows]
    production_selection = {
        "role_contract_version": candidate_role_contract_version,
        "action": production_action,
        "primary_candidate_id": (
            qualified_candidate_ids[0] if qualified_candidate_ids else None
        ),
        "qualified_candidate_ids": qualified_candidate_ids,
        "qualified_candidate_count": len(qualified_candidate_ids),
    }

    ordering_contract_version = "decision-bound-first-then-published-desc-v1"
    decision_bound_event_ids = ["evt-fixture-bound"]
    event_rows = [
        {
            "event_id": "evt-fixture-bound",
            "market": "us",
            "symbol": "NTNX",
            "issuer": "Nutanix",
            "title": "Fixture decision-bound event",
            "event_type": "announcement",
            "direction": "positive",
            "decision_eligible": True,
            "decision_bound": True,
            "published_at": "2026-08-21T06:00:00Z",
        },
        {
            "event_id": "evt-fixture-unbound",
            "market": "hk",
            "symbol": "00700",
            "issuer": "Tencent",
            "title": "Fixture research-only event",
            "event_type": "news",
            "direction": "neutral",
            "decision_eligible": False,
            "decision_bound": False,
            "published_at": "2026-08-21T05:00:00Z",
        },
    ]
    event_publication = {
        "total": len(event_rows),
        "published": len(event_rows),
        "truncated": 0,
        "ordering_contract_version": ordering_contract_version,
        "decision_bound_event_ids": decision_bound_event_ids,
        "production_bound_event_ids": decision_bound_event_ids,
        "decision_bound_event_count": len(decision_bound_event_ids),
        "decision_bound_record_count": len(decision_bound_event_ids),
    }

    static = {
        "latest-summary": asset("ui-bootstrap-v1", markets={}),
        "candidates": asset(
            "ui-candidates-v2",
            role_contract_version=candidate_role_contract_version,
            production_selection=dict(production_selection),
            candidates=[
                {**row, "decision_roles": dict(row["decision_roles"])}
                for row in candidate_rows
            ],
            candidate_count=len(candidate_rows),
        ),
        "events": asset(
            "ui-events-v2",
            events=[dict(row) for row in event_rows],
            event_count=len(event_rows),
            event_publication=dict(event_publication),
        ),
    }
    api = {
        "latest-summary": {
            "contract_version": "ui-bootstrap-v1",
            "ok": True,
            "snapshot_use": snapshot_use,
            "effective_decisions": effective,
            "status": {
                "snapshot_use": snapshot_use,
                "effective_decisions": effective,
            },
            "latest": {
                **static["latest-summary"],
                "snapshot_use": snapshot_use,
                "effective_decisions": effective,
            },
        },
        "candidates": {
            **asset(
                "candidate-list-v2",
                role_contract_version=candidate_role_contract_version,
                production_selection=dict(production_selection),
                candidates=[
                    {**row, "decision_roles": dict(row["decision_roles"])}
                    for row in candidate_rows
                ],
                candidate_count=len(candidate_rows),
                scanned_count=0,
                page=1,
                limit=max(25, len(candidate_rows)),
                total=len(candidate_rows),
                returned_count=len(candidate_rows),
                has_more=False,
            ),
            "snapshot_use": snapshot_use,
            "effective_decisions": effective,
        },
        "events": {
            **asset(
                "event-list-v2",
                ordering_contract_version=ordering_contract_version,
                events=[dict(row) for row in event_rows],
                event_count=len(event_rows),
                page=1,
                limit=25,
                total=len(event_rows),
                returned_count=len(event_rows),
                has_more=False,
                event_publication=dict(event_publication),
                decision_bound={
                    "total": len(decision_bound_event_ids),
                    "matched": len(decision_bound_event_ids),
                    "returned": len(decision_bound_event_ids),
                    "all_matched_returned": True,
                    "ids": list(decision_bound_event_ids),
                },
            ),
            "snapshot_use": snapshot_use,
            "effective_decisions": effective,
        },
    }
    return api, static


class WorkflowReliabilityTests(unittest.TestCase):
    def test_node_lock_preflight_happens_before_expensive_provider_work(self) -> None:
        deploy = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(deploy.count("run: npm ci"), 1)
        self.assertLess(deploy.index("run: npm ci"), deploy.index("Generate smart pick snapshot"))
        preflight = deploy.split("- name: Install Node dependencies", 1)[1].split("- name:", 1)[0]
        self.assertNotIn("publish_guard", preflight)
        settlement = OBSERVATION_WORKFLOW.read_text(encoding="utf-8")
        self.assertLess(settlement.index("run: npm ci"), settlement.index("Settle, validate, and publish observation outcomes"))

    def test_compute_steps_reserve_time_inside_forty_minute_publication_budget(self) -> None:
        deploy = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 40", deploy)
        generation = deploy.split("- name: Generate smart pick snapshot", 1)[1].split("- name:", 1)[0]
        registration = deploy.split("- name: Register current snapshot outcomes", 1)[1].split("- name:", 1)[0]
        self.assertIn("timeout-minutes: 20", generation)
        self.assertIn("timeout-minutes: 5", registration)

    def test_publication_only_registers_current_rows_and_leaves_settlement_to_history(self) -> None:
        deploy = WORKFLOW.read_text(encoding="utf-8")
        history = OBSERVATION_WORKFLOW.read_text(encoding="utf-8")
        register = deploy.index("python scripts/settle_outcomes.py --register-current")
        self.assertLess(deploy.index("Validate published snapshot schema"), register)
        self.assertLess(register, deploy.index("Prepare immutable snapshot recovery bundle"))
        self.assertLess(register, deploy.index("- name: Build Worker assets"))
        self.assertEqual(deploy.count("python scripts/settle_outcomes.py"), 1)
        self.assertNotIn("python scripts/settle_rule_outcomes.py", deploy)
        self.assertEqual(deploy.count("python scripts/settle_opportunity_outcomes.py"), 1)
        verified = deploy.index("Verify complete deployed contract")
        self.assertLess(verified, deploy.index("python scripts/settle_opportunity_outcomes.py"))
        self.assertIn("--register-only", deploy[verified:])
        for command in (
            "settle_outcomes.py --contracts-only", "settle_observations.py --max-workers",
            "settle_rule_outcomes.py --max-workers", "settle_opportunity_outcomes.py --max-workers",
        ):
            self.assertIn(f"python scripts/{command}", history)
        for marker in (
            "history_evaluation.load_ledger_inventory", "VALID_ID.fullmatch",
            "data/outcomes/pred_*.json", "data/outcomes/executable/pred_*.json",
        ):
            self.assertIn(marker, history)

    def test_failed_ledger_contract_does_not_rerun_entire_provider_pool(self) -> None:
        workflow = OBSERVATION_WORKFLOW.read_text(encoding="utf-8")
        failure_branch = workflow.split("if ((settlement_status != 0)); then", 1)[1].split("fi", 1)[0]
        self.assertIn('exit "${settlement_status}"', failure_branch)
        self.assertNotIn("continue", failure_branch)
        # Git fetch/push and changed-cohort join conflicts retain bounded retries.
        self.assertIn("for attempt in 1 2 3", workflow)
        self.assertIn("Observation settlement join changed after rebase", workflow)

    def test_independent_ci_is_branch_protection_ready_and_never_publishes(self) -> None:
        self.assertTrue(CI_WORKFLOW.is_file())
        workflow = CI_WORKFLOW.read_text(encoding="utf-8")
        for token in (
            "pull_request:",
            "branches: [main]",
            "permissions:",
            "contents: read",
            "python -m unittest discover -s tests -v",
            "node --check src/index.js",
            "Parse workflow YAML",
            "yaml.safe_load",
            "npm run build",
            "python scripts/publish_data_assets.py --source-root public/data --dry-run",
            "npx --no-install wrangler deploy --dry-run",
        ):
            with self.subTest(token=token):
                self.assertIn(token, workflow)
        self.assertNotIn("CLOUDFLARE_API_TOKEN", workflow)
        self.assertNotIn("GITHUB_WORKFLOW_DISPATCH_TOKEN", workflow)
        self.assertEqual(
            workflow.count("python scripts/publish_data_assets.py --source-root public/data --dry-run"),
            1,
        )

    def test_live_workflows_fail_closed_instead_of_switching_r2_alias(self) -> None:
        guard = "R2 publication is fail-closed until the alias and Worker can roll back atomically."
        for path in (WORKFLOW, OBSERVATION_WORKFLOW):
            workflow = path.read_text(encoding="utf-8")
            with self.subTest(workflow=path.name):
                self.assertIn("ENABLE_R2_DATA_PUBLISH", workflow)
                self.assertIn(guard, workflow)
                self.assertNotIn("scripts/publish_data_assets.py", workflow)

    def test_isolated_observation_settlement_workflow_is_bounded_and_publishes_history(self) -> None:
        self.assertTrue(OBSERVATION_WORKFLOW.is_file())
        workflow = OBSERVATION_WORKFLOW.read_text(encoding="utf-8")
        for token in (
            'cron: "30 22 * * *"',
            'cron: "30 4 * * *"',
            "workflow_dispatch:",
            "group: xuangu-production",
            "cancel-in-progress: false",
            "permissions: {}",
            "contents: write",
            PINNED_ACTIONS["checkout"],
            "persist-credentials: false",
            PINNED_ACTIONS["setup-python"],
            PINNED_ACTIONS["setup-node"],
            'python-version: "3.12"',
            "cache: pip",
            "pip install -r requirements.txt",
            "timeout-minutes: 40",
            "python scripts/settle_observations.py --max-workers 12 --retries 0",
            "python scripts/settle_rule_outcomes.py --max-workers 12 --retries 0",
            "observation_outcome_ledger.validate_outcome_batch",
            "rule_outcome_ledger.validate_rule_outcome_batch",
            "data/outcomes/observation-settlements",
            "data/outcomes/rule-settlements",
            "-name '*.json'",
            "git fetch --prune origin main",
            "rebase origin/main",
            'validate_only "${settlement_tree}"',
            "Observation settlement join changed after rebase",
            "push origin HEAD:main",
            "push_with_scoped_token",
            "GIT_CONFIG_VALUE_0=\"AUTHORIZATION: basic ${auth_header}\"",
            "for attempt in 1 2 3",
            "Observation settlement failed after 3 bounded attempts",
            "npm ci",
            "python scripts/verify_deployment.py data/picks/latest.json",
            "--adopt-newer-live",
            "python scripts/build_worker_assets.py",
            "R2 publication is fail-closed until the alias and Worker can roll back atomically.",
            "npx --no-install wrangler deploy",
            "/api/history?page=1&limit=1",
            '"User-Agent": "xuangu-deployment-verifier/2.0"',
            "untracked_count=0",
            "[skip ci]",
        ):
            with self.subTest(token=token):
                self.assertIn(token, workflow)
        self.assertGreaterEqual(workflow.count('validate_only "${settlement_tree}"'), 2)
        self.assertEqual(workflow.count('post_rebase_validation_status="$?"'), 1)
        self.assertNotIn('if ! validate_only', workflow)
        self.assertEqual(workflow.count('settle_and_validate "${settlement_tree}"'), 1)
        self.assertEqual(workflow.count('settlement_status="$?"'), 1)
        self.assertNotIn('if ! settle_and_validate', workflow)
        self.assertEqual(workflow.count('publish_history_only "${settlement_tree}"'), 2)
        self.assertEqual(workflow.count('history_publish_status="$?"'), 2)
        self.assertNotIn('if ! publish_history_only', workflow)
        self.assertNotIn('git worktree remove "${settlement_tree}"', workflow)
        self.assertNotIn("git add data\n", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertNotIn("--retries 2", workflow)
        self.assertNotIn("CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}", workflow)
        self.assertGreaterEqual(
            workflow.count("CLOUDFLARE_API_TOKEN='${{ secrets.CLOUDFLARE_API_TOKEN }}'"),
            4,
        )
        self.assertLess(
            workflow.index("--adopt-newer-live"),
            workflow.index("python scripts/build_worker_assets.py"),
        )
        self.assertIn("history_deploy_attempted=0", workflow)
        self.assertIn('if [ "${history_deploy_attempted}" = "1" ]; then', workflow)
        self.assertIn("history_deploy_attempted=1", workflow)
        self.assertNotIn("history_deployed", workflow)
        self.assertLess(
            workflow.index("history_deploy_attempted=1"),
            workflow.rindex("npx --no-install wrangler deploy"),
        )

    def test_historical_replay_runs_only_in_github_and_dispatches_a_fresh_snapshot(self) -> None:
        self.assertTrue(HISTORICAL_REPLAY_WORKFLOW.is_file())
        workflow = HISTORICAL_REPLAY_WORKFLOW.read_text(encoding="utf-8")
        for token in (
            "workflow_dispatch:",
            'cron: "37 5 * * 1-6"',
            "permissions: {}",
            "group: xuangu-historical-replay",
            "cancel-in-progress: false",
            "runs-on: ubuntu-latest",
            "timeout-minutes: 60",
            "contents: write",
            "actions: write",
            PINNED_ACTIONS["checkout"],
            "persist-credentials: false",
            PINNED_ACTIONS["setup-python"],
            'python-version: "3.12"',
            "cache: pip",
            PINNED_ACTIONS["cache-restore"],
            PINNED_ACTIONS["cache-save"],
            "python scripts/build_historical_replay.py",
            "--max-workers 8",
            "data/backtests/archived-shortlist-replay-v1.json",
            "push_with_scoped_token",
            "GIT_CONFIG_VALUE_0=\"AUTHORIZATION: basic ${auth_header}\"",
            "for attempt in 1 2 3",
            "git fetch --prune origin main",
            "rebase origin/main",
            "[skip ci]",
            "actions/workflows/deploy-worker.yml/dispatches",
            "ref=main",
        ):
            with self.subTest(token=token):
                self.assertIn(token, workflow)
        lowered = workflow.lower()
        for forbidden in (
            "futu",
            "opend",
            "cloudflare_api_token",
            "wrangler",
            "data/picks/latest.json",
            "server.py --once",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, lowered)
        self.assertNotIn("persist-credentials: true", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertNotIn("git add data", workflow)

    def test_readme_documents_recovery_freshness_ui_and_observation_boundaries(self) -> None:
        readme = README.read_text(encoding="utf-8")
        for token in (
            "late_cron_recovery",
            "source_invocation_slot",
            "scheduler_delay_seconds",
            "最多 12 小时",
            "HISTORICAL_RESEARCH_ONLY",
            "current_decision_allowed=false",
            "SNAPSHOT_NOT_FRESH",
            "/api/candidates",
            "/api/events",
            "PENDING_MATURITY",
            "PENDING_DATA",
            "SETTLED",
            "06:30",
            "40 分钟",
            "单轮行情请求",
            "CLOUDFLARE_SCHEDULER_ENABLED=1",
            "GITHUB_WORKFLOW_DISPATCH_TOKEN",
            "Actions: write",
            "不能自动授权生产概率模型",
        ):
            with self.subTest(token=token):
                self.assertIn(token, readme)

    def test_readme_describes_the_device_free_snapshot_schedule_truthfully(self) -> None:
        readme = README.read_text(encoding="utf-8")
        for token in (
            "08:17",
            "10:17",
            "12:17",
            "15:17",
            "16:17",
            "20:17",
            "22:47",
            "08:47",
            "10:47",
            "12:47",
            "15:47",
            "16:47",
            "20:47",
            "23:17",
            "Asia/Shanghai",
            "data_mode=scheduled_snapshot",
            "device_dependency=false",
            "每次定时或手动快照生成任务",
            "不依赖 Render、Futu OpenD、个人电脑",
            "不是 100% 准点保证",
        ):
            with self.subTest(token=token):
                self.assertIn(token, readme)
        self.assertNotIn("每 15 秒", readme)

    def test_workflow_has_source_aware_fallbacks_and_stale_push_guard(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(workflow.count("- cron:"), 18)
        for hour in ("0", "2", "4", "7", "8", "12"):
            self.assertIn(f'cron: "17 {hour} * * 1-5"', workflow)
        self.assertIn('cron: "47 14 * * 1-5"', workflow)
        self.assertIn('cron: "17 20 * * 1-5"', workflow)
        self.assertIn('cron: "17 21 * * 1-5"', workflow)
        for hour in ("0", "2", "4", "7", "8", "12"):
            self.assertIn(f'cron: "47 {hour} * * 1-5"', workflow)
        self.assertIn('cron: "17 15 * * 1-5"', workflow)
        self.assertIn('cron: "47 20 * * 1-5"', workflow)
        self.assertIn('cron: "47 21 * * 1-5"', workflow)
        self.assertNotIn('cron: "47 12 * * 0"', workflow)
        self.assertNotIn('cron: "58 0,1,2,4,5,6,15 * * 1-5"', workflow)
        self.assertNotIn('cron: "28 1,2,3,5,6,7,16 * * 1-5"', workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("SCHEDULE_GATE_STATUS_URL: https://xuangu.alixjd.com/api/latest", workflow)
        self.assertIn("scheduler:", workflow)
        self.assertIn("cron:", workflow)
        self.assertIn("scheduled_at:", workflow)
        self.assertIn('echo "scheduled_like=${SCHEDULED_LIKE}"', workflow)
        self.assertIn("inputs.scheduler == 'cloudflare-cron-v1'", workflow)
        self.assertIn("SCHEDULE_GATE_CRON: ${{ github.event.schedule || inputs.cron }}", workflow)
        self.assertIn("SCHEDULE_GATE_SCHEDULED_AT: ${{ inputs.scheduled_at }}", workflow)
        self.assertIn("--adopt-newer-live", workflow)
        self.assertIn("for attempt in 1 2 3", workflow)
        self.assertIn("python scripts/settle_outcomes.py", workflow)
        self.assertLess(
            workflow.index("Generate smart pick snapshot"),
            workflow.index("python scripts/settle_outcomes.py"),
        )
        self.assertLess(
            workflow.index("python scripts/settle_outcomes.py"),
            workflow.index("Prepare immutable snapshot recovery bundle"),
        )
        self.assertIn("AUTOMATION_TRIGGER: ${{ steps.trigger_context.outputs.scheduled_like == 'true' && 'schedule' || github.event_name }}", workflow)
        self.assertIn("SCHEDULED_SLOT: ${{ steps.schedule_gate.outputs.slot }}", workflow)
        self.assertIn(
            "SCHEDULED_INVOCATION_SLOT: ${{ steps.schedule_gate.outputs.invocation_slot }}",
            workflow,
        )
        self.assertIn(
            "SCHEDULED_SOURCE_INVOCATION_SLOT: ${{ steps.schedule_gate.outputs.source_invocation_slot }}",
            workflow,
        )
        self.assertIn(
            "SCHEDULER_DELAY_SECONDS: ${{ steps.schedule_gate.outputs.scheduler_delay_seconds }}",
            workflow,
        )
        self.assertIn(
            "SCHEDULE_RECOVERY_MODE: ${{ steps.schedule_gate.outputs.recovery_mode }}",
            workflow,
        )
        self.assertIn("python scripts/deployment_order_guard.py data/picks/latest.json", workflow)
        self.assertIn(
            "steps.trigger_context.outputs.scheduled_like == 'true' && steps.schedule_gate.outputs.should_run == 'true'",
            workflow,
        )
        self.assertIn("steps.publish_guard.outputs.should_publish == 'true'", workflow)
        self.assertIn("should_publish: ${{ steps.publish_guard.outputs.should_publish }}", workflow)
        self.assertIn('EVENT_SCAN_CANDIDATES_PER_MARKET: "30"', workflow)
        self.assertIn('GENERATION_ATTEMPT="${attempt}" python server.py --once --force', workflow)
        self.assertIn('python server.py --once --force --quiet', workflow)

    def test_workflow_rotates_long_history_kline_caches_to_v2(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        for prefix in ("a-share-d1-v2-", "hk-us-d1-v2-"):
            with self.subTest(prefix=prefix):
                self.assertIn(prefix, workflow)
        for stale_prefix in ("a-share-d1-v1-", "hk-us-d1-v1-"):
            with self.subTest(stale_prefix=stale_prefix):
                self.assertNotIn(stale_prefix, workflow)

    def test_production_configuration_has_no_device_quote_gateway_dependency(self) -> None:
        production_configuration = "\n".join(
            [
                WORKFLOW.read_text(encoding="utf-8"),
                WRANGLER.read_text(encoding="utf-8"),
            ]
        ).lower()
        for forbidden in ("realtime_gateway_url", "xuangu-quotes", "futu_opend"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, production_configuration)
        self.assertFalse((WORKFLOW.parent / "configure-realtime-dns.yml").exists())

    def test_workflow_actions_use_node24_runtime_generations(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        expected_counts = {
            PINNED_ACTIONS["checkout"]: 4,
            PINNED_ACTIONS["setup-python"]: 4,
            PINNED_ACTIONS["setup-node"]: 1,
            PINNED_ACTIONS["cache-restore"]: 4,
            PINNED_ACTIONS["cache-save"]: 4,
            PINNED_ACTIONS["upload-artifact"]: 3,
            PINNED_ACTIONS["download-artifact"]: 3,
        }
        for action, count in expected_counts.items():
            with self.subTest(action=action):
                self.assertEqual(workflow.count(action), count)

        for path in (WORKFLOW, OBSERVATION_WORKFLOW, CI_WORKFLOW):
            for action in re.findall(r"uses:\s+([^\s#]+)", path.read_text(encoding="utf-8")):
                with self.subTest(path=path.name, action=action):
                    self.assertRegex(action, r"^[^@]+@[0-9a-f]{40}$")

    def test_workflow_archives_verified_timestamp_and_optional_ledger_or_fails_red(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("recovery-manifest.json", workflow)
        self.assertIn("ledger_present", workflow)
        self.assertIn("archive ledger_present does not match ledger_files", workflow)
        self.assertIn("immutable archive snapshot sha256", workflow)
        self.assertIn('pathlib.Path("data/outcomes").rglob("*.json")', workflow)
        self.assertIn('rglob(pattern)', workflow)
        self.assertIn(PINNED_ACTIONS["upload-artifact"], workflow)
        self.assertIn(PINNED_ACTIONS["download-artifact"], workflow)
        self.assertIn("Install archive validation dependencies", workflow)
        self.assertIn("git worktree add --detach", workflow)
        self.assertIn('rebase origin/main', workflow)
        self.assertIn("Archive push attempt ${attempt}/3", workflow)
        self.assertIn('git -C "${archive_tree}" add -- data', workflow)
        self.assertIn('archive_add_status="$?"', workflow)
        self.assertIn("Archive staging failed on attempt ${attempt}", workflow)
        self.assertIn("push_archive_with_scoped_token", workflow)
        self.assertEqual(workflow.count("persist-credentials: false"), 4)
        self.assertIn("Archive failed after 3 bounded attempts", workflow)
        self.assertIn("[skip ci]", workflow)
        self.assertIn("from scripts.snapshot_archive_policy import ARCHIVE_POLICY, archive_reasons", workflow)
        self.assertIn("reasons = archive_reasons(snapshot)", workflow)
        self.assertIn('"archive_reasons": reasons', workflow)
        self.assertIn("if: steps.snapshot_bundle.outcome == 'success'", workflow)
        self.assertIn("needs.deploy.outputs.should_publish != 'false'", workflow)
        self.assertNotIn("continue-on-error", workflow)
        self.assertNotIn("git-auto-commit-action", workflow)

    def test_verified_checkpoint_receipt_is_small_post_deploy_evidence_only(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        verify = workflow.index("Verify complete deployed contract")
        create = workflow.index("Create verified scheduler checkpoint receipt")
        upload = workflow.index("Upload verified scheduler checkpoint receipt")
        ledger_job = workflow.index("  checkpoint-ledger:")
        self.assertLess(verify, create)
        self.assertLess(create, upload)
        self.assertLess(upload, ledger_job)
        for token in (
            "scripts/scheduler_checkpoint_ledger.py create",
            "scripts/scheduler_checkpoint_ledger.py validate",
            "scripts/scheduler_checkpoint_ledger.py\" install",
            "needs.deploy.outputs.has_checkpoint_receipt == 'true'",
            "data/outcomes/scheduler-checkpoints/${receipt_name}",
            "Scheduler receipt push attempt ${attempt}/3",
            "Scheduler receipt persistence failed after 3 bounded attempts",
            "[skip ci]",
        ):
            with self.subTest(token=token):
                self.assertIn(token, workflow)
        receipt_section = workflow[ledger_job:]
        self.assertNotIn("snapshot-recovery-", receipt_section)
        self.assertNotIn("merge_archive_payload.py", receipt_section)
        self.assertNotIn("git add -- data", receipt_section)
        self.assertIn('git -C "${receipt_tree}" add -- "${target_relative}"', receipt_section)
        self.assertIn("contents: write", receipt_section)

    def test_workflow_uses_least_privilege_jobs_and_full_post_deploy_verifier(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions: {}", workflow)
        deploy_section = workflow[workflow.index("  deploy:") : workflow.index("  archive:")]
        archive_section = workflow[workflow.index("  archive:") :]
        self.assertIn("contents: read", deploy_section)
        self.assertNotIn("contents: write", deploy_section)
        self.assertIn("contents: write", archive_section)
        self.assertLess(workflow.index("npx --no-install wrangler deploy"), workflow.index("Verify complete deployed contract"))
        self.assertIn("python scripts/verify_deployment.py public/data/picks/latest.json", workflow)
        self.assertIn("--attempts 8", workflow)
        self.assertIn("--timeout-seconds 15", workflow)

    def test_every_deploy_path_validates_immutable_bundle_before_deploy(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        validation = "python scripts/validate_snapshot.py data/picks/latest.json"
        self.assertIn(validation, workflow)
        self.assertLess(workflow.index(validation), workflow.index("npx --no-install wrangler deploy"))
        validation_step = workflow[
            workflow.rindex("- name:", 0, workflow.index(validation)) : workflow.index(validation) + len(validation)
        ]
        self.assertIn(
            "if: steps.trigger_context.outputs.scheduled_like != 'true' || steps.schedule_gate.outputs.should_run == 'true'",
            validation_step,
        )

    def test_failed_deployment_attempt_or_verification_rolls_back_exact_previous_version(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        capture = "npx --no-install wrangler deployments status --name xuangu --json"
        deploy = "npx --no-install wrangler deploy\n          --message"
        verify = "Verify complete deployed contract"
        rollback = "npx --no-install wrangler rollback"
        for token in (
            capture,
            "id: rollback_target",
            "id: deploy_worker",
            "id: verify_deployment",
            rollback,
            "steps.rollback_target.outputs.version_id",
            "steps.rollback_target.outcome == 'success'",
            "steps.deploy_worker.outcome != 'skipped'",
            "--yes",
            "rollback-target-latest.json",
            "rollback-result-deployment.json",
            "rollback did not restore the exact previous version at 100%",
            "rollback snapshot identity verification failed",
            "snapshot_sha256",
        ):
            with self.subTest(token=token):
                self.assertIn(token, workflow)
        self.assertNotIn("steps.deploy_worker.outcome == 'success'", workflow)
        self.assertNotIn("steps.verify_deployment.outcome == 'failure'", workflow)
        self.assertLess(workflow.index(capture), workflow.index(deploy))
        self.assertLess(workflow.index(deploy), workflow.index(verify))
        self.assertLess(workflow.index(verify), workflow.index(rollback))
        self.assertGreaterEqual(workflow.count("python scripts/verify_deployment.py"), 2)

    def test_all_static_requests_run_through_worker_security_contract(self) -> None:
        config = json.loads(WRANGLER.read_text(encoding="utf-8"))
        self.assertIs(config["assets"]["run_worker_first"], True)


class DeploymentVerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = load_verify_module()

    def setUp(self) -> None:
        self.local = snapshot_fixture()
        self.source_sha256, self.source_byte_size = source_snapshot_fixture(self.local)
        self.status = {
            key: self.local[key]
            for key in self.module.STATUS_REQUIRED_FIELDS
        } | {
            "ok": True,
            "has_latest": True,
            "time": "2026-08-22T10:00:00+08:00",
            "data_mode": "scheduled_snapshot",
            "quote_delivery_mode": "scheduled_snapshot",
            "device_dependency": False,
            "schedule_time_zone": "Asia/Shanghai",
            "schedule_primary_checkpoints": [
                "08:17", "10:17", "12:17", "15:17", "16:17", "20:17", "22:47",
            ],
            "schedule_fallback_checkpoints": [
                "08:47", "10:47", "12:47", "15:47", "16:47", "20:47", "23:17",
            ],
            "snapshot_as_of": self.local["generated_at"],
            "scheduler_primary_enabled": True,
            "scheduler_primary_provider": "github_actions",
            "cloudflare_dispatch_enabled": False,
            "cloudflare_dispatch_optional": True,
            "active_refresh_mode": "github_actions_primary_with_30m_watchdog",
            "scheduler_health_contract_version": "scheduler-health-v2",
            "readiness_contract_version": "production-readiness-v1",
            "research_decision_ready": False,
            "checkpoint_evidence_ready": False,
            "unattended_refresh_ready": False,
            "calibrated_execution_ready": False,
            "next_refresh": "2026-08-24T08:17:00+08:00",
            "next_active_refresh": "2026-08-24T08:17:00+08:00",
            "schedule_us_post_close": {
                "contract_version": "us-post-close-schedule-v1",
                "market_time_zone": "America/New_York",
                "market_checkpoint": "16:17",
                "primary_beijing_variants": ["04:17 夏令时", "05:17 冬令时"],
                "watchdog_beijing_variants": ["04:47 夏令时", "05:47 冬令时"],
                "china_days": "周二至周六",
                "dst_variant_selected_at_runtime": True,
            },
            "runtime_contract_version": "worker-runtime-v1",
            "source_snapshot_sha256": self.source_sha256,
            "source_snapshot_byte_size": self.source_byte_size,
        }
        self.latest = dict(self.local)

    def test_live_code_normalization_matches_worker_facing_contract(self) -> None:
        cases = {
            ("a_share", "SH600000"): "600000",
            ("a_share", "SZ.600000"): "600000",
            ("a_share", "600000.SH"): "600000",
            ("hk", "700"): "0700.HK",
            ("hk", "00700.HK"): "0700.HK",
            ("us", "BRK.B"): "BRK-B",
            ("us", "BRK_B"): "BRK-B",
        }
        for (market, raw), expected in cases.items():
            with self.subTest(market=market, raw=raw):
                self.assertEqual(self.module._normalize_live_code(market, raw), expected)

    def test_matching_status_latest_sha_date_and_global_action_pass(self) -> None:
        self.assertEqual(
            self.module.deployment_mismatches(self.local, self.status, self.latest),
            [],
        )

    def test_workflow_utc_crons_are_github_primary_plus_watchdogs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        actual: set[tuple[int, int]] = set()
        for minute, hours in re.findall(r'cron: "(\d+) ([\d,]+) \* \* 1-5"', workflow):
            for hour in hours.split(","):
                local_minutes = (int(hour) * 60 + int(minute) + 8 * 60) % (24 * 60)
                actual.add(divmod(local_minutes, 60))

        expected_primary_and_watchdogs = {
            (8, 17), (10, 17), (12, 17), (15, 17), (16, 17), (20, 17), (22, 47),
            (4, 17), (5, 17),
            (8, 47), (10, 47), (12, 47), (15, 47), (16, 47), (20, 47), (23, 17),
            (4, 47), (5, 47),
        }
        self.assertEqual(actual, expected_primary_and_watchdogs)
        self.assertEqual(
            self.module.GITHUB_WATCHDOG_UTC_SCHEDULES,
            (
                (47, (0, 2, 4, 7, 8, 12), None),
                (17, (15,), None),
                (47, (20, 21), 16),
            ),
        )

    def test_scheduled_snapshot_status_contract_rejects_device_or_live_mode(self) -> None:
        self.assertEqual(
            self.module.scheduled_snapshot_status_errors(self.local, self.status),
            [],
        )
        unsafe = dict(
            self.status,
            data_mode="request_time_live",
            device_dependency=True,
        )
        errors = self.module.scheduled_snapshot_status_errors(self.local, unsafe)
        self.assertTrue(any("data_mode" in error for error in errors))
        self.assertTrue(any("device_dependency" in error for error in errors))

        wrong_scheduler_contract = dict(
            self.status,
            scheduler_health_contract_version="scheduler-health-v1",
        )
        errors = self.module.scheduled_snapshot_status_errors(
            self.local,
            wrong_scheduler_contract,
        )
        self.assertTrue(any("scheduler_health_contract_version" in error for error in errors))

    def test_scheduled_snapshot_status_requires_the_exact_active_refresh_path(self) -> None:
        wrong = dict(
            self.status,
            next_refresh="2026-08-23T03:02:00+08:00",
        )
        errors = self.module.scheduled_snapshot_status_errors(self.local, wrong)
        self.assertTrue(any("next_refresh" in error and "expected" in error for error in errors))

        after_primary = dict(
            self.status,
            time="2026-08-24T08:18:00+08:00",
            next_refresh="2026-08-24T08:47:00+08:00",
            next_active_refresh="2026-08-24T08:47:00+08:00",
        )
        errors = self.module.scheduled_snapshot_status_errors(self.local, after_primary)
        self.assertTrue(any("next_refresh" in error for error in errors))
        self.assertTrue(any("next_active_refresh" in error for error in errors))

        after_fallback = dict(
            self.status,
            time="2026-08-24T08:48:00+08:00",
            next_refresh="2026-08-24T10:17:00+08:00",
            next_active_refresh="2026-08-24T10:17:00+08:00",
        )
        self.assertEqual(
            self.module.scheduled_snapshot_status_errors(self.local, after_fallback),
            [],
        )

    def test_scheduled_snapshot_status_rejects_disabled_github_primary(self) -> None:
        watchdog = dict(
            self.status,
            time="2026-08-29T17:13:45+08:00",
            scheduler_primary_enabled=False,
            active_refresh_mode="github_watchdog_only",
            next_refresh="2026-08-31T08:47:00+08:00",
            next_active_refresh="2026-08-31T08:47:00+08:00",
        )
        errors = self.module.scheduled_snapshot_status_errors(self.local, watchdog)
        self.assertTrue(any("scheduler_primary_enabled" in error for error in errors))
        self.assertTrue(any("active_refresh_mode" in error for error in errors))

    def test_scheduler_gate_accepts_initializing_but_rejects_fake_evidence(self) -> None:
        gate = scheduler_gate_fixture(self.local, self.status)
        self.assertEqual(self.module.scheduler_gate_errors(self.local, self.status, gate), [])

        fake_zero = dict(gate, missed_checkpoints_24h=0)
        errors = self.module.scheduler_gate_errors(self.local, self.status, fake_zero)
        self.assertTrue(any("missed_checkpoints_24h" in error for error in errors))

        unsafe_slo = dict(gate, scheduler_slo=dict(gate["scheduler_slo"], guaranteed=True))
        errors = self.module.scheduler_gate_errors(self.local, self.status, unsafe_slo)
        self.assertTrue(any("guaranteed" in error for error in errors))

    def test_scheduler_gate_accepts_manual_refresh_without_slo_after_ledger_matures(self) -> None:
        status = dict(self.status, checkpoint_evidence_ready=True, unattended_refresh_ready=False)
        gate = scheduler_gate_fixture(
            self.local, status, scheduler_readiness="DEGRADED", checkpoint_evidence_ready=True,
            checkpoint_coverage_status="COMPLETE_24H_LEDGER", missed_checkpoints_24h=2,
            effective_checkpoint=None, checkpoint_publication_delay_seconds=None,
            publication_within_slo=None,
        )
        self.assertEqual(self.module.scheduler_gate_errors(self.local, status, gate), [])
        self.assertIsNone(gate["publication_within_slo"])
        self.assertIs(gate["unattended_refresh_ready"], False)
        # READY describes the prior ledger; a manual publication still cannot
        # establish that this publication met a scheduled checkpoint.
        ready_ledger = dict(gate, scheduler_readiness="READY", missed_checkpoints_24h=0)
        self.assertEqual(self.module.scheduler_gate_errors(self.local, status, ready_ledger), [])
        claimed_ready = dict(ready_ledger, unattended_refresh_ready=True)
        errors = self.module.scheduler_gate_errors(self.local, status, claimed_ready)
        self.assertTrue(any("unattended_refresh_ready" in error for error in errors))

    def test_scheduler_gate_requires_boolean_slo_for_scheduled_publication(self) -> None:
        status = dict(self.status, checkpoint_evidence_ready=True, unattended_refresh_ready=False)
        gate = scheduler_gate_fixture(
            self.local, status, scheduler_readiness="DEGRADED", checkpoint_evidence_ready=True,
            checkpoint_coverage_status="COMPLETE_24H_LEDGER", missed_checkpoints_24h=2,
            effective_checkpoint="2026-08-21T15:17:00+08:00",
            checkpoint_publication_delay_seconds=600,
        )
        for within_slo in (True, False):
            with self.subTest(within_slo=within_slo):
                self.assertEqual(self.module.scheduler_gate_errors(
                    self.local, status, dict(gate, publication_within_slo=within_slo),
                ), [])
        for overrides in (
            {}, {"checkpoint_publication_delay_seconds": None}, {"effective_checkpoint": None},
        ):
            with self.subTest(overrides=overrides):
                errors = self.module.scheduler_gate_errors(self.local, status, dict(gate, **overrides))
                self.assertTrue(any("publication_within_slo" in error for error in errors))

    def test_scheduler_gate_unavailable_timing_cannot_claim_slo_success(self) -> None:
        status = dict(self.status, checkpoint_evidence_ready=True, unattended_refresh_ready=False)
        base = scheduler_gate_fixture(
            self.local, status, scheduler_readiness="DEGRADED", checkpoint_evidence_ready=True,
            checkpoint_coverage_status="COMPLETE_24H_LEDGER", missed_checkpoints_24h=2,
            publication_within_slo=True,
        )
        for overrides in (
            {}, {"effective_checkpoint": "2026-08-21T15:17:00+08:00"},
            {"checkpoint_publication_delay_seconds": 600},
        ):
            with self.subTest(overrides=overrides):
                errors = self.module.scheduler_gate_errors(self.local, status, dict(base, **overrides))
                self.assertTrue(any("cannot be true without checkpoint timing evidence" in error for error in errors))

    def test_mismatch_reports_snapshot_key_and_sha(self) -> None:
        latest = dict(self.latest, snapshot_key="old.json")
        errors = self.module.deployment_mismatches(self.local, self.status, latest)
        self.assertTrue(any("latest.snapshot_key" in error for error in errors))
        self.assertTrue(any("latest.sha256" in error for error in errors))

    def test_polling_retries_with_injected_urls_without_network(self) -> None:
        calls: list[str] = []
        sleeps: list[float] = []
        attempt = {"number": 0}

        def fetch_json(url: str) -> dict:
            calls.append(url)
            if url.endswith("/api/status"):
                attempt["number"] += 1
                if attempt["number"] == 1:
                    return dict(self.status, generated_at="2026-08-21T14:58:00+08:00")
                return self.status
            return self.latest

        result = self.module.poll_deployment(
            self.local,
            base_url="https://selector.example.test/root/",
            attempts=2,
            delay_seconds=0.25,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
            fetcher=fetch_json,
            sleeper=sleeps.append,
        )
        self.assertEqual(result["snapshot_key"], self.local["snapshot_key"])
        self.assertEqual(sleeps, [0.25])
        self.assertEqual(
            calls,
            [
                "https://selector.example.test/root/api/status",
                "https://selector.example.test/root/api/status",
            ],
        )

    def test_polling_fails_after_bounded_attempts(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "deployment verification failed"):
            self.module.poll_deployment(
                self.local,
                base_url="https://selector.example.test",
                attempts=2,
                delay_seconds=0,
                source_snapshot_sha256=self.source_sha256,
                source_snapshot_byte_size=self.source_byte_size,
                fetcher=lambda _url: {},
                sleeper=lambda _seconds: None,
            )

    def test_status_poll_requires_runtime_contract_and_exact_source_identity(self) -> None:
        missing = object()
        cases = (
            ("missing runtime contract", "runtime_contract_version", missing),
            ("wrong runtime contract", "runtime_contract_version", "legacy-runtime-v0"),
            ("missing source hash", "source_snapshot_sha256", missing),
            ("wrong source hash", "source_snapshot_sha256", "0" * 64),
            ("missing source byte size", "source_snapshot_byte_size", missing),
            ("wrong source byte size", "source_snapshot_byte_size", self.source_byte_size + 1),
        )
        for label, field, value in cases:
            calls: list[str] = []
            status = dict(self.status)
            if value is missing:
                status.pop(field)
            else:
                status[field] = value
            with self.subTest(label=label):
                with self.assertRaisesRegex(RuntimeError, field):
                    self.module.poll_deployment(
                        self.local,
                        base_url="https://selector.example.test",
                        attempts=1,
                        delay_seconds=0,
                        source_snapshot_sha256=self.source_sha256,
                        source_snapshot_byte_size=self.source_byte_size,
                        fetcher=lambda url: calls.append(url) or status,
                        sleeper=lambda _seconds: None,
                    )
                self.assertEqual(calls, ["https://selector.example.test/api/status"])

    def test_source_snapshot_identity_uses_exact_input_bytes(self) -> None:
        content = b'{\n  "snapshot_key": "fixture.json"\n}\n'
        self.assertEqual(
            self.module.source_snapshot_identity(content),
            (hashlib.sha256(content).hexdigest(), len(content)),
        )

    def test_full_poll_waits_for_exact_identity_before_running_live_contract(self) -> None:
        local = snapshot_fixture()
        local["production_decision"] = {
            "contract_version": "production-rule-10d-v1",
            "decision_scope": "global_10d",
            "action_basis": "dual_track_candidate_qualification_v3",
            "rule_model_id": "ten-day-audited-rule-ensemble-v3",
            "score_kind": "RULE_QUALIFICATION_SCORE",
            "action": "QUALIFIED_PICK",
            "primary": {"qualification_id": "qual_new"},
            "qualified_candidate_count": 1,
        }
        source_sha256, source_byte_size = source_snapshot_fixture(local)
        ui_api, ui_static = ui_delivery_fixtures(local)
        current_status = dict(
            self.status,
            production_action="QUALIFIED_PICK",
            qualification_id="qual_new",
            calibrated_action="NO_VALID_PICK",
            prediction_id=None,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
        )
        old_status = dict(
            current_status,
            production_action="NO_QUALIFIED_PICK",
            qualification_id=None,
        )
        history = {
            "ok": True,
            "meta": {
                "view": "raw",
                "raw_run_count": 1,
                "observation_performance": observation_performance_fixture(),
            },
            "history": [{
                "snapshot_key": local["snapshot_key"],
                "generated_at": local["generated_at"],
                "target_date": local["target_date"],
                "signal_date": local["signal_date"],
                "global_decision": {"action": "NO_VALID_PICK"},
                "production_decision": {"action": "QUALIFIED_PICK"},
            }],
        }
        calls: list[str] = []
        sleeps: list[float] = []
        status_reads = 0

        def json_fetcher(url: str) -> dict:
            nonlocal status_reads
            parsed = urllib.parse.urlsplit(url)
            calls.append(parsed.path)
            if parsed.path == "/api/status":
                status_reads += 1
                return old_status if status_reads <= 2 else current_status
            if parsed.path == "/api/gate-status":
                return scheduler_gate_fixture(local, current_status)
            if parsed.path == "/api/latest":
                return local
            if parsed.path == "/api/latest-summary":
                return ui_api["latest-summary"]
            if parsed.path == "/api/candidates":
                return ui_api["candidates"]
            if parsed.path == "/api/events":
                return ui_api["events"]
            if parsed.path == "/api/pick":
                return local
            if parsed.path == "/api/history":
                return history
            if parsed.path == "/api/live":
                query = urllib.parse.parse_qs(parsed.query)
                market = query["market"][0]
                decision = local["markets"][market]["decision"]
                candidate = decision.get("primary") or decision.get("blocked_candidate")
                return live_payload_fixture(
                    local,
                    market,
                    candidate["code"],
                    candidate["realtime"],
                )
            raise AssertionError(url)

        html_headers = {
            "content-type": "text/html; charset=utf-8",
            "strict-transport-security": "max-age=31536000; includeSubDomains",
            "x-content-type-options": "nosniff",
            "referrer-policy": "strict-origin-when-cross-origin",
            "permissions-policy": "camera=(), microphone=()",
        }

        def response_fetcher(url: str, follow: bool):
            if url.startswith("http://"):
                return 308, {"location": "https://selector.example.test/"}, b""
            path = urllib.parse.urlsplit(url).path
            by_path = {
                "/data/picks/ui-bootstrap.json": ui_static["latest-summary"],
                "/data/picks/ui-candidates.json": ui_static["candidates"],
                "/data/picks/ui-events.json": ui_static["events"],
            }
            if path in by_path:
                return 200, {"content-type": "application/json"}, json.dumps(
                    by_path[path], separators=(",", ":")
                ).encode()
            body = b'<main id="mainContent"><button id="tab-history"></button><script src="/static/app.js"></script>'
            return 200, html_headers, body

        result = self.module.poll_full_deployment(
            local,
            base_url="https://selector.example.test",
            attempts=4,
            delay_seconds=0.25,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
            json_fetcher=json_fetcher,
            response_fetcher=response_fetcher,
            sleeper=sleeps.append,
        )

        self.assertEqual(result["snapshot_key"], local["snapshot_key"])
        self.assertEqual(sleeps, [0.25, 0.25])
        self.assertEqual(
            calls[:6],
            ["/api/status"] * 4 + ["/api/gate-status", "/api/latest"],
        )
        first_live = calls.index("/api/live")
        self.assertNotIn("/api/live", calls[:first_live])

    def test_full_poll_survives_mixed_edges_without_spending_unused_live_requests(self) -> None:
        # One edge already knows the new release. Another serves the old status
        # for several rounds, followed by a stale live index for one request.
        reads = []
        sleeps = []
        current_status = self.status

        def fetch(url):
            reads.append(url)
            if url.endswith("/api/status"):
                if 2 <= len(reads) <= 4:
                    return dict(current_status, snapshot_key="old.json")
                return current_status
            if "/api/live?" in url:
                raise OSError("LIVE_CODE_NOT_IN_CURRENT_SNAPSHOT")
            raise AssertionError(url)

        def replay(local, *, json_fetcher, base_url, **kwargs):
            if len(reads) < 4:
                return original(local, json_fetcher=json_fetcher, base_url=base_url, **kwargs)
            if len(reads) == 4:
                json_fetcher(base_url + "/api/live?market=us&code=ECHO")
            return local, []

        original = self.module.full_deployment_errors
        count = sum(len(self.module._live_candidates(self.local, market))
                    for market in ("a_share", "hk", "us"))
        self.assertGreater(count, 0)
        with mock.patch.object(self.module, "LIVE_CONTRACT_REQUEST_BUDGET", count * 3), \
             mock.patch.object(self.module, "full_deployment_errors", side_effect=replay):
            result = self.module.poll_full_deployment(
                self.local, base_url="https://selector.example.test",
                attempts=8, delay_seconds=1,
                source_snapshot_sha256=self.source_sha256,
                source_snapshot_byte_size=self.source_byte_size,
                json_fetcher=fetch, response_fetcher=lambda *_: self.fail("unexpected static call"),
                sleeper=sleeps.append,
            )
        self.assertIs(result, self.local)
        self.assertEqual(sleeps, [1] * 4)

    def test_full_poll_retries_final_contract_with_a_bounded_live_budget(self) -> None:
        local = snapshot_fixture()
        local["markets"]["a_share"]["decision"]["watchlist"] = [
            {
                "code": f"{600000 + index:06d}",
                "realtime": realtime_fixture(volume_unit="lot"),
            }
            for index in range(23)
        ]
        source_sha256, source_byte_size = source_snapshot_fixture(local)
        current_status = dict(
            self.status,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
        )
        full_attempts: list[int] = []
        live_calls: list[str] = []
        count = sum(len(self.module._live_candidates(local, market))
                    for market in ("a_share", "hk", "us"))

        def json_fetcher(url: str) -> dict:
            if url.endswith("/api/status"):
                return current_status
            if "/api/live?" in url:
                live_calls.append(url)
                return {}
            if url.endswith("/api/latest"):
                return local
            raise AssertionError(url)

        def transient_failure(*_args, **_kwargs):
            full_attempts.append(1)
            for i in range(count):
                _kwargs["json_fetcher"](f"https://selector.example.test/api/live?market=us&code={i}")
            return local, ["transient final-contract failure"]

        with mock.patch.object(self.module, "full_deployment_errors", side_effect=transient_failure):
            with self.assertRaisesRegex(RuntimeError, "full deployment verification failed"):
                self.module.poll_full_deployment(
                    local,
                    base_url="https://selector.example.test",
                    attempts=8,
                    delay_seconds=0,
                    source_snapshot_sha256=source_sha256,
                    source_snapshot_byte_size=source_byte_size,
                    json_fetcher=json_fetcher,
                    response_fetcher=lambda _url, _follow: (200, {}, b""),
                    sleeper=lambda _seconds: None,
                )

        self.assertEqual(len(full_attempts), 3)
        self.assertEqual(len(live_calls), 3 * count)
        self.assertLessEqual(len(live_calls), 90)

    def test_candidate_union_over_90_fails_before_any_remote_request(self) -> None:
        local = snapshot_fixture()
        local["markets"] = {
            "a_share": {
                "decision": {
                    "watchlist": [
                        {
                            "code": f"{600000 + index:06d}",
                            "realtime": realtime_fixture(volume_unit="lot"),
                        }
                        for index in range(91)
                    ]
                }
            },
            "hk": {"decision": {"watchlist": []}},
            "us": {"decision": {"watchlist": []}},
        }
        source_sha256, source_byte_size = source_snapshot_fixture(local)
        calls: list[str] = []
        with self.assertRaisesRegex(ValueError, "91 > 90"):
            self.module.poll_full_deployment(
                local,
                base_url="https://selector.example.test",
                attempts=8,
                delay_seconds=0,
                source_snapshot_sha256=source_sha256,
                source_snapshot_byte_size=source_byte_size,
                json_fetcher=lambda url: calls.append(url) or {},
                response_fetcher=lambda _url, _follow: (200, {}, b""),
                sleeper=lambda _seconds: None,
            )
        self.assertEqual(calls, [])

    def test_fetch_json_non_2xx_reports_bounded_body_and_cf_ray(self) -> None:
        body = ("服务不可用:" + "x" * 1000 + "TAIL_MUST_NOT_LEAK").encode("utf-8")
        with mock.patch.object(
            self.module,
            "fetch_response",
            return_value=(503, {"CF-Ray": "abc123-SIN"}, body),
        ):
            with self.assertRaises(OSError) as captured:
                self.module.fetch_json("https://selector.example.test/api/status")

        message = str(captured.exception)
        self.assertIn("returned HTTP 503", message)
        self.assertIn("cf-ray=abc123-SIN", message)
        self.assertIn("服务不可用", message)
        self.assertNotIn("TAIL_MUST_NOT_LEAK", message)
        self.assertLess(len(message), 800)

    def test_push_guard_adopts_newer_remote_snapshot_and_immutable_file(self) -> None:
        remote = snapshot_fixture(generated_at="2026-08-21T15:08:00+08:00")
        remote["snapshot_key"] = "2026-08-22_2026-08-21_150800.json"
        requested_urls: list[str] = []

        def fetcher(url: str) -> dict:
            requested_urls.append(url)
            return remote

        with tempfile.TemporaryDirectory() as temporary:
            latest_path = pathlib.Path(temporary) / "data" / "picks" / "latest.json"
            latest_path.parent.mkdir(parents=True)
            latest_path.write_text(json.dumps(self.local), encoding="utf-8")
            result = self.module.adopt_newer_remote_snapshot(
                latest_path,
                base_url="https://selector.example.test",
                fetcher=fetcher,
            )
            self.assertTrue(result["adopted"])
            self.assertEqual(
                requested_urls,
                ["https://selector.example.test/data/picks/latest.json"],
            )
            self.assertEqual(json.loads(latest_path.read_text()), remote)
            immutable = latest_path.parent / remote["snapshot_key"]
            self.assertEqual(json.loads(immutable.read_text()), remote)

    def test_push_guard_preserves_same_timestamp_public_enrichment(self) -> None:
        remote = snapshot_fixture()
        remote["shadow_outcome"] = {
            "schema_version": "shadow-outcome-v1",
            "status": "SETTLED",
        }
        with tempfile.TemporaryDirectory() as temporary:
            latest_path = pathlib.Path(temporary) / "data" / "picks" / "latest.json"
            latest_path.parent.mkdir(parents=True)
            latest_path.write_text(json.dumps(self.local), encoding="utf-8")
            result = self.module.adopt_newer_remote_snapshot(
                latest_path,
                base_url="https://selector.example.test",
                fetcher=lambda _url: remote,
            )
            self.assertTrue(result["adopted"])
            self.assertEqual(json.loads(latest_path.read_text()), remote)

    def test_live_verifier_rejects_realtime_claim_and_snapshot_identity_mismatch(self) -> None:
        quote = self.local["markets"]["us"]["decision"]["primary"]["realtime"]

        def fetcher(url: str) -> dict:
            parsed = urllib.parse.urlsplit(url)
            market = urllib.parse.parse_qs(parsed.query)["market"][0]
            section = self.local["markets"][market]["decision"]
            candidate = section.get("primary") or section.get("blocked_candidate")
            payload = live_payload_fixture(self.local, market, candidate["code"], candidate["realtime"])
            if market == "us":
                payload["quote_status"] = "REALTIME"
                payload["snapshot_as_of"] = "2026-08-21T14:59:00+08:00"
                payload["snapshot_key"] = "old.json"
            return payload

        errors = self.module.live_contract_errors(
            self.local,
            base_url="https://selector.example.test",
            fetcher=fetcher,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
        )
        self.assertTrue(any("quote_status" in error and "REALTIME" in error for error in errors))
        self.assertTrue(any("snapshot_as_of" in error for error in errors))
        self.assertTrue(any("snapshot_key" in error for error in errors))
        self.assertEqual(quote["price"], 10.0)

    def test_live_verifier_covers_all_normalized_candidates_and_allows_empty_markets(self) -> None:
        local = snapshot_fixture()
        local["markets"]["a_share"] = {"decision": {"watchlist": []}}
        hk_primary = {"code": "700.HK", "realtime": realtime_fixture(price=380.0)}
        hk_watch = {"code": "0005.HK", "realtime": realtime_fixture(price=80.0)}
        local["markets"]["hk"] = {
            "decision": {
                "primary": hk_primary,
                "watchlist": [hk_primary, hk_watch],
            }
        }
        local["markets"]["us"] = {"decision": {"watchlist": []}}
        local["global_decision"]["research_priority"] = {
            "market": "us",
            "code": "msft",
            "realtime": realtime_fixture(price=500.0),
        }
        expected = {
            ("hk", "0700.HK"): hk_primary["realtime"],
            ("hk", "0005.HK"): hk_watch["realtime"],
            ("us", "MSFT"): local["global_decision"]["research_priority"]["realtime"],
        }
        calls: list[tuple[str, str]] = []

        def fetcher(url: str) -> dict:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            key = (query["market"][0], query["code"][0])
            calls.append(key)
            return live_payload_fixture(local, key[0], key[1], expected[key])

        errors = self.module.live_contract_errors(
            local,
            base_url="https://selector.example.test",
            fetcher=fetcher,
            source_snapshot_sha256=source_snapshot_fixture(local)[0],
            source_snapshot_byte_size=source_snapshot_fixture(local)[1],
        )
        self.assertEqual(errors, [])
        self.assertEqual(calls, [("hk", "0700.HK"), ("hk", "0005.HK"), ("us", "MSFT")])

    def test_live_verifier_includes_secondary_production_qualified_candidate(self) -> None:
        local = snapshot_fixture()
        local["markets"] = {
            market: {"decision": {"watchlist": []}}
            for market in ("a_share", "hk", "us")
        }
        local["global_decision"].pop("primary", None)
        local["global_decision"].pop("research_priority", None)
        primary = {
            "market": "us",
            "code": "VZ",
            "candidate_snapshot": {
                "code": "VZ",
                "realtime": realtime_fixture(price=50.0),
            },
        }
        secondary = {
            "market": "hk",
            "code": "1919.HK",
            "candidate_snapshot": {
                "code": "1919.HK",
                "realtime": realtime_fixture(price=13.0),
            },
        }
        local["production_decision"] = {
            "action": "QUALIFIED_PICK",
            "primary": primary,
            "qualified_candidates": [primary, secondary],
        }
        source_sha256, source_byte_size = source_snapshot_fixture(local)
        expected = {
            ("hk", "1919.HK"): secondary["candidate_snapshot"]["realtime"],
            ("us", "VZ"): primary["candidate_snapshot"]["realtime"],
        }
        calls: list[tuple[str, str]] = []

        def fetcher(url: str) -> dict:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            key = (query["market"][0], query["code"][0])
            calls.append(key)
            return live_payload_fixture(local, key[0], key[1], expected[key])

        errors = self.module.live_contract_errors(
            local,
            base_url="https://selector.example.test",
            fetcher=fetcher,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
        )
        self.assertEqual(errors, [])
        self.assertEqual(calls, [("hk", "1919.HK"), ("us", "VZ")])

    def test_live_verifier_requires_live_index_contract_and_source_identity(self) -> None:
        source_sha256, source_byte_size = source_snapshot_fixture(self.local)

        def fetcher(url: str) -> dict:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            market = query["market"][0]
            decision = self.local["markets"][market]["decision"]
            candidate = decision.get("primary") or decision.get("blocked_candidate")
            payload = live_payload_fixture(
                self.local,
                market,
                candidate["code"],
                candidate["realtime"],
            )
            if market == "us":
                payload["source_index_contract_version"] = "legacy-live-index-v0"
                payload["source_snapshot_sha256"] = "0" * 64
                payload["source_snapshot_byte_size"] = source_byte_size + 1
            return payload

        errors = self.module.live_contract_errors(
            self.local,
            base_url="https://selector.example.test",
            fetcher=fetcher,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
        )
        self.assertTrue(any("source_index_contract_version" in error for error in errors))
        self.assertTrue(any("source_snapshot_sha256" in error for error in errors))
        self.assertTrue(any("source_snapshot_byte_size" in error for error in errors))

    def test_live_verifier_rejects_candidate_without_complete_realtime_quote(self) -> None:
        local = snapshot_fixture()
        local["markets"]["a_share"] = {"decision": {"watchlist": []}}
        local["markets"]["hk"] = {"decision": {"watchlist": []}}
        local["markets"]["us"] = {
            "decision": {"primary": {"code": "AAPL", "entry_price": 210}}
        }
        calls: list[str] = []
        errors = self.module.live_contract_errors(
            local,
            base_url="https://selector.example.test",
            fetcher=lambda url: calls.append(url) or {},
            source_snapshot_sha256=source_snapshot_fixture(local)[0],
            source_snapshot_byte_size=source_snapshot_fixture(local)[1],
        )
        self.assertTrue(any("realtime" in error for error in errors))
        self.assertEqual(calls, [])

    def test_ui_api_contract_accepts_exact_identity_and_rejects_cross_snapshot_mix(self) -> None:
        api, _static = ui_delivery_fixtures(self.local)
        self.assertEqual(
            self.module.ui_api_contract_errors(
                self.local,
                api,
                source_snapshot_sha256=self.source_sha256,
                source_snapshot_byte_size=self.source_byte_size,
            ),
            [],
        )

        mismatched = json.loads(json.dumps(api))
        mismatched["candidates"]["source_snapshot"]["sha256"] = "0" * 64
        mismatched["events"]["generated_at"] = "2026-08-21T14:58:00+08:00"
        errors = self.module.ui_api_contract_errors(
            self.local,
            mismatched,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
        )
        self.assertTrue(any("ui_api.candidates.source_snapshot.sha256" in error for error in errors))
        self.assertTrue(any("ui_api.events.generated_at" in error for error in errors))

    def test_ui_api_stale_snapshot_fails_closed_but_preserves_historical_count(self) -> None:
        local = snapshot_fixture()
        local["production_decision"] = {
            "action": "QUALIFIED_PICK",
            "qualified_candidate_count": 2,
        }
        api, _static = ui_delivery_fixtures(
            local,
            current_allowed=False,
            freshness_state="updating",
        )
        source_sha256, source_byte_size = source_snapshot_fixture(local)
        self.assertEqual(
            self.module.ui_api_contract_errors(
                local,
                api,
                source_snapshot_sha256=source_sha256,
                source_snapshot_byte_size=source_byte_size,
            ),
            [],
        )
        for payload in api.values():
            self.assertFalse(payload["snapshot_use"]["current_decision_allowed"])
            self.assertEqual(
                payload["snapshot_use"]["blocker_codes"],
                ["SNAPSHOT_NOT_FRESH"],
            )
            self.assertEqual(payload["effective_decisions"]["current_qualified_candidate_count"], 0)
            self.assertEqual(payload["effective_decisions"]["historical_qualified_candidate_count"], 2)

        forged = json.loads(json.dumps(api))
        forged["events"]["effective_decisions"]["current_qualified_candidate_count"] = 2
        errors = self.module.ui_api_contract_errors(
            local,
            forged,
            source_snapshot_sha256=source_sha256,
            source_snapshot_byte_size=source_byte_size,
        )
        self.assertTrue(any(
            "ui_api.events.effective_decisions.current_qualified_candidate_count" in error
            for error in errors
        ))

    def test_ui_static_asset_byte_limits_are_inclusive_and_fail_at_limit_plus_one(self) -> None:
        _api, static = ui_delivery_fixtures(self.local)
        bodies: dict[str, bytes] = {}
        for name, spec in self.module.UI_ASSET_SPECS.items():
            encoded = json.dumps(static[name], separators=(",", ":")).encode()
            limit = spec["max_bytes"]
            self.assertLess(len(encoded), limit)
            bodies[spec["static_path"]] = encoded + b" " * (limit - len(encoded))

        def response_fetcher(url: str, _follow: bool):
            return 200, {"content-type": "application/json"}, bodies[
                urllib.parse.urlsplit(url).path
            ]

        self.assertEqual(
            self.module.ui_static_asset_errors(
                "https://selector.example.test",
                response_fetcher,
                local=self.local,
                source_snapshot_sha256=self.source_sha256,
                source_snapshot_byte_size=self.source_byte_size,
            ),
            [],
        )

        bootstrap_path = self.module.UI_ASSET_SPECS["latest-summary"]["static_path"]
        bodies[bootstrap_path] += b" "
        errors = self.module.ui_static_asset_errors(
            "https://selector.example.test",
            response_fetcher,
            local=self.local,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
        )
        self.assertTrue(any("ui_static.latest-summary.byte_size exceeds" in error for error in errors))

    def test_history_observation_diagnostics_allow_untracked_but_never_authorize_production(self) -> None:
        row = {
            "snapshot_key": self.local["snapshot_key"],
            "generated_at": self.local["generated_at"],
            "target_date": self.local["target_date"],
            "signal_date": self.local["signal_date"],
            "global_decision": {"action": "NO_VALID_PICK"},
        }
        payload = {
            "ok": True,
            "meta": {
                "view": "raw",
                "raw_run_count": 1,
                "observation_performance": observation_performance_fixture(
                    status="UNSETTLED",
                    cohort_count=1,
                    prediction_count=12,
                    untracked_count=12,
                ),
            },
            "history": [row],
        }
        self.assertEqual(self.module.history_contract_errors(self.local, payload), [])

        payload["meta"]["observation_performance"]["authorizes_production"] = True
        errors = self.module.history_contract_errors(self.local, payload)
        self.assertTrue(any("authorizes_production" in error for error in errors))

    def test_full_contract_checks_immutable_history_static_https_and_live(self) -> None:
        ui_api, ui_static = ui_delivery_fixtures(self.local)
        history_row = {
            "snapshot_key": self.local["snapshot_key"],
            "generated_at": self.local["generated_at"],
            "target_date": self.local["target_date"],
            "signal_date": self.local["signal_date"],
            "global_decision": {"action": "NO_VALID_PICK"},
        }
        history = {
            "ok": True,
            "meta": {
                "view": "raw",
                "raw_run_count": 1,
                "observation_performance": observation_performance_fixture(
                    status="UNSETTLED",
                    cohort_count=1,
                    prediction_count=3,
                    untracked_count=3,
                ),
            },
            "history": [history_row],
        }
        live_mode = {"provider_class": "SCHEDULED_SNAPSHOT"}

        def json_fetcher(url: str) -> dict:
            parsed = urllib.parse.urlsplit(url)
            if parsed.path == "/api/status":
                return self.status
            if parsed.path == "/api/gate-status":
                return scheduler_gate_fixture(self.local, self.status)
            if parsed.path in {"/api/latest", "/api/pick"}:
                return self.latest
            if parsed.path == "/api/latest-summary":
                return ui_api["latest-summary"]
            if parsed.path == "/api/candidates":
                return ui_api["candidates"]
            if parsed.path == "/api/events":
                return ui_api["events"]
            if parsed.path == "/api/history":
                return history
            if parsed.path == "/api/live":
                query = urllib.parse.parse_qs(parsed.query)
                market = query["market"][0]
                decision = self.local["markets"][market]["decision"]
                candidate = decision.get("primary") or decision.get("blocked_candidate")
                payload = live_payload_fixture(
                    self.local,
                    market,
                    candidate["code"],
                    candidate["realtime"],
                )
                payload["provider_class"] = live_mode["provider_class"]
                return payload
            raise AssertionError(url)

        html_headers = {
            "content-type": "text/html; charset=utf-8",
            "strict-transport-security": "max-age=31536000; includeSubDomains",
            "x-content-type-options": "nosniff",
            "referrer-policy": "strict-origin-when-cross-origin",
            "permissions-policy": "camera=(), microphone=()",
        }

        def response_fetcher(url: str, follow: bool):
            if url.startswith("http://"):
                self.assertFalse(follow)
                return 308, {"location": "https://selector.example.test/"}, b""
            self.assertTrue(follow)
            path = urllib.parse.urlsplit(url).path
            by_path = {
                "/data/picks/ui-bootstrap.json": ui_static["latest-summary"],
                "/data/picks/ui-candidates.json": ui_static["candidates"],
                "/data/picks/ui-events.json": ui_static["events"],
            }
            if path in by_path:
                return 200, {"content-type": "application/json"}, json.dumps(
                    by_path[path], separators=(",", ":")
                ).encode()
            body = b'<main id="mainContent"><button id="tab-history"></button><script src="/static/app.js"></script>'
            return 200, html_headers, body

        latest, errors = self.module.full_deployment_errors(
            self.local,
            base_url="https://selector.example.test",
            json_fetcher=json_fetcher,
            response_fetcher=response_fetcher,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
        )
        self.assertEqual(latest["snapshot_key"], self.local["snapshot_key"])
        self.assertEqual(errors, [])

        live_mode["provider_class"] = "PUBLIC_BEST_EFFORT"
        _latest, mode_errors = self.module.full_deployment_errors(
            self.local,
            base_url="https://selector.example.test",
            json_fetcher=json_fetcher,
            response_fetcher=response_fetcher,
            source_snapshot_sha256=self.source_sha256,
            source_snapshot_byte_size=self.source_byte_size,
        )
        self.assertTrue(any("provider_class" in error for error in mode_errors))


if __name__ == "__main__":
    unittest.main()
