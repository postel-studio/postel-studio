"""The JSON-Schema subset the runtime actually enforces for tool input (R04 D4).

The model is shown a tool's ``input_schema``; that schema must be exactly what the runtime checks,
or the model can be offered a contract the runtime does not honour. Two consequences:

* :func:`check_schema` runs once, when the registry is built, and rejects any keyword outside
  :data:`SUPPORTED_KEYWORDS`; a descriptor cannot smuggle in a schema we would silently ignore.
* :func:`validate_arguments` implements only that subset, so its behaviour is fully described by
  the frozen list below — no third-party validator, no hidden coercion.

Pure: no IO, no import of any other tools module (it raises :class:`ToolError` from
:mod:`postel_studio.runtime.tools.types` only).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final, NoReturn, cast

from postel_studio.runtime.tools.types import ToolError

# The entire vocabulary. Adding a keyword means implementing it in `_validate` **and** in the
# descriptor table, in the same change.
SUPPORTED_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "enum",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "items",
    }
)
_JSON_TYPES: Final[frozenset[str]] = frozenset(
    {"object", "string", "integer", "number", "boolean", "array"}
)


class ToolSchemaError(ValueError):
    """A tool descriptor schema that uses an unsupported or incoherent shape (registration bug)."""


def check_schema(schema: Mapping[str, object]) -> None:
    """Reject a schema the runtime could not enforce; ``root`` must be an object schema."""
    _check_node(schema, "arguments", top=True)


def validate_arguments(schema: Mapping[str, object], arguments: Mapping[str, object]) -> None:
    """Raise :class:`ToolError` (``invalid_arguments``) when ``arguments`` violates ``schema``.

    Messages name the **field path and expected type**, never the supplied value: arguments may
    embed file contents (``fs.write``), so echoing them would spray them into transcripts/UI.
    """
    _validate(schema, arguments, "arguments")


def _check_node(schema: object, path: str, *, top: bool = False) -> None:
    if not isinstance(schema, Mapping):
        raise ToolSchemaError(f"{path}: schema node must be an object")
    unknown = sorted(set(schema) - SUPPORTED_KEYWORDS)
    if unknown:
        raise ToolSchemaError(f"{path}: unsupported schema keyword {unknown[0]!r}")
    type_name = schema.get("type")
    if not isinstance(type_name, str) or type_name not in _JSON_TYPES:
        raise ToolSchemaError(f"{path}: schema needs a supported 'type'")
    if top and type_name != "object":
        raise ToolSchemaError(f"{path}: the root schema must be an object")

    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, Mapping):
            raise ToolSchemaError(f"{path}.properties: must be an object")
        for name, child in properties.items():
            if not isinstance(name, str):
                raise ToolSchemaError(f"{path}.properties: names must be strings")
            _check_node(child, f"{path}.{name}")

    required = schema.get("required")
    if required is not None:
        if not isinstance(required, Sequence) or isinstance(required, (str, bytes)):
            raise ToolSchemaError(f"{path}.required: must be an array of strings")
        for name in required:
            if not isinstance(name, str):
                raise ToolSchemaError(f"{path}.required: entries must be strings")
            if not isinstance(properties, Mapping) or name not in properties:
                raise ToolSchemaError(f"{path}.required: {name!r} is not declared in properties")

    additional = schema.get("additionalProperties")
    if additional is not None and not isinstance(additional, bool):
        raise ToolSchemaError(f"{path}.additionalProperties: must be a boolean")

    enum = schema.get("enum")
    if enum is not None and (
        not isinstance(enum, Sequence) or isinstance(enum, (str, bytes)) or not enum
    ):
        raise ToolSchemaError(f"{path}.enum: must be a non-empty array")

    for keyword in ("minLength", "maxLength"):
        value = schema.get(keyword)
        if value is not None and not _is_positive_int(value):
            raise ToolSchemaError(f"{path}.{keyword}: must be a non-negative integer")
    for keyword in ("minimum", "maximum"):
        value = schema.get(keyword)
        if value is not None and not _is_number(value):
            raise ToolSchemaError(f"{path}.{keyword}: must be a number")

    items = schema.get("items")
    if items is not None:
        if type_name != "array":
            raise ToolSchemaError(f"{path}.items: only valid for an array schema")
        _check_node(items, f"{path}[]")


def _validate(schema: Mapping[str, object], value: object, path: str) -> None:
    type_name = cast(str, schema["type"])
    if type_name == "object":
        _validate_object(schema, value, path)
    elif type_name == "string":
        _validate_string(schema, value, path)
    elif type_name == "integer":
        if not _is_integer(value):
            _violation(path, "integer")
        _validate_bounds(schema, cast(float, value), path)
    elif type_name == "number":
        if not _is_number(value):
            _violation(path, "number")
        _validate_bounds(schema, cast(float, value), path)
    elif type_name == "boolean":
        if not isinstance(value, bool):
            _violation(path, "boolean")
    elif type_name == "array":
        _validate_array(schema, value, path)
    enum = schema.get("enum")
    if enum is not None and not _in_enum(value, cast(Sequence[object], enum)):
        raise ToolError("invalid_arguments", f"{path}: value is not one of the allowed choices")


def _validate_object(schema: Mapping[str, object], value: object, path: str) -> None:
    if not isinstance(value, Mapping):
        _violation(path, "object")
    properties_value = schema.get("properties")
    properties: Mapping[str, object] = (
        cast("Mapping[str, object]", properties_value)
        if isinstance(properties_value, Mapping)
        else {}
    )
    required = cast("Sequence[str]", schema.get("required") or ())
    for name in required:
        if name not in value:
            raise ToolError("invalid_arguments", f"{path}.{name}: required argument is missing")
    if schema.get("additionalProperties") is False:
        for name in value:
            if name not in properties:
                raise ToolError("invalid_arguments", f"{path}.{name}: unknown argument")
    for name, child in properties.items():
        if name in value:
            _validate(cast("Mapping[str, object]", child), value[name], f"{path}.{name}")


def _validate_string(schema: Mapping[str, object], value: object, path: str) -> None:
    if not isinstance(value, str):
        _violation(path, "string")
    minimum = schema.get("minLength")
    if isinstance(minimum, int) and len(value) < minimum:
        raise ToolError("invalid_arguments", f"{path}: shorter than the minimum length")
    maximum = schema.get("maxLength")
    if isinstance(maximum, int) and len(value) > maximum:
        raise ToolError("invalid_arguments", f"{path}: longer than the maximum length")


def _validate_bounds(schema: Mapping[str, object], value: float, path: str) -> None:
    minimum = schema.get("minimum")
    if _is_number(minimum) and value < cast(float, minimum):
        raise ToolError("invalid_arguments", f"{path}: below the minimum")
    maximum = schema.get("maximum")
    if _is_number(maximum) and value > cast(float, maximum):
        raise ToolError("invalid_arguments", f"{path}: above the maximum")


def _validate_array(schema: Mapping[str, object], value: object, path: str) -> None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        _violation(path, "array")
    items = schema.get("items")
    if items is None:
        return
    child = cast("Mapping[str, object]", items)
    for index, item in enumerate(value):
        _validate(child, item, f"{path}[{index}]")


def _violation(path: str, expected: str) -> NoReturn:
    raise ToolError("invalid_arguments", f"{path}: expected {expected}")


def _in_enum(value: object, enum: Sequence[object]) -> bool:
    return any(value == candidate for candidate in enum)


def _is_integer(value: object) -> bool:
    # bool is an int subclass in Python; JSON `true` must not pass an integer check.
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


__all__ = ["SUPPORTED_KEYWORDS", "ToolSchemaError", "check_schema", "validate_arguments"]
