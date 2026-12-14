"""Runtime settings of the library, changed with set_param_lib().

The values are global to the process: they apply to every connected Dwarf.
They are not saved, and take effect without reconnecting.
"""

# name: (default, lowest accepted value, is the lowest value itself accepted)
_PARAMS = {
    # pause before each command is sent (a motor stop is never delayed)
    "send_delay": (0.250, 0, True),
    # how long a command waits for the result of the Dwarf
    "command_timeout": (150, 0, False),
    # delay between two pings; the connection is dropped after 3 missed delays
    "ping_interval": (10, 0, False),
    # the connection is closed after this time with no command; 0 = never
    # (default: timeout_cmd of the configuration, else 900)
    "inactivity_timeout": (900, 0, True),
}

_overrides = {}


def _check_name(param_name):
    if param_name not in _PARAMS:
        raise ValueError(f"Unknown parameter '{param_name}', expected one of: {', '.join(_PARAMS)}")


def set_param_lib(param_name, param_value=None):
    """Set a library setting (times in seconds). None restores the default."""
    _check_name(param_name)
    if param_value is None:
        _overrides.pop(param_name, None)
        return

    _, lowest, inclusive = _PARAMS[param_name]
    valid = (
        isinstance(param_value, (int, float))
        and not isinstance(param_value, bool)
        and (param_value >= lowest if inclusive else param_value > lowest)
    )
    if not valid:
        sign = ">=" if inclusive else ">"
        raise ValueError(f"'{param_name}' must be a number {sign} {lowest}, not {param_value!r}")
    _overrides[param_name] = param_value


def get_param_lib(param_name):
    """Value set by set_param_lib(), else the library default."""
    _check_name(param_name)
    return _overrides.get(param_name, _PARAMS[param_name][0])


def get_override(param_name, fallback):
    """Value set by set_param_lib(), else `fallback`."""
    return _overrides.get(param_name, fallback)
