# mcp-gateway

Jira / Confluence / GitLab / GitHub / Notion / PostgreSQL / SQL Server를 한 프로세스에서 MCP로 노출하는 경량 게이트웨이.
SSE 모드로 localhost에 띄워두면, 여러 프로젝트에서 하나의 엔드포인트로 공유해 쓸 수 있다.


## 기술 스택

- Python 3.10+
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (FastMCP)
- httpx (async HTTP)
- asyncpg (PostgreSQL)
- pyodbc (SQL Server, OS에 ODBC Driver 17/18 for SQL Server 필요)
- Click (CLI)

## 패키지 구조

```
src/mcp_gateway/
│
├── __init__.py          → CLI 엔트리포인트 (Click)
├── __main__.py          → python -m mcp_gateway 지원
├── server.py            → FastMCP 서버 + lifespan (6개 클라이언트 관리)
│
├── jira/                → JiraConfig, JiraClient, 모델
├── confluence/          → ConfluenceConfig, ConfluenceClient, 모델
├── gitlab/              → GitLabConfig, GitLabClient, 모델
├── github/              → GitHubConfig, GitHubClient, 모델
├── notion/              → NotionConfig, NotionClient, 모델
├── postgres/            → PostgresConfig(다중 연결), PostgresClient, 모델(DDL/EXPLAIN 요약)
├── mssql/               → MssqlConfig(다중 연결), MssqlClient, 모델(DDL/실행계획 XML 요약)
│
├── tools/
│   ├── jira.py          → Jira 도구 (10개)
│   ├── confluence.py    → Confluence 도구 (7개)
│   ├── gitlab.py        → GitLab 도구 (21개)
│   ├── github.py        → GitHub 도구 (21개)
│   ├── notion.py        → Notion 도구 (7개)
│   ├── postgres.py      → PostgreSQL 도구 (9개, 읽기 전용)
│   └── mssql.py         → SQL Server 도구 (9개, 읽기 전용)
│
└── utils/
    └── adf.py           → Atlassian Document Format 파서
```

## 제공 도구

**총 84개.** 도구 이름에는 서비스 접두사가 붙는다 (`jira_`, `confluence_`, `gitlab_`, `github_`, `notion_`, `postgres_`, `mssql_`).
Claude Code에서는 `mcp__gateway__jira_get_issue` 처럼 보인다.

### Jira (10개)

| 도구 | 설명 |
|---|---|
| `jira_get_issue` | 이슈 상세 조회 |
| `jira_get_comments` | 이슈 댓글 조회 |
| `jira_add_comment` / `jira_update_comment` / `jira_delete_comment` | 댓글 작성/수정/삭제 |
| `jira_create_issue` / `jira_update_issue` | 이슈 생성/수정 |
| `jira_search_issues` | JQL 검색 |
| `jira_get_transitions` / `jira_transition_issue` | 상태 전이 |

### Confluence (7개)

| 도구 | 설명 |
|---|---|
| `confluence_get_page` | 페이지 조회 |
| `confluence_search` | CQL 검색 |
| `confluence_create_page` / `confluence_update_page` / `confluence_delete_page` | 페이지 생성/수정/삭제 |
| `confluence_list_databases` / `confluence_get_database` | Confluence 데이터베이스 목록·조회 |

### GitLab (21개)

| 분류 | 도구 |
|---|---|
| 프로젝트/레포 | `gitlab_list_projects`, `gitlab_get_project`, `gitlab_get_file_contents`, `gitlab_get_repository_tree`, `gitlab_list_commits` |
| 브랜치 | `gitlab_list_branches`, `gitlab_create_branch`, `gitlab_get_branch_diffs` |
| MR 기본 | `gitlab_list_merge_requests`, `gitlab_get_merge_request`, `gitlab_create_merge_request`, `gitlab_get_merge_request_diffs`, `gitlab_approve_merge_request`, `gitlab_merge_merge_request` |
| MR 리뷰 (2단계) | `gitlab_list_merge_request_changed_files` (파일 경로만) → `gitlab_get_merge_request_file_diff` (지정 파일 diff 배치) |
| MR 코멘트 | `gitlab_create_note`, `gitlab_mr_discussions`, `gitlab_create_merge_request_thread`, `gitlab_create_draft_note`, `gitlab_bulk_publish_draft_notes` |

### GitHub (21개)

