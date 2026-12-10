"""Services the router offers on behalf of its nodes (ADR-0184): which node serves, and whether any can.

A node offers a service through a tunnel route that declares it (agent tunnel.routes[].service: {kind, compat}); the agent
reports the route's health and the declaration in every heartbeat (poll.route_health). The router never wakes a node
for a service request: a sleeping node is unusable, and the client's own fallback is faster than any wake-up. Whether a
service is available is published as a fact (admin state, /metrics, the Home Assistant entity "<name> available"), so a
client chooses its fallback before it asks, not after a timeout."""
import time

from . import state

REASONS = ("disabled_node", "node_offline", "tunnel_down", "route_down", "service_undeclared", "kind_mismatch",
           "compat_differs", "gpu_busy")


def node_block(node, svc, now, compat=None):
    """Why this node cannot serve `svc` right now, or "" if it can. `compat`: only a node with this value counts (failover
    within a session, ADR-0185); None = any value."""
    if node is None:
        return "disabled_node"          # not configured, not released or locked
    if not node.gpu_known(now):
        return "node_offline"           # no fresh heartbeat: asleep, off or the agent is gone
    if node.tunnel is None:
        return "tunnel_down"
    route = node.routes.get(svc.route)
    if route is None or not route["up"]:
        return "route_down"             # also the engine's child is stopped: its health check fails
    offered = route.get("service")
    if offered is None:
        return "service_undeclared"     # an older agent or a plain route: not offered as a service
    if offered["kind"] != svc.kind:
        return "kind_mismatch"
    if compat is not None and offered["compat"] != compat:
        return "compat_differs"
    if node.state == "busy" and svc.busy == "yield":
        return "gpu_busy"
    return ""


def compat_of(node, svc):
    """The compat value node reports for svc's route ("" when it declares none)."""
    offered = (node.routes.get(svc.route) or {}).get("service") or {}
    return offered.get("compat", "")


def candidates(svc, now, compat=None, exclude=()):
    """Usable nodes in the service's order; with busy: keep a free node comes before a busy one (stable otherwise)."""
    usable = [n for n in (state.NODES.get(name) for name in svc.nodes if name not in exclude)
              if not node_block(n, svc, now, compat)]
    return sorted(usable, key=lambda n: n.state == "busy")


def reason(svc, now):
    """The reason the preferred (first) node cannot serve, for logs and the refusal; "" when some node can."""
    if candidates(svc, now):
        return ""
    return node_block(state.NODES.get(svc.nodes[0]), svc, now)


def available(svc, now):
    return bool(candidates(svc, now))


def view(now=None, sessions=None):
    """Per service: availability, the node that would serve now, each node's state with its reason and compat value
    (the operator compares compat values here, ADR-0184). For /admin/state, Home Assistant and /metrics."""
    now = time.time() if now is None else now
    sessions = sessions or {}
    out = {}
    for name, svc in (state.CFG.services or {}).items():
        usable = candidates(svc, now)
        rows = []
        for node_name in svc.nodes:
            node = state.NODES.get(node_name)
            why = node_block(node, svc, now)
            rows.append({"node": node_name, "usable": not why, "reason": why,
                         "compat": compat_of(node, svc) if node is not None else ""})
        out[name] = {"kind": svc.kind, "engine": svc.engine, "listen": svc.listen, "busy": svc.busy,
                     "available": bool(usable), "serving": usable[0].name if usable else None,
                     "reason": "" if usable else (rows[0]["reason"] if rows else "disabled_node"),
                     "sessions": sessions.get(name, 0), "nodes": rows}
    return out
