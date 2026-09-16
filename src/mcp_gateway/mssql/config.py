from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

DEFAULT_CONFIG_FILE = "mssql.databases.json"
DEFAULT_DRIVER = "ODBC Driver 17 for SQL Server"


@dataclass(frozen=True)
class MssqlClusterConfig:
    """여러 DB가 공유하는 접속정보(서버/포트/계정) 묶음.

    dev/qa/stage처럼 서버·계정은 같고 database명만 다른 경우,
    이 클러스터 하나에 접속정보를 몰아넣고 각 연결은 database명만 지정하면 된다.
    """

    name: str
    host: str
    port: int
    user: str
    password: str
    driver: str
    encrypt: bool
    trust_server_certificate: bool


@dataclass(frozen=True)
class MssqlConnectionConfig:
    """SQL Server 개별 연결(DB) 설정."""

    name: str
    host: str
    port: int
    database: str
    user: str
    password: str
    schema: str
    driver: str
    encrypt: bool
    trust_server_certificate: bool

    def to_odbc_string(self) -> str:
        """pyodbc.connect()에 넘길 ODBC 연결 문자열을 만든다.

        user가 비어 있으면 Windows 통합 인증(Trusted_Connection)으로 붙는다.
        """
        parts = [
            f"DRIVER={{{self.driver}}}",
            f"SERVER={self.host},{self.port}",
            f"DATABASE={self.database}",
        ]
        if self.user:
            parts.append(f"UID={self.user}")
            parts.append(f"PWD={self.password}")
        else:
            parts.append("Trusted_Connection=yes")
        parts.append("Encrypt=yes" if self.encrypt else "Encrypt=no")
        if self.trust_server_certificate:
            parts.append("TrustServerCertificate=yes")
        return ";".join(parts)


@dataclass(frozen=True)
class MssqlConfig:
    """여러 SQL Server 연결을 이름으로 구분해 관리하는 설정.

    PostgresConfig와 같은 형식(clusters + connections)의 JSON 파일을 쓴다.
    MSSQL_CONFIG_FILE(기본: mssql.databases.json)에서 읽는다.
    """

    connections: dict[str, MssqlConnectionConfig] = field(default_factory=dict)
    clusters: dict[str, MssqlClusterConfig] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> MssqlConfig:
        """MSSQL_CONFIG_FILE이 가리키는 JSON 파일에서 설정을 로딩한다.

        파일이 없으면 SQL Server를 아직 안 쓰는 배포일 수 있으므로
        에러 없이 빈 연결 맵을 반환한다 (PostgresConfig와 동일한 동작).

        파일 형식 (mssql.databases.example.json 참고):
            {
              "clusters": {
                "nonprod": {
                  "host": "10.0.0.10",
                  "port": 1433,
                  "user": "readonly",
                  "password": "...",
                  "encrypt": false
                }
              },
              "connections": {
                "dev": { "cluster": "nonprod", "database": "AptCareDev", "schema": "dbo" },
                "prod": {
                  "host": "10.0.0.20",
                  "database": "AptCare",
                  "user": "readonly",
                  "password": "...",
                  "encrypt": true,
                  "trust_server_certificate": true
                }
              }
            }
        """
        path = Path(os.environ.get("MSSQL_CONFIG_FILE", DEFAULT_CONFIG_FILE))
        if not path.exists():
            return cls()

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path} 파싱 실패: {exc}") from exc

        clusters = cls._parse_clusters(raw.get("clusters", {}), path)
        connections = cls._parse_connections(raw.get("connections", {}), clusters, path)
        return cls(connections=connections, clusters=clusters)

    @staticmethod
    def _parse_clusters(raw_clusters: dict[str, Any], path: Path) -> dict[str, MssqlClusterConfig]:
        clusters: dict[str, MssqlClusterConfig] = {}
        for name, entry in raw_clusters.items():
            if not _NAME_RE.match(name):
                raise ValueError(
                    f"{path}: clusters의 이름 '{name}'이(가) 올바르지 않습니다. "
                    "영문자로 시작하고 영문/숫자/밑줄만 사용하세요."
                )
            host = entry.get("host", "")
            if not host:
                raise ValueError(f"{path}: 클러스터 '{name}'에 host가 없습니다.")

            clusters[name] = MssqlClusterConfig(
                name=name,
                host=host,
                port=int(entry.get("port", 1433)),
                user=entry.get("user", ""),
                password=entry.get("password", ""),
                driver=entry.get("driver", DEFAULT_DRIVER),
                encrypt=bool(entry.get("encrypt", False)),
                trust_server_certificate=bool(entry.get("trust_server_certificate", False)),
            )
        return clusters

    @staticmethod
    def _parse_connections(
        raw_connections: dict[str, Any],
        clusters: dict[str, MssqlClusterConfig],
        path: Path,
    ) -> dict[str, MssqlConnectionConfig]:
        connections: dict[str, MssqlConnectionConfig] = {}
        for name, entry in raw_connections.items():
            if not _NAME_RE.match(name):
                raise ValueError(
                    f"{path}: connections의 이름 '{name}'이(가) 올바르지 않습니다. "
                    "영문자로 시작하고 영문/숫자/밑줄만 사용하세요."
                )

            cluster_name = entry.get("cluster", "")
            cluster = clusters.get(cluster_name) if cluster_name else None
            if cluster_name and cluster is None:
                raise ValueError(
                    f"{path}: 연결 '{name}'이 참조하는 클러스터 '{cluster_name}'을(를) "
                    "clusters에서 찾을 수 없습니다."
                )

            host = entry.get("host") or (cluster.host if cluster else "")
            port = int(entry.get("port") or (cluster.port if cluster else 1433))
            database = entry.get("database", "")
            user = entry.get("user") or (cluster.user if cluster else "")
            password = entry.get("password") or (cluster.password if cluster else "")
            schema = entry.get("schema", "dbo")
            driver = entry.get("driver") or (cluster.driver if cluster else DEFAULT_DRIVER)

            encrypt_raw = entry.get("encrypt")
            encrypt = (
                bool(encrypt_raw)
                if encrypt_raw is not None
                else (cluster.encrypt if cluster else False)
            )
            trust_raw = entry.get("trust_server_certificate")
            trust = (
                bool(trust_raw)
                if trust_raw is not None
                else (cluster.trust_server_certificate if cluster else False)
            )

            missing = []
            if not host:
                missing.append("host (또는 cluster)")
            if not database:
                missing.append("database")
            if missing:
                raise ValueError(f"{path}: 연결 '{name}'에 필수 값 누락: {', '.join(missing)}")

            connections[name] = MssqlConnectionConfig(
                name=name,
                host=host,
                port=port,
                database=database,
                user=user,
                password=password,
                schema=schema,
                driver=driver,
                encrypt=encrypt,
                trust_server_certificate=trust,
            )
        return connections
