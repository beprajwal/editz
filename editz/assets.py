"""Runtime assets: the container build context and the example config, from a checkout or an installed wheel."""
from importlib import resources
from pathlib import Path


def bundled_dir() -> Path:
    """The assets shipped inside the wheel (editz/_assets). Missing in a bare source tree."""
    return Path(str(resources.files("editz") / "_assets"))


def bundled_container_dir() -> Path:
    return bundled_dir() / "container"


# What container/Containerfile COPYs from vendor/.
VENDOR_REQUIRED = ("mediasdk.deb", "metadatasdk", "mediasdk-dev/include")
