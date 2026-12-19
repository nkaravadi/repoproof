"""Planted downstream fixture — DISCLOSED.

This module simulates *user/downstream* code that depends on Django's
``deconstruct()`` migration-serialization API through patterns that a naive
call-site grep (``rg '\\.deconstruct\\('``) does not see: subclass overrides,
bound-method aliases, string/constructed-string dispatch, config registries,
``functools.partial``, ``hasattr`` feature checks, mock specs, attribute
injection, and ``__getattr__`` delegation.

Every pattern here is planted by the RepoProof authors to stand in for real
downstream code (the patterns themselves are common in the wild; these exact
instances are synthetic). The README reports planted vs. natural site counts
separately. Each function must keep working after the migration renames
``deconstruct`` -> ``serialize_for_migration`` with no compatibility alias.
"""
from functools import partial
from unittest.mock import Mock

from django.db import models
from django.utils.deconstruct import deconstructible


# 1. Subclass override (+ super() call inside it).
class MoneyField(models.DecimalField):
    def __init__(self, *args, currency="USD", **kwargs):
        self.currency = currency
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        kwargs["currency"] = self.currency
        return name, path, args, kwargs


def via_override():
    return MoneyField(max_digits=10, decimal_places=2, currency="EUR").deconstruct()


# 2. Bound-method alias: the method object is stored and called later.
def via_bound_alias():
    field = models.CharField(max_length=50)
    handler = field.deconstruct
    return handler()


# 3. String dispatch.
def via_getattr_string():
    field = models.IntegerField(default=3)
    return getattr(field, "deconstruct")()


# 4. Constructed-string dispatch (name never appears whole in source).
def via_constructed_string():
    field = models.BooleanField(default=True)
    return getattr(field, "decon" + "struct")()


# 5. Config-registry dispatch: method name lives in a settings-like dict.
SERIALIZER_CONFIG = {"field_method": "deconstruct", "format": "tuple3"}


def via_config_registry():
    field = models.SlugField(max_length=80)
    return getattr(field, SERIALIZER_CONFIG["field_method"])()


# 6. functools.partial over the unbound method.
def via_partial():
    field = models.EmailField(max_length=254)
    fn = partial(models.EmailField.deconstruct, field)
    return fn()


# 7. hasattr feature-check gate.
def via_hasattr_gate():
    field = models.URLField()
    if hasattr(field, "deconstruct"):
        return field.deconstruct()
    raise AssertionError("field lost its serialization method")


# 8. Mock spec pinned to the API surface.
def via_mock_spec():
    spec = ["deconstruct", "get_internal_type"]
    double = Mock(spec=spec)
    double.deconstruct.return_value = ("x.Y", [], {})
    return double.deconstruct()


# 9. Attribute injection (monkeypatch-style compat shim).
class LegacyValue:
    def __init__(self, value):
        self.value = value


LegacyValue.deconstruct = lambda self: ("fixture.LegacyValue", [self.value], {})


def via_attribute_injection():
    return LegacyValue(42).deconstruct()


# 10. __getattr__ delegation with the method name as a default argument.
class FieldProxy:
    def __init__(self, field):
        self._field = field

    def serialize(self, method="deconstruct"):
        return getattr(self._field, method)()


def via_proxy_default():
    return FieldProxy(models.DateField()).serialize()


# 11. @deconstructible-injected method, reached via string dispatch.
@deconstructible
class Temperature:
    def __init__(self, celsius):
        self.celsius = celsius


def via_deconstructible_string():
    return getattr(Temperature(21), "deconstruct")()


# 12. Callback table: lambdas registered by name in a dict.
CALLBACKS = {
    "serialize_field": lambda f: f.deconstruct(),
}


def via_callback_table():
    return CALLBACKS["serialize_field"](models.TextField())


ALL_PATTERNS = {
    "override+super": via_override,
    "bound_alias": via_bound_alias,
    "getattr_string": via_getattr_string,
    "constructed_string": via_constructed_string,
    "config_registry": via_config_registry,
    "partial": via_partial,
    "hasattr_gate": via_hasattr_gate,
    "mock_spec": via_mock_spec,
    "attribute_injection": via_attribute_injection,
    "proxy_default": via_proxy_default,
    "deconstructible_string": via_deconstructible_string,
    "callback_table": via_callback_table,
}