| 분류 | 도구 |
|---|---|
| 레포/파일 | `github_list_repos`, `github_get_repo`, `github_get_file_contents`, `github_get_repository_tree`, `github_list_commits`, `github_create_or_update_file` |
| 브랜치 | `github_list_branches`, `github_create_branch`, `github_get_branch_diffs` |
| PR 기본 | `github_list_pull_requests`, `github_get_pull_request`, `github_create_pull_request`, `github_merge_pull_request` |
| PR 리뷰 (2단계) | `github_list_pr_changed_files` (파일 경로만) → `github_get_pr_file_diff` (지정 파일 diff 배치) |
| 리뷰/코멘트 | `github_list_reviews`, `github_create_review`, `github_list_review_comments`, `github_create_review_comment`, `github_create_comment`, `github_get_comments` |

GitHub Enterprise를 쓸 때만 `GITHUB_BASE_URL`을 지정한다 (기본 `https://api.github.com`).
`github_create_or_update_file`의 커밋 author는 `GITHUB_AUTHOR_NAME` / `GITHUB_AUTHOR_EMAIL`로 지정할 수 있다(선택).

### Notion (7개)

| 도구 | 설명 |
|---|---|
| `notion_search` | 페이지·DB 검색 |
| `notion_get_page` / `notion_create_page` / `notion_update_page` | 페이지 조회/생성/수정 |
| `notion_append_blocks` | 페이지에 블록 추가 |
| `notion_get_database` / `notion_query_database` | 데이터베이스 조회·쿼리 |

Internal Integration Token을 발급한 뒤, **사용할 페이지/DB에 그 integration을 Connections로 추가해야** 권한이 생긴다.

### PostgreSQL (9개, 읽기 전용)

DB 연결 정보는 `.env`가 아니라 **`postgres.databases.json`** 파일에서 관리한다 (`postgres.databases.example.json`을 복사해서 채울 것 — git에는 안 올라감).
여러 DB를 이름(`connection`)으로 구분해 동시에 연결하며, 호스트·계정이 같은 DB끼리는 `clusters`로 묶어 중복 입력을 없앤다:

```json
{
  "clusters": {
    "nonprod": { "host": "...", "user": "readonly", "password": "...", "ssl": false }
  },
  "connections": {
    "dev":  { "cluster": "nonprod", "database": "aptcare2_dev", "schema": "aptcare2" },
    "qa":   { "cluster": "nonprod", "database": "aptcare2_qa" },
    "prod": { "host": "prod-pg...", "database": "aptcare2", "user": "readonly", "password": "...", "ssl": true }
  }
}
```

**반드시 읽기 전용 계정을 사용할 것.** 같은 호스트에 있어도 DB마다 계정이 다를 수 있으므로, 새 DB를 실제로 조회하려면
그 DB 전용 계정으로 `postgres.databases.json`에 연결을 등록해야 한다. 파일이 없으면 PostgreSQL 도구는 그냥 빈 목록으로
동작하고 다른 서비스(Jira/GitLab 등)에는 영향 없음. 파일 위치를 바꾸려면 `.env`에 `POSTGRES_CONFIG_FILE=경로` 지정.

| 도구 | 설명 |
|---|---|
| `postgres_list_connections` | 설정된 연결(DB) 이름 목록 조회 |
| `postgres_list_databases` | 연결과 같은 서버(호스트)에 있는 전체 데이터베이스 목록 조회 (미등록 DB 발견용) |
| `postgres_list_schemas` | 연결된 DB 안의 스키마 목록 조회 |
| `postgres_list_tables` | 테이블/뷰 목록 (스키마·이름 패턴 필터) |
| `postgres_get_table_schema` | 테이블 컬럼/타입/제약조건/인덱스/코멘트 조회 |
| `postgres_search_schema` | 테이블명·컬럼명·코멘트 키워드로 도메인 스키마 검색 |
| `postgres_get_schema_ddl` | 스키마 전체 테이블의 CREATE TABLE/INDEX/COMMENT DDL 생성 |
| `postgres_execute_query` | 사용자가 입력한 SELECT 쿼리 직접 실행 (다중 문장·DDL/DML은 코드 레벨에서 거부) |
| `postgres_explain_query` | EXPLAIN으로 실행 계획 분석 — 인덱스 사용 여부, Seq Scan 경고, 비용 확인 (`analyze=true`면 실제 실행해 실측치 포함) |

### SQL Server (9개, 읽기 전용)

PostgreSQL과 같은 형식의 **`mssql.databases.json`** 파일로 관리한다 (`mssql.databases.example.json` 복사 — git에는 안 올라감).
`clusters` + `connections` 구조와 도구 사용법은 PostgreSQL과 동일하고, 기본 스키마만 `dbo`다:

```json
{
  "clusters": {
    "nonprod": { "host": "10.0.0.10", "port": 1433, "user": "readonly", "password": "..." }
  },
  "connections": {
    "dev":  { "cluster": "nonprod", "database": "AptCareDev", "schema": "dbo" },
    "prod": { "host": "10.0.0.20", "database": "AptCare", "user": "readonly", "password": "...",
              "encrypt": true, "trust_server_certificate": true }
  }
}
```

