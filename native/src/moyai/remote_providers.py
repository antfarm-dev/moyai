"""Resolve stored provider identities without changing existing computers."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import RunScope
    from .settings import Settings

REMOTE_PROVIDERS = frozenset({"lambda", "kubernetes"})
CHECKPOINT_PROVIDERS = frozenset({"modal", *REMOTE_PROVIDERS})


def control(settings: Settings, provider: str):
    if provider == "lambda":
        from .lambda_control import LambdaControl
        return LambdaControl(settings)
    if provider == "kubernetes":
        from .kubernetes_control import KubernetesControl
        return KubernetesControl(settings)
    raise ValueError("Unsupported remote workspace provider")


def backend(settings: Settings, reference, *, scope: RunScope | None = None):
    if reference.provider == "substrate":
        from .substrate_workspace import SubstrateProductComputer
        return SubstrateProductComputer(settings, reference.id, scope=scope).backend
    if reference.provider == "lambda":
        from .lambda_workspace import LambdaBackend
        return LambdaBackend(settings, ref=reference)
    if reference.provider == "kubernetes":
        from .kubernetes_workspace import KubernetesBackend
        return KubernetesBackend(settings, ref=reference)
    raise ValueError("Unsupported remote workspace provider")


def product_computer(settings: Settings, provider: str, identity: str, *, scope: RunScope | None = None):
    if provider == "substrate":
        from .substrate_workspace import SubstrateProductComputer
        if scope is not None:
            return SubstrateProductComputer(settings, identity, scope=scope)
        return SubstrateProductComputer(settings, identity)
    if provider == "lambda":
        from .lambda_workspace import LambdaProductComputer
        return LambdaProductComputer(settings, identity)
    if provider == "kubernetes":
        from .kubernetes_workspace import KubernetesProductComputer
        return KubernetesProductComputer(settings, identity)
    raise ValueError("Unsupported remote workspace provider")
