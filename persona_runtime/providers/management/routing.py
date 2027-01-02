"""Network routes for one community model, independent of model selection."""

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from persona_runtime.providers import network_proxy

from .resolution import DEEPSEEK_URLS


@dataclass(frozen=True)
class Route:
    name: str
    proxy: str | None = field(default=None, repr=False)
    alternate: bool = False

    def connect_timeout(self, remaining, has_backup=False):
        # Leave time to connect through the other route or to the backup.
        slots = (2 if self.alternate else 1) + (2 if has_backup else 0)
        return min(12, remaining / slots)


def routes(plan):
    """Advance this iterator only after a known pre-dispatch connection failure."""
    base = plan["base_url"]
    if network_proxy.is_loopback(base):
        yield Route("loopback")
        return
    first_direct = (
        plan["profile"] == "simple" and plan["protocol"] == "deepseek" and base in DEEPSEEK_URLS
    )
    if first_direct:
        # Avoid even reading Windows proxy settings on a successful single-Key call.
        yield Route("direct", alternate=True)
    proxy = network_proxy.configured_proxy(urlsplit(base).scheme)
    if proxy:
        yield Route("proxy", proxy, alternate=not first_direct)
    if not first_direct:
        yield Route("direct")
