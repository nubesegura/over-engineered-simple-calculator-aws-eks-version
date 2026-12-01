"""The event contract between the notifications ConfigMap and the EventBridge rule of the Argo CD stack.

One place for the literals: `scripts/tests/test_templates_argocd.py` checks the rule against them and
`gitops/tests/test_notifications.py` checks the ConfigMap against them, so a change on one side fails CI.
"""

from __future__ import annotations

EVENT_SOURCE = "oecalc.eks.argocd"
EVENT_DETAIL_TYPE = "Argo CD Application Notification"
# Fields of the event detail that the rule reads (input paths `$.detail.<field>`)
DETAIL_FIELDS = ("application", "state")
