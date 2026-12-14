"""The typing of a form value. The type of each param comes from the catalog of the version
row; the observer holds no name and no type of its own."""

from telos_experiments.catalog import CatalogFailure


def param_value(param: dict, text: str):
    """The value of one param from the text of its input. The type comes from the catalog."""
    kind = param["type"]
    text = text.strip()
    try:
        if kind == "integer":
            return int(text)
        if kind == "number":
            value = float(text)
            return int(value) if value.is_integer() and "." not in text else value
        if kind == "boolean":
            if text.lower() in ("true", "1", "yes", "on"):
                return True
            if text.lower() in ("false", "0", "no", "off", ""):
                return False
            raise ValueError(text)
    except ValueError as error:
        raise CatalogFailure(f"param {param['name']!r} needs a {kind}, not {text!r}") from error
    return text
