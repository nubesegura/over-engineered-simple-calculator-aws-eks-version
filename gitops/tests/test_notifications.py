"""Notifications ConfigMap (spec 002, I3.3): it must emit the event contract the EventBridge rule matches."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
import yaml
from event_contract import DETAIL_FIELDS, EVENT_DETAIL_TYPE, EVENT_SOURCE
from support import ACCOUNT_LIKE, GITOPS, PLACEHOLDER_ACCOUNT, manifest_files

TRIGGERS = {"on-sync-failed": "Failed", "on-health-degraded": "Degraded"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
IDENTIFIER = re.compile(
    r"arn:aws|(?<![\w-])ins-[0-9a-f]{16}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
# Both Applications have several sources: Argo CD leaves status.sync.revision empty and fills the list "revisions".
ONCE_PER = "join(app.status.sync.revisions, ',')"
FORBIDDEN = ("accounts.", "apiKey", "admin.enabled", "password")


def config_map() -> dict[str, Any]:
    (doc,) = list(yaml.safe_load_all((GITOPS / "notifications" / "argocd-notifications-cm.yaml").read_text("utf-8")))
    result: dict[str, Any] = doc
    return result


def data(key: str) -> Any:
    return yaml.safe_load(config_map()["data"][key])


def test_config_map_identity_and_label() -> None:
    doc = config_map()
    assert doc["kind"] == "ConfigMap"
    assert doc["metadata"]["name"] == "argocd-notifications-cm"
    assert doc["metadata"]["namespace"] == "argocd"
    assert doc["metadata"]["labels"] == {"app.kubernetes.io/part-of": "argocd"}


def test_service_publishes_to_the_default_bus_under_the_contract_source() -> None:
    service = data("service.eventbridge")
    assert service["eventBusName"] == "default"
    assert service["source"] == EVENT_SOURCE


@pytest.mark.parametrize("trigger, state", TRIGGERS.items())
def test_each_trigger_sends_one_template_once_per_revision(trigger: str, state: str) -> None:
    (entry,) = data(f"trigger.{trigger}")
    assert entry["oncePer"] == ONCE_PER
    assert entry["send"] == [f"oecalc-{trigger}"]
    assert entry["when"]


def once_per_key(expression: str, app: dict[str, Any]) -> str:
    """Evaluate the only expression shape used by oncePer: join(<path>, '<separator>')."""
    match = re.fullmatch(r"join\(app\.([\w.]+), '(.*)'\)", expression)
    assert match, expression
    value: Any = app
    for part in match.group(1).split("."):
        value = value.get(part, {}) if isinstance(value, dict) else {}
    return match.group(2).join(value if isinstance(value, list) else [])


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_two_failures_on_different_revisions_are_two_notifications(
    trigger: str,
) -> None:
    (entry,) = data(f"trigger.{trigger}")
    first = {"status": {"sync": {"revision": "", "revisions": ["3.6.0", "a" * 40, "a" * 40]}}}
    second = {"status": {"sync": {"revision": "", "revisions": ["3.6.0", "b" * 40, "b" * 40]}}}
    key_first = once_per_key(entry["oncePer"], first)
    key_second = once_per_key(entry["oncePer"], second)
    assert key_first and key_second and key_first != key_second
    assert once_per_key(entry["oncePer"], first) == key_first, "the same revisions notify once"


def test_once_per_does_not_use_the_empty_field_of_multi_source_applications() -> None:
    for trigger in TRIGGERS:
        (entry,) = data(f"trigger.{trigger}")
        assert "sync.revision," not in entry["oncePer"] and not entry["oncePer"].endswith("sync.revision")


def test_the_two_triggers_look_at_sync_failure_and_degraded_health() -> None:
    (sync,) = data("trigger.on-sync-failed")
    (health,) = data("trigger.on-health-degraded")
    assert "operationState.phase" in sync["when"] and "'Failed'" in sync["when"]
    assert "health.status == 'Degraded'" in health["when"]


@pytest.mark.parametrize("trigger, state", TRIGGERS.items())
def test_each_template_emits_the_event_contract(trigger: str, state: str) -> None:
    template = data(f"template.oecalc-{trigger}")
    assert set(template) == {"message", "eventbridge"}
    assert template["eventbridge"]["detailType"] == EVENT_DETAIL_TYPE
    detail = json.loads(template["eventbridge"]["detail"].replace("{{.app.metadata.name}}", "example-app"))
    assert set(detail) == set(DETAIL_FIELDS)
    assert detail["application"] == "example-app"
    assert detail["state"] == state
    assert "{{.app.metadata.name}}" in template["message"] and state in template["message"]


def test_default_triggers_are_both_triggers() -> None:
    assert sorted(data("defaultTriggers")) == sorted(TRIGGERS)


def test_every_data_key_is_known() -> None:
    expected = {"service.eventbridge", "defaultTriggers", "subscriptions"}
    expected |= {f"trigger.{t}" for t in TRIGGERS} | {f"template.oecalc-{t}" for t in TRIGGERS}
    assert set(config_map()["data"]) == expected


def test_every_application_is_subscribed_to_the_default_triggers() -> None:
    (subscription,) = data("subscriptions")
    assert subscription["recipients"] == ["eventbridge:default"]
    assert sorted(subscription["triggers"]) == sorted(TRIGGERS)


# ---------------------------------------------------------------- nothing that identifies an account or a user


def test_no_local_account_key_email_or_identifier_in_the_manifests() -> None:
    for path in manifest_files():
        text = path.read_text(encoding="utf-8")
        where = str(path.relative_to(GITOPS))
        for word in FORBIDDEN:
            assert word not in text, f"{where}: {word}"
        assert not EMAIL.search(text), where
        assert not IDENTIFIER.search(text), where
        assert all(n == PLACEHOLDER_ACCOUNT for n in ACCOUNT_LIKE.findall(text)), where
