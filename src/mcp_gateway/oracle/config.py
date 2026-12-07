from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

DEFAULT_CONFIG_FILE = "oracle.databases.json"


@dataclass(frozen=True)
class OracleConnectionConfig:
    """Oracle 개별 연결 설정. sid 또는 service_name 중 하나로 접속한다."""

    name: str
    host: str
    port: int
    sid: str
    service_name: str
    user: str
    password: str
    schema: str
    thick_mode: bool
    lib_dir: str

    def dsn(self) -> str:
        import oracledb

        if self.service_name:
            return oracledb.makedsn(self.host, self.port, service_name=self.service_name)
        return oracledb.makedsn(self.host, self.port, sid=self.sid)


@dataclass(frozen=True)
class OracleConfig:
    """여러 Oracle 연결을 이름으로 구분해 관리하는 설정.

    ORACLE_CONFIG_FILE(기본: oracle.databases.json)에서 읽는다.
    파일 형식 (oracle.databases.example.json 참고):
        {
          "connections": {
            "dev": {
              "host": "10.0.0.10", "port": 1521, "sid": "ORCL",
              "user": "readonly", "password": "...", "schema": "APP"
            }
          }
        }
    thin 모드는 Oracle 12.1 이상만 붙는다. 그보다 낮으면 "thick_mode": true 와
    Instant Client 경로("lib_dir")를 지정한다.
    """

    connections: dict[str, OracleConnectionConfig] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> OracleConfig:
        path = Path(os.environ.get("ORACLE_CONFIG_FILE", DEFAULT_CONFIG_FILE))
        if not path.exists():
            return cls()

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} 파싱 실패: {exc}") from exc

        connections: dict[str, OracleConnectionConfig] = {}
        for name, entry in raw.get("connections", {}).items():
            if not _NAME_RE.match(name):
                raise ValueError(
                    f"{path}: connections의 이름 '{name}'이(가) 올바르지 않습니다. "
                    "영문자로 시작하고 영문/숫자/밑줄만 사용하세요."
                )
            host = entry.get("host", "")
            sid = entry.get("sid", "")
            service_name = entry.get("service_name", "")
            user = entry.get("user", "")

            missing = []
            if not host:
                missing.append("host")
            if not sid and not service_name:
                missing.append("sid 또는 service_name")
            if not user:
                missing.append("user")
            if missing:
                raise ValueError(f"{path}: 연결 '{name}'에 필수 값 누락: {', '.join(missing)}")

            connections[name] = OracleConnectionConfig(
                name=name,
                host=host,
                port=int(entry.get("port", 1521)),
                sid=sid,
                service_name=service_name,
                user=user,
                password=entry.get("password", ""),
                schema=(entry.get("schema") or user).upper(),
                thick_mode=bool(entry.get("thick_mode", False)),
                lib_dir=entry.get("lib_dir", ""),
            )
        return cls(connections=connections)
