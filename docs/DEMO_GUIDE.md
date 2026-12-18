# Demo Guide

## Purpose

This project demonstrates a controlled PostgreSQL 14-to-17 migration. It combines live database discovery, deterministic compatibility checks, optional AI assistance, human approval, migration execution, validation, and reporting.

## Suggested demo duration

10–15 minutes.

## Demo message

> The application does not simply execute a migration. It first shows what exists in both databases, compares the schemas, prepares a safe plan, asks for approval, executes only the supported changes, verifies the result, and creates a report.

## Demo setup

Before the demo:

1. Confirm source and target database connections work.
2. Confirm both servers are accessible from the backend.
3. Start the backend on port `8002`.
4. Start the frontend on port `3000`.
5. Use `public` as the sample schema.
6. Prepare at least one:
   - New source table
   - Existing target table
   - Missing target row
   - Routine or procedure

No sensitive credentials should be displayed on screen.

## Demo steps

### 1. Introduce the workbench

Open http://127.0.0.1:3000.

Point out:

- PostgreSQL 14/17 migration scope
- Migration workflow tab
- Separate source and target tabs
- Reports tab
- Clean schema setup form

### 2. Show the source database

Open the PostgreSQL 14 tab.

Demonstrate:

- Table count
- View count
- Function/procedure count
- Table columns
- Primary keys and defaults
- Live bounded row preview
- Routine definitions
- Constraints, indexes, triggers, sequences, types, and extensions

Explain that this view is read-only.

### 3. Show the target database

Open the PostgreSQL 17 tab.

Compare:

- Which tables already exist
- Which target tables have more or fewer columns
- Target row counts
- Existing routines
- Object differences

Explain that row preview and catalog discovery do not change the target database.

### 4. Start analysis

Return to Migration workflow.

Enter `public` and select **Analyze databases**.

Explain that the workflow performs:

- Source discovery
- PostgreSQL compatibility analysis
- Remediation proposal preparation
- Source/target table comparison
- Static validation

### 5. Explain the migration plan

Show:

- Table discovered
- Table exists in target
- Source and target row counts
- Planned action
- Missing columns
- Blockers
- Proposed mappings
- Unsupported objects

Use this phrase:

> The planner is conservative. If it cannot prove that a mapping is safe, it does not execute it.

### 6. Show the approval gate

Point out the workflow waiting for approval.

Explain that target writes begin only after selecting **Approve and migrate**.

Approval then allows the workflow to:

- Migrate routines
- Create or reconcile tables
- Copy missing rows
- Apply supported constraints
- Run post-migration validation
- Generate reports

### 7. Show migration verification

After completion, highlight:

- Completed workflow steps
- Verified table count
- Source/target row counts
- Routine verification
- Issues requiring review
- AI provider status

Explain that a row count of zero inserted means no missing rows needed copying.

### 8. Open the reports

Open the Reports tab.

Demonstrate:

- Final report status
- Open HTML report
- View JSON report
- AI provider and model status
- Validation checks
- Items requiring review
- Migration execution summary

If the AI provider returns 429 or another error:

> The project automatically uses the fallback provider. If both fail, deterministic rules remain active and the issue is clearly reported.

## Key talking points

### Data safety

- Target rows are not overwritten.
- Missing data is copied.
- Ambiguous mappings are blocked or reviewed.
- Migration requires approval.

### AI usage

AI is used only when it adds value:

- Explaining PostgreSQL compatibility findings
- Suggesting mappings for renamed or differently named columns
- Producing reviewable advisory text

AI is not allowed to:

- Execute migration SQL directly
- Receive table row contents
- Override deterministic validation
- Claim that unverified changes are safe

### Provider resilience

The system supports:

- OpenAI as primary provider
- Groq or another OpenAI-compatible provider as fallback
- Deterministic fallback as the final safety level

### Limitations

The demo workflow reports or requires separate handling for:

- Views and materialized views
- Grants
- Ownership
- Comments
- Row-level security
- Cluster settings
- Authentication settings
- Tablespaces
- Unsupported partitioned/inherited structures

## Questions and answers

**Does the system migrate every table?**

Only supported tables and structures are migrated. Unsafe or unsupported differences are reported and require review.

**Does it overwrite existing target data?**

No. The migration logic preserves existing target rows and copies missing records where a safe key/mapping is available.

**Does AI execute SQL?**

No. AI creates advice and mapping proposals. Database operations are handled by deterministic migration agents after validation.

**What happens if AI is unavailable?**

The project uses deterministic compatibility findings and migration blockers. The report shows whether AI was invoked and whether fallback occurred.

**What is reported after migration?**

Table and routine verification results, rows inserted, provider status, validation checks, and items requiring manual review.

**Can the workflow recover after an interruption?**

Yes. Task checkpoints and retry logic preserve completed steps and allow recovery/resume.