- `user`를 비우면 Windows 통합 인증(`Trusted_Connection=yes`)으로 붙는다.
- `driver`로 ODBC 드라이버명을 바꿀 수 있다 (기본: `ODBC Driver 17 for SQL Server`).
- **반드시 읽기 전용 계정(db_datareader)을 쓸 것.** SQL Server에는 PostgreSQL의 읽기 전용 트랜잭션에
  해당하는 게 없어서, 코드의 SQL 검증(SELECT/WITH만 허용, `INTO`·`EXEC`·`OPENROWSET` 차단)과
  계정 권한이 유일한 방어선이다.
- 파일이 없으면 SQL Server 도구는 빈 목록으로 동작하고 다른 서비스에는 영향 없다.
  파일 위치는 `.env`의 `MSSQL_CONFIG_FILE`로 바꾼다.

| 도구 | 설명 |
|---|---|
| `mssql_list_connections` | 설정된 연결(DB) 이름 목록 조회 |
| `mssql_list_databases` | 연결과 같은 인스턴스에 있는 전체 데이터베이스 목록 조회 |
| `mssql_list_schemas` | 연결된 DB 안의 스키마 목록 조회 (고정 DB 역할 스키마는 제외) |
| `mssql_list_tables` | 테이블/뷰 목록 (스키마·이름 패턴 필터) |
| `mssql_get_table_schema` | 테이블 컬럼/타입/제약조건/인덱스/코멘트 조회 (코멘트는 확장 속성 `MS_Description`) |
| `mssql_search_schema` | 테이블명·컬럼명·코멘트 키워드로 도메인 스키마 검색 |
| `mssql_get_schema_ddl` | 스키마 전체 테이블의 CREATE TABLE/INDEX DDL + 확장 속성 생성 |
| `mssql_execute_query` | 사용자가 입력한 SELECT 쿼리 직접 실행 (다중 문장·DDL/DML·`SELECT INTO`는 거부) |
| `mssql_explain_query` | 실행 계획 분석 — Seek 여부, Table Scan·Key Lookup 경고, 비용 확인 (`analyze=true`면 STATISTICS XML로 실제 실행) |

> SQL Server는 3-part name(`DB.스키마.테이블`)으로 같은 인스턴스의 다른 DB를 바로 조회할 수 있어서,
> 계정에 권한만 있으면 PostgreSQL처럼 DB마다 연결을 따로 등록하지 않아도 되는 경우가 많다.

## 사전 요구사항

1. Python 3.10+
2. `.env` 파일에 Atlassian + GitLab + GitHub + Notion 인증 정보
3. `pip install -e .`

> ⚠️ **토큰이 하나라도 비면 서버가 아예 안 뜬다.** `server.py`의 lifespan이 기동 시 6개 설정을 모두
> `from_env()`로 읽고, `JIRA_*` · `GITLAB_*` · `GITHUB_TOKEN` · `NOTION_TOKEN`이 없으면 `ValueError`를 던진다.
> 안 쓰는 서비스라도 값을 채워 두어야 한다. (PostgreSQL·SQL Server만 예외 — 설정 파일이 없으면 빈 목록으로 동작한다.)

## 설치 및 실행

```bash
# 가상환경
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash
# source .venv/bin/activate     # macOS/Linux

# 의존성 설치
pip install -e .

# 환경변수
cp .env.example .env
# .env에 JIRA_*, GITLAB_*, GITHUB_TOKEN, NOTION_TOKEN 채우기

# SSE 서버 실행 (기본: http://0.0.0.0:8000)
python -m mcp_gateway
# 또는
mcp-gateway

# 포트/호스트 변경
mcp-gateway --port 9000 --host 127.0.0.1

# 포트 충돌 시 (ERROR: [Errno 10048])
netstat -ano | findstr :8000
taskkill /PID <PID> /F
```

## Claude Code 연동

한 번 띄워두면 여러 프로젝트가 공유한다.

```bash
cd /path/to/mcp-gateway
source .venv/Scripts/activate
mcp-gateway
```

그 다음, **사용하고 싶은 다른 프로젝트 쪽**에 서버를 등록한다. 세 방법 중 택일.

> ⚠️ **`settings.json`에 `mcpServers`를 직접 쓰면 안 된다.** 예전 버전에서는 됐지만, 현재 Claude Code의
> settings 스키마는 이 키를 거부한다 — `Settings validation failed: Unrecognized field: mcpServers`.
> 등록은 아래처럼 `claude mcp add` 또는 `.mcp.json`으로 한다.

