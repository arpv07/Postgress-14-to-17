# PostgreSQL Migration Workbench

An AI-assisted migration platform for moving PostgreSQL databases from PostgreSQL 14 to PostgreSQL 17.

The application provides live database inspection, compatibility analysis, a human approval gate, safe migration execution, post-migration verification, and downloadable reports.

## What the project does

1. Connects to configured source and target PostgreSQL databases.
2. Discovers tables, columns, constraints, indexes, triggers, routines, sequences, types, views, and extensions.
3. Compares source and target schemas.
4. Creates a migration plan without changing the target database.
5. Requires human approval before migration writes begin.
6. Creates or reconciles tables, migrates routines, copies missing data, and restores supported constraints.
7. Verifies table rows and routines after migration.
8. Generates JSON and HTML reports.

The project also exposes separate source and target database browsers. It is possible to inspect object definitions and preview live table rows before or after migration.

## Demo flow

```text
Database 14                 Migration Workbench                 Database 17
Source schema   ──discover──>  Analyze and compare  ──approval──>  Target schema
                                  │
                                  ├── AI advisory
                                  ├── Migration plan
                                  └── Verification report
```

### 1. Migration workflow

Enter a schema name, usually `public`, and start the analysis.

The workflow runs in these stages:

| Stage | Purpose |
|---|---|
| Discovery | Read source objects and database metadata |
| Compatibility analysis | Identify PostgreSQL 14-to-17 issues |
| Remediation planning | Prepare reviewable SQL and mapping proposals |
| Migration planning | Compare source and target tables |
| Human approval | Stop before migration writes |
| Routine migration | Create or replace supported stored procedures/functions |
| Table structure | Create missing tables or reconcile supported differences |
| Data migration | Copy only missing data |
| Constraints | Apply supported keys, indexes, triggers, and sequences |
| Validation | Verify table rows and routine availability |
| Final report | Persist JSON and HTML results |

### 2. Database tabs

- **PostgreSQL 14**: read-only source database inventory
- **PostgreSQL 17**: read-only target database inventory
- **Reports**: workflow status, validation, AI usage, and report downloads

The database browser supports:

- Tables and views
- Columns and primary keys
- Functions and procedures
- Constraints and indexes
- Triggers and sequences
- Custom types and extensions
- Bounded table row previews

Row preview reads are limited to 25 rows in the interface and 50 rows per API request.

## Technology

### Backend

- Python
- FastAPI
- Pydantic
- SQLAlchemy
- psycopg
- OpenAI-compatible HTTP providers

### Frontend

- Next.js
- React
- TypeScript
- CSS modules

### Storage

- SQLite stores projects, workflows, task checkpoints, and report metadata in the local application.
- JSON and HTML report files are stored under `artifacts/`.

## Architecture

```text
Next.js frontend
      |
      v
FastAPI REST API
      |
      +--> Database browser
      +--> Project and input APIs
      +--> Workflow orchestrator
      +--> Migration agents
      +--> Reporting service
      |
      +--> PostgreSQL 14 source
      +--> PostgreSQL 17 target
      +--> OpenAI-compatible LLM provider
```

The workflow is orchestrated as a series of dependent tasks. Completed task outputs are checkpointed, allowing interrupted workflows to resume.

## Migration safety

The platform follows a conservative migration policy:

- Existing target rows are not overwritten.
- Matching table structures copy only missing rows.
- Matching columns are compared without blind schema replacement.
- Ambiguous mappings require human/LLM review and catalog validation.
- Migration writes do not begin until the user approves.
- AI output is proposal-only and is validated before use.
- LLM failures fall back to deterministic PostgreSQL compatibility rules.
- Read-only database browsing is separate from migration execution.

## LLM configuration

The project supports any provider exposing an OpenAI-compatible `/chat/completions` endpoint.

Primary and fallback providers can be configured independently.

```env
LLM_ENABLED=true

# Primary provider
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=your_openai_api_key
LLM_MODEL=gpt-4o-mini
LLM_TIMEOUT_SECONDS=60

# Fallback provider
LLM_FALLBACK_ENABLED=true
LLM_FALLBACK_PROVIDER=groq
LLM_FALLBACK_BASE_URL=https://api.groq.com/openai/v1
LLM_FALLBACK_API_KEY=your_groq_api_key
LLM_FALLBACK_MODEL=llama-3.3-70b-versatile
LLM_FALLBACK_TIMEOUT_SECONDS=60
```

The provider chain is:

1. Primary OpenAI-compatible provider
2. Configured fallback provider
3. Deterministic rules and migration blockers

LLM requests send table names, column names/types, and compatibility findings. Table rows and credentials are not sent to the model.

## Database configuration

Copy `.env.example` to `.env` and configure the database connections:

```env
SOURCE_POSTGRES_URL=postgresql://user:password@source-host/database?sslmode=require
TARGET_POSTGRES_URL=postgresql://user:password@target-host/database?sslmode=require
```

Use secure credentials and environment-specific secrets. Do not commit `.env`.

## Running locally

### Backend

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install fastapi uvicorn sqlalchemy psycopg[binary] pydantic-settings
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

API documentation:

- http://127.0.0.1:8002/docs
- http://127.0.0.1:8002/health

### Frontend

```powershell
cd frontend
npm install
$env:NEXT_PUBLIC_API_URL="http://127.0.0.1:8002/api/v1"
npm run dev -- --hostname 127.0.0.1 --port 3000
```

Open http://127.0.0.1:3000.

## Verification

Run backend tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

Run frontend checks:

```powershell
cd frontend
npm run lint
npm run build
```

## Supported migration scope

Supported:

- Base tables
- Missing table creation
- Supported column reconciliation
- Missing-row insertion
- Stored procedures and functions
- Supported constraints
- Indexes and triggers
- Sequences
- Post-migration row and routine verification

Reported but not automatically copied:

- Views and materialized views
- Grants
- Ownership
- Comments
- Row-level security policies
- Cluster settings and authentication configuration
- Tablespaces
- Unsupported partitioned or inherited table structures

## API overview

| Endpoint | Purpose |
|---|---|
| `GET /health` | Service health |
| `GET /api/v1/database-browser/overview` | Source and target inventory |
| `GET /api/v1/database-browser/rows` | Bounded read-only table preview |
| `POST /api/v1/projects` | Create a migration project |
| `POST /api/v1/projects/{project_id}/inputs` | Add a live database input |
| `POST /api/v1/projects/{project_id}/workflows` | Start a workflow |
| `POST /api/v1/projects/{project_id}/workflows/{workflow_id}/tasks/{task_key}/approval` | Approve or reject migration |
| `GET /api/v1/projects/{project_id}/inputs/{input_id}/report` | Download JSON or HTML report |

## Security notes

- Database URLs and API keys should remain in `.env`.
- Database credentials are not displayed in the frontend.
- Target database writes are approval-gated.
- The target browser connection is read-only.
- Table preview APIs require schema/table identifiers and return bounded results.
- Reports should be stored in restricted directories for production use.

