"""Whether a TCP port is free on this machine.

In ``core/`` because two domains ask: deployments placing a model on the
coordinator (models/deploy/manager.py) and apps claiming their fixed web port
(serving/apps/manager.py). Standard library only.
"""

from __future__ import annotations

import socket


def port_is_free(port: int) -> bool:
    """Nothing is listening on this port HERE, on this machine.

    Bind rather than connect: a listener on 127.0.0.1 and one on a LAN address
    are both in the way, and only a bind on 0.0.0.0 sees both. SO_REUSEADDR so
    a socket in TIME_WAIT -- the remains of a deployment we already stopped --
    does not read as occupied.

    Local, and that is the honest limit of it: a plan places on a node that is
    usually not this one, and nothing here can see that machine's ports. It
    closes the case that actually happened -- the coordinator handing out 8100
    while a llama-server on the coordinator already held it -- and leaves the
    rest to the identity probe, which catches a stranger wherever it runs.

    Injectable (`Drate_infrince.host.free_port(is_free=)`, `AppManager(port_free=)`)
    for the same reason a clock is: a test that asks the real machine which
    ports are taken depends on what else is running on the developer's box.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True