### 옵션 A — 사용자 전역 (모든 프로젝트에서 쓰고 싶을 때, 추천)

```bash
claude mcp add --scope user --transport sse gateway http://localhost:8000/sse
```

→ `C:\Users\<USER>\.claude\.claude.json` (macOS/Linux: `~/.claude/.claude.json`)에 기록된다.
이 PC의 Claude Code는 앞으로 모든 프로젝트에서 `mcp__gateway__*` 툴을 쓸 수 있다.

확인·해제:

```bash
claude mcp list                        # 등록 목록 + 헬스체크 (gateway ... ✔ Connected)
claude mcp remove gateway --scope user # 해제
```

### 옵션 B — 프로젝트 한정

해당 프로젝트 루트의 `.mcp.json` (`.claude/settings.json`이 아니다):

```json
{
  "mcpServers": {
    "gateway": {
      "type": "sse",
      "url": "http://localhost:8000/sse"
    }
  }
}
```

→ 그 프로젝트에서만 노출됨. 팀원과 공유하려면 이 파일을 커밋한다.
`claude mcp add --scope project ...`로 같은 파일을 만들 수도 있다.

### 옵션 C — 이 레포 자체 (stdio)

`.mcp.json` (이미 이 레포에 있음):

```json
{
  "mcpServers": {
    "gateway": {
      "command": "C:/d-lab/repo/mcp-gateway/.venv/Scripts/mcp-gateway.exe",
      "args": ["--transport", "stdio"]
    }
  }
}
```

→ 서버가 떠있지 않아도 Claude가 실행 시 자동으로 서브프로세스로 띄워준다.

### 다른 PC에서 이 서버를 쓰려면

- 서버 실행은 지금도 `--host 0.0.0.0`이라 외부에서 붙을 수 있음.
- 클라이언트 PC에서 `localhost` 대신 **서버 PC의 IP**를 넣는다:
  ```bash
  claude mcp add --scope user --transport sse gateway http://192.168.x.x:8000/sse
  ```
- 서버 PC 방화벽에서 8000 포트 허용 필요.
- 양쪽 모두 사내망(DNS / Atlassian 접근)에 닿아야 함.

### 반영되려면 Claude Code를 재시작해야 한다

MCP 서버 연결은 **세션이 시작될 때만** 맺어진다. 새로 등록했다면 실행 중인 Claude Code를 완전히 종료하고
다시 띄워야 도구가 보인다. 서버만 재기동하는 건 소용없음.

```
/exit            # 또는 Ctrl+D
claude --continue   # 직전 대화를 이어서 재기동
```

`--continue`는 **CLI 실행 플래그**다. 프롬프트 창에 `--continue`라고 입력하는 건 아무 효과가 없다.

## 환경변수 레퍼런스

| 변수 | 필수 | 설명 |
|---|---|---|
| `JIRA_BASE_URL` | ✅ | `https://{도메인}.atlassian.net` |
| `JIRA_EMAIL` | ✅ | Atlassian 계정 이메일 |
| `JIRA_API_TOKEN` | ✅ | Atlassian API 토큰 |
| `CONFLUENCE_BASE_URL` / `_EMAIL` / `_API_TOKEN` | - | Confluence가 Jira와 다른 인스턴스일 때만 |
| `GITLAB_BASE_URL` | ✅ | GitLab 루트 URL (예: `https://gitlab.사내.co.kr`). `/api/v4` 붙이지 말 것 |
| `GITLAB_TOKEN` | ✅ | GitLab Personal Access Token (scope: `api`) |
| `GITHUB_TOKEN` | ✅ | GitHub Personal Access Token (또는 Fine-grained token) |
| `GITHUB_BASE_URL` | - | GitHub Enterprise API 루트 (기본: `https://api.github.com`) |
| `GITHUB_AUTHOR_NAME` / `GITHUB_AUTHOR_EMAIL` | - | 파일 커밋 시 author 정보 |
| `NOTION_TOKEN` | ✅ | Notion Internal Integration Token |
| `NOTION_VERSION` | - | Notion API 버전 (기본: `2022-06-28`) |
| `POSTGRES_CONFIG_FILE` | - | PostgreSQL 연결 정보 JSON 파일 경로 (기본: `postgres.databases.json`). 실제 host/user/password는 이 변수가 아니라 그 JSON 파일 안에 있음 — 위 "PostgreSQL" 섹션 참고 |
| `MSSQL_CONFIG_FILE` | - | SQL Server 연결 정보 JSON 파일 경로 (기본: `mssql.databases.json`) — 위 "SQL Server" 섹션 참고 |
