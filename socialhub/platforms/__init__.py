from ..config import env
from .big_networks import X, Facebook, Instagram, LinkedIn
from .open_networks import Bluesky, Demo, Mastodon

REGISTRY = {c.name: c for c in (Demo, Bluesky, Mastodon, X, Facebook, Instagram, LinkedIn)}


def build(names):
    """Create adapters, failing early with a readable message."""
    adapters = {}
    for name in names:
        if name not in REGISTRY:
            raise ValueError(f"Unknown platform '{name}'. Choose from: {', '.join(REGISTRY)}")
        cls = REGISTRY[name]
        missing = [key for key in cls.required_env if not env(key)]
        if missing:
            raise ValueError(f"{name}: missing in .env: {', '.join(missing)}")
        adapters[name] = cls()
    return adapters
