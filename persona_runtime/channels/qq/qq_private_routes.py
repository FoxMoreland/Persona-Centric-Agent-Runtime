"""Keep registered ordinary QQ windows separate from the owner window."""
import json
from pathlib import Path

from persona_runtime.foundation.config import ConfigStore
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.channels.qq.qq_native_reply import full_local_audience


class OrdinaryPrivateRoute:
    def __init__(self, home, instance, bot, peer, manifest, manifest_bytes):
        self.paths = RuntimePaths.from_environment(Path(home))
        self.config = ConfigStore(self.paths)
        self.instance, self.bot, self.peer = instance, bot, peer
        self.manifest, self.manifest_bytes = manifest, manifest_bytes
        self.registration = self.paths.home/'private/direct-reply-06/registration.json'
        self.registered_bytes = self.registration.read_bytes()
        cfg = self.configuration()
        from persona_runtime.ordinary_providers import registered
        provider = registered(self.config)
        if (provider is None or provider.audience!='general'
                or provider.bundle['scope']['personas']!=[cfg['runtime']['qq_persona_id']]):
            raise RuntimeErrorBase('qq_ordinary_route_scope_invalid')

    def configuration(self):
        cfg = self.config.load()
        pid = cfg['runtime']['qq_persona_id']
        if (cfg.get('qq_backend')!='snowluma' or (cfg['instance_id'],cfg['bot_qq'],cfg['owner_qq'])!=(
                self.instance,self.bot,self.peer) or not cfg['runtime']['components']['napcat']
                or self.manifest.read_bytes()!=self.manifest_bytes
                or self.registration.read_bytes()!=self.registered_bytes
                or full_local_audience(self.paths,cfg,pid)!='general'):
            raise RuntimeErrorBase('qq_ordinary_route_scope_invalid')
        return cfg


def ordinary_routes(paths, cfg):
    marker = paths.home/'private/qq-ordinary-routes.json'
    if not marker.is_file():
        return []
    raw = marker.read_bytes()
    doc = json.loads(raw)
    if (cfg.get('qq_backend')!='snowluma' or not cfg['bot_qq'] or not cfg['owner_qq']
            or doc.get('instance')!=cfg['instance_id'] or doc.get('bot')!=cfg['bot_qq']):
        raise RuntimeErrorBase('qq_ordinary_route_scope_invalid')
    routes = []
    peers = {cfg['owner_qq']}
    instances = {cfg['instance_id']}
    for entry in doc['routes']:
        if (set(entry)!={'peer','home','instance'} or entry['peer'] in peers or entry['instance'] in instances):
            raise RuntimeErrorBase('qq_ordinary_route_scope_invalid')
        route = OrdinaryPrivateRoute(entry['home'],entry['instance'],cfg['bot_qq'],entry['peer'],marker,raw)
        owner = paths.home.resolve()
        target = route.paths.home.resolve()
        if target.is_relative_to(owner) or owner.is_relative_to(target):
            raise RuntimeErrorBase('qq_ordinary_route_scope_invalid')
        routes.append(route)
        peers.add(route.peer)
        instances.add(route.instance)
    return routes
