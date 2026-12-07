"""Preflight reports the authorization flag without displaying source values."""
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def preflight():
    path = Path(__file__).resolve().parents[2] / 'integration/substrate_poc/verify_api_authz.py'
    spec = importlib.util.spec_from_file_location('verify_api_authz', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_flag_precedence_and_external_environment(preflight):
    container = {'args': [], 'envFrom': [{'configMapRef': {'name': 'cfg'}}]}
    assert preflight.effective(container, lambda kind, name, optional, key: {key: 'true'}) == 'enabled'
    container['args'] = ['--experimental-enable-authz=false']
    assert preflight.effective(container, lambda *args: {'ATE_API_EXPERIMENTAL_ENABLE_AUTHZ': 'true'}) == 'disabled'


def test_prefixed_environment_is_resolved(preflight):
    container = {'envFrom': [{'prefix': 'ATE_API_', 'secretRef': {'name': 'cfg'}}]}
    assert preflight.effective(container, lambda kind, name, optional, key: {key: 'true'}) == 'enabled'


def test_missing_inaccessible_or_referenced_value_fails_closed(preflight):
    container = {'env': [{'name': 'ATE_API_EXPERIMENTAL_ENABLE_AUTHZ', 'valueFrom': {'secretKeyRef': {'name': 'x', 'key': 'y'}}}]}
    assert preflight.effective(container, lambda *args: None) == 'unknown'
    assert preflight.effective({'envFrom': [{'secretRef': {'name': 'x'}}]}, lambda *args: None) == 'unknown'
    assert preflight.effective({}, lambda *args: {}) == 'unknown'
