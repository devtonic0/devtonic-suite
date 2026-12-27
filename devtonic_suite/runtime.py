"""Read only opt-in, public launch hints. Never load a profile to inspect it."""
import importlib.util
import os
import re

from .project import ProjectError, check_private_text


# Keep incomplete IDs editable (e.g. the slash while typing org/model).
_KEY_PREFIX = re.compile(r'(?:^|[/:])(?:sk[-_]|gh[pousr]_|github_pat_|hf_|xox[baprs]-|AIza|AKIA|eyJ)', re.I)


def id_text(value):
    if (len(value) > 192 or not re.fullmatch(r'[a-zA-Z0-9._+:/-]*', value)
            or '//' in value or _KEY_PREFIX.search(value)):
        return False
    try:
        check_private_text(value)
    except ProjectError:
        return False
    return True


def valid_route(provider, model):
    return (bool(provider and model) and id_text(provider) and id_text(model)
            and '/' not in provider and all(part[0:1].isalnum() for part in model.split('/'))
            and provider[0].isalnum())


def route_defaults():
    provider = os.getenv('DEVTONIC_SUITE_PROVIDER')
    model = os.getenv('DEVTONIC_SUITE_MODEL')
    return (provider, model) if valid_route(provider, model) else ('', '')


def agent_missing():
    # Probing devtonic.session directly would import its parent on the Tk thread.
    # This is just a hint. Only the worker actually imports the adapter.
    try:
        return importlib.util.find_spec('devtonic') is None
    except (ImportError, ValueError, OSError):
        return True
