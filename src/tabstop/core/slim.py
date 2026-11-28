"""`dataclass`, `field` and `replace` for the modules a hook imports, without `dataclasses`, which
pulls in `inspect` and `ast` (about 10 ms of every hook start).

Only what those modules use is here: frozen or plain classes, equality, repr, field defaults and
factories, and the `compare` and `repr` field flags. A frozen class gets a hash of its compared
fields, a plain one none, as the standard library does. Classes keep `__dataclass_fields__`, so code
that looks fields up by name keeps working. Anything else fails loudly when the class is defined:
`dataclass` and `field` accept no other options (kw_only, slots, order, init=False, ... raise
TypeError), and `__post_init__`, `ClassVar`, `InitVar`, `KW_ONLY` and a non-default field after a
default one raise TypeError.
"""

_MISSING = object()


class FrozenInstanceError(AttributeError):
    pass


class Field:
    __slots__ = ("compare", "default", "default_factory", "name", "repr")

    def __init__(self, default, default_factory, compare, repr):
        self.name, self.default, self.default_factory, self.compare, self.repr = (
            "",
            default,
            default_factory,
            compare,
            repr,
        )


def _field(*, default=_MISSING, default_factory=_MISSING, compare=True, repr=True) -> Field:
    return Field(default, default_factory, compare, repr)


def _collect_fields(cls) -> dict[str, Field]:
    fields: dict[str, Field] = {}
    for base in reversed(cls.__mro__[1:]):
        fields.update(getattr(base, "__dataclass_fields__", {}))
    # `inspect` is exactly what this module avoids importing.
    annotations = cls.__dict__.get("__annotations__")  # noqa: RUF063
    if annotations is None:  # Python 3.14 builds a class's annotations lazily (PEP 649)
        annotations = _lazy_annotations(cls)
    for name, shown in annotations.items():
        if "ClassVar" in str(shown) or "InitVar" in str(shown) or "KW_ONLY" in str(shown):
            raise TypeError(
                f"core.slim does not support {shown} ({cls.__qualname__}.{name}). "
                "Use the standard dataclasses"
            )
        value = cls.__dict__.get(name, _MISSING)
        one = value if isinstance(value, Field) else Field(value, _MISSING, True, True)
        one.name = name
        fields[name] = one
        if one.default is not _MISSING:
            setattr(cls, name, one.default)
        elif name in cls.__dict__:
            delattr(cls, name)  # a field with a factory has no class default
    return fields


def _lazy_annotations(cls) -> dict:
    """A class's own annotations where Python no longer keeps them in its namespace. The class's
    own annotate function is asked first, because annotationlib imports ast, which a hook must not
    load. A name that is not defined yet falls back to annotationlib's forward references."""
    annotate = getattr(cls, "__annotate__", None)
    if annotate is None:  # before 3.14 the namespace always holds them, so there are none
        return {}
    try:
        return annotate(1)  # annotationlib.Format.VALUE
    except NameError:
        import annotationlib  # type: ignore[import-not-found]  # Python 3.14 and later

        return annotationlib.get_annotations(cls, format=annotationlib.Format.FORWARDREF)


def _check_order(cls, fields: dict[str, Field]) -> None:
    seen_default = False
    for one in fields.values():
        has_default = one.default is not _MISSING or one.default_factory is not _MISSING
        if seen_default and not has_default:
            raise TypeError(
                f"non-default argument {one.name!r} follows default argument ({cls.__qualname__})"
            )
        seen_default = seen_default or has_default


def _namespace(fields: dict[str, Field]) -> dict:
    spaced = {
        f"_default_{name}": one.default
        for name, one in fields.items()
        if one.default is not _MISSING
    }
    spaced.update(
        {
            f"_factory_{name}": one.default_factory
            for name, one in fields.items()
            if one.default_factory is not _MISSING
        }
    )
    spaced["_MISSING"] = _MISSING
    spaced["_Frozen"] = FrozenInstanceError
    return spaced


def _init_source(fields: dict[str, Field], frozen: bool) -> list[str]:
    arguments, body = [], []
    for name, one in fields.items():
        if one.default is not _MISSING:
            arguments.append(f"{name}=_default_{name}")
        elif one.default_factory is not _MISSING:
            arguments.append(f"{name}=_MISSING")
            body.append(f"    if {name} is _MISSING: {name} = _factory_{name}()")
        else:
            arguments.append(name)
        body.append(
            f"    object.__setattr__(self, {name!r}, {name})"
            if frozen
            else f"    self.{name} = {name}"
        )
    return [f"def __init__(self{''.join(', ' + a for a in arguments)}):", *(body or ["    pass"])]


def _methods_source(cls, fields: dict[str, Field], frozen: bool) -> list[str]:
    compared = "(" + "".join(f"self.{n}, " for n, one in fields.items() if one.compare) + ")"
    other_compared = compared.replace("self.", "other.")
    shown = ", ".join(f"{n}={{self.{n}!r}}" for n, one in fields.items() if one.repr)
    source = [
        *_init_source(fields, frozen),
        "def __repr__(self):",
        f"    return f'{cls.__qualname__}({shown})'",
        "def __eq__(self, other):",
        f"    if other.__class__ is self.__class__: return {compared} == {other_compared}",
        "    return NotImplemented",
    ]
    if frozen:
        source += [
            "def __setattr__(self, name, value):",
            "    raise _Frozen(f'cannot assign to field {name!r}')",
            "def __delattr__(self, name):",
            "    raise _Frozen(f'cannot delete field {name!r}')",
            "def __hash__(self):",
            f"    return hash({compared})",
        ]
    return source


def _dataclass(cls=None, *, frozen: bool = False):
    def wrap(cls):
        if hasattr(cls, "__post_init__"):
            raise TypeError(
                f"core.slim does not support __post_init__ ({cls.__qualname__}). "
                "Use the standard dataclasses"
            )
        fields = _collect_fields(cls)
        _check_order(cls, fields)
        cls.__dataclass_fields__ = fields
        cls.__match_args__ = tuple(fields)  # type: ignore[misc]  # the attribute dataclasses sets
        made: dict = {}
        exec("\n".join(_methods_source(cls, fields, frozen)), _namespace(fields), made)
        for name, function in made.items():
            if name not in cls.__dict__:
                function.__qualname__ = f"{cls.__qualname__}.{name}"
                setattr(cls, name, function)
        if not frozen and "__hash__" not in cls.__dict__:
            cls.__hash__ = None
        return cls

    return wrap if cls is None else wrap(cls)


def _replace(item, **changes):
    values = {name: getattr(item, name) for name in item.__dataclass_fields__}
    values.update(changes)
    return item.__class__(**values)


# A bare name mypy reads as true, so it sees the standard library's signatures; at run time the
# slim versions are bound and `dataclasses` is never imported.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from dataclasses import dataclass, field, replace
else:
    dataclass, field, replace = _dataclass, _field, _replace
