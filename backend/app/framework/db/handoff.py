"""Consume one live supervisor exchange. Neither the socket name nor an environment flag grants access."""
import json
import os
import socket
import struct
import sys

from ..config.settings import PROJECT, TEMPLATE_VERSION
from ..config.startup import Blocked, database_mode
from .target import read_target


def exchange(phase, selected, result=None):
    try:
        path = os.environ.pop("AGENT_STARTUP_SOCKET")
        target = read_target(selected)
        if (sys.platform != "linux" or os.geteuid() == 0 or os.environ["APP_ENV"] != "production"
                or database_mode() != "auto" or not target):
            raise ValueError()
        if phase != "check" and (
                not result.database_id or result.state not in {"migrated", "validated"}
                or result.database_id != target.get("database_id")
                or result.current != {name: plan.head for name, plan in selected.items()}):
            raise ValueError()
        scope = dict(service="agent", environment="production", project=target["project_id"],
                     version=PROJECT["version"], name=PROJECT["name"], template=TEMPLATE_VERSION,
                     database=target["database_name"], instance=target["instance_id"],
                     database_id=target.get("database_id"), heads={k: p.head for k, p in selected.items()})
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(10)
            channel.connect(path)
            pid, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != 0 or pid not in {0, os.getppid()}:
                raise ValueError()
            with channel.makefile("rb") as stream:
                challenge = stream.readline(66).strip().decode("ascii")
                if len(challenge) != 64 or len(bytes.fromhex(challenge)) != 32:
                    raise ValueError()
                message = dict(phase=phase, challenge=challenge, scope=scope)
                channel.sendall(json.dumps(message).encode() + b"\n")
                if stream.readline(32) != b"accepted\n":
                    raise ValueError()
    except Exception:
        raise Blocked("DATABASE_MIGRATION_MODE", "生产自动迁移需要本次隔离交接",
                      "使用托管启动器，或独立迁移后选择 validate", code="permission") from None
