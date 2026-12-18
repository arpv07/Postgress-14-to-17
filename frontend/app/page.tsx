"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  DatabaseOverview,
  DatabaseSide,
  decide,
  getDatabaseOverview,
  getWorkflow,
  resume,
  startAnalysis,
  Workflow,
} from "../lib/migrationApi";
import DatabaseExplorer from "../components/DatabaseExplorer";
import WorkflowReportPanel from "../components/WorkflowReportPanel";
import styles from "./page.module.css";

type JsonObject = Record<string, unknown>;

type PlannedTable = {
  table: string;
  exists_in_target: boolean;
  source_rows: number;
  target_rows: number;
  action: string;
  blockers: string[];
  missing_columns: string[];
  notes: string[];
  mapping?: { source: string; target: string; reason: string }[];
  add_columns?: string[];
  match_on?: string[];
  rows_to_insert?: number;
  rows_already_present?: number;
  conflicting_rows?: number;
};

type ValidatedTable = {
  table: string;
  source_rows: number;
  target_rows: number;
  ok: boolean;
  problem: string | null;
};

type PlannedRoutine = {
  routine: string;
  kind: string;
  action: string;
};

type RoutineResult = {
  routine: string;
  status: string;
  error?: string;
};

const STEPS: Record<string, string> = {
  validate_and_discover: "Discover source objects",
  compatibility_analysis: "Check PostgreSQL compatibility",
  remediation_proposals: "Prepare compatibility fixes",
  migration_plan: "Compare source and target",
  validation_and_gate: "Review and approve",
  migrate_stored_procedures: "Migrate stored procedures",
  migrate_table_structure: "Create or reconcile tables",
  migrate_table_data: "Copy missing data",
  migrate_constraints: "Apply keys, indexes, and triggers",
  post_migration_validation: "Verify migrated objects",
  readiness_report: "Generate final report",
};

const ACTIONS: Record<string, string> = {
  create_and_copy: "Create table and copy rows",
  remediate_schema_then_copy: "Reconcile columns and copy rows",
  copy_new_rows: "Keep matching schema; copy missing rows",
  map_then_copy: "Review proposed column mapping",
  skip: "Blocked — needs review",
  create: "Create",
  replace: "Replace definition",
  unchanged: "Already identical",
};

const WORKFLOW_STORAGE_KEY = "postgres-migration-workflow";

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isWorkflow(value: unknown): value is Workflow {
  if (!isObject(value) || !Array.isArray(value.tasks)) return false;
  return (
    typeof value.workflow_id === "string" &&
    typeof value.project_id === "string" &&
    typeof value.input_id === "string" &&
    typeof value.status === "string" &&
    (typeof value.last_error === "string" || value.last_error === null) &&
    value.tasks.every(
      (task) =>
        isObject(task) &&
        typeof task.task_key === "string" &&
        typeof task.agent_name === "string" &&
        typeof task.status === "string" &&
        (typeof task.error_message === "string" || task.error_message === null) &&
        isObject(task.output),
    )
  );
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

function asArray<T>(value: unknown, guard: (item: unknown) => item is T): T[] {
  return Array.isArray(value) ? value.filter(guard) : [];
}

function isPlannedTable(value: unknown): value is PlannedTable {
  if (!isObject(value)) return false;
  return (
    typeof value.table === "string" &&
    typeof value.exists_in_target === "boolean" &&
    typeof value.source_rows === "number" &&
    typeof value.target_rows === "number" &&
    typeof value.action === "string" &&
    isStringArray(value.blockers) &&
    isStringArray(value.missing_columns) &&
    isStringArray(value.notes)
  );
}

function isValidatedTable(value: unknown): value is ValidatedTable {
  if (!isObject(value)) return false;
  return (
    typeof value.table === "string" &&
    typeof value.source_rows === "number" &&
    typeof value.target_rows === "number" &&
    typeof value.ok === "boolean" &&
    (typeof value.problem === "string" || value.problem === null)
  );
}

function isPlannedRoutine(value: unknown): value is PlannedRoutine {
  return (
    isObject(value) &&
    typeof value.routine === "string" &&
    typeof value.kind === "string" &&
    typeof value.action === "string"
  );
}

function isRoutineResult(value: unknown): value is RoutineResult {
  return (
    isObject(value) &&
    typeof value.routine === "string" &&
    typeof value.status === "string" &&
    (value.error === undefined || typeof value.error === "string")
  );
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export default function Page() {
  const [schema, setSchema] = useState("public");
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [activeTab, setActiveTab] = useState<"migration" | DatabaseSide | "report">("migration");
  const [databaseOverview, setDatabaseOverview] = useState<DatabaseOverview | null>(null);
  const [browserLoading, setBrowserLoading] = useState(false);
  const [browserError, setBrowserError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const output = (key: string): JsonObject => {
    const value = workflow?.tasks.find((task) => task.task_key === key)?.output;
    return isObject(value) ? value : {};
  };
  const plan = output("migration_plan");
  const result = output("post_migration_validation");
  const hasPlan = Array.isArray(plan.tables);
  const planTables = asArray(plan.tables, isPlannedTable);
  const validatedTables = asArray(result.tables, isValidatedTable);
  const routines = asArray(plan.routines, isPlannedRoutine);
  const migratedRoutines = [
    ...asArray(output("migrate_stored_procedures").routines, isRoutineResult),
    ...asArray(output("migrate_table_structure").retried_routines, isRoutineResult),
  ];
  const failedRoutines = migratedRoutines.filter((routine) => routine.status === "failed");
  const waiting = workflow?.status === "waiting_human_approval";
  const isComplete = workflow?.status === "completed";
  const completedTasks = workflow?.tasks.filter((task) => task.status === "completed").length ?? 0;
  const totalTasks = workflow?.tasks.length ?? 0;
  const hasValidation = typeof result.passed === "boolean";

  const persistWorkflow = useCallback((next: Workflow | null) => {
    setWorkflow(next);
    try {
      if (next) {
        window.localStorage.setItem(WORKFLOW_STORAGE_KEY, JSON.stringify(next));
      } else {
        window.localStorage.removeItem(WORKFLOW_STORAGE_KEY);
      }
    } catch (storageError) {
      setError(`Could not save the workflow in this browser: ${errorMessage(storageError)}`);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function restoreWorkflow() {
      await Promise.resolve();
      if (cancelled) return;
      try {
        const savedWorkflow = window.localStorage.getItem(WORKFLOW_STORAGE_KEY);
        if (!savedWorkflow) return;
        const parsed: unknown = JSON.parse(savedWorkflow);
        if (!isWorkflow(parsed)) {
          setError("Saved workflow data is invalid. Start a new migration review.");
          persistWorkflow(null);
          return;
        }

        persistWorkflow(parsed);
        try {
          const currentWorkflow = await getWorkflow(parsed);
          if (!cancelled) persistWorkflow(currentWorkflow);
        } catch (requestError) {
          if (!cancelled) {
            setError(`Could not refresh the saved workflow: ${errorMessage(requestError)}`);
          }
        }
      } catch (restoreError) {
        if (!cancelled) {
          setError(`Could not restore the saved workflow: ${errorMessage(restoreError)}`);
        }
      }
    }

    void restoreWorkflow();
    return () => {
      cancelled = true;
    };
  }, [persistWorkflow]);

  async function refreshDatabaseOverview(schemaName = schema.trim()) {
    setBrowserLoading(true);
    setBrowserError(null);
    try {
      setDatabaseOverview(await getDatabaseOverview(schemaName));
    } catch (requestError) {
      setBrowserError(errorMessage(requestError));
    } finally {
      setBrowserLoading(false);
    }
  }

  function chooseTab(tab: "migration" | DatabaseSide | "report") {
    setActiveTab(tab);
    if (
      (tab === "source" || tab === "target") &&
      databaseOverview?.schema_name !== schema.trim()
    ) {
      void refreshDatabaseOverview();
    }
  }

  async function run(action: () => Promise<Workflow>, poll = false) {
    setBusy(true);
    setError(null);
    let timer: ReturnType<typeof setInterval> | undefined;
    if (poll && workflow) {
      timer = setInterval(async () => {
        try {
          persistWorkflow(await getWorkflow(workflow));
        } catch (pollError) {
          setError(`Could not refresh workflow status: ${errorMessage(pollError)}`);
          if (timer) clearInterval(timer);
        }
      }, 1500);
    }

    try {
      const next = await action();
      persistWorkflow(next);
      if (next.status === "completed") void refreshDatabaseOverview();
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      if (timer) clearInterval(timer);
      setBusy(false);
    }
  }

  function submitAnalysis(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    persistWorkflow(null);
    void run(() => startAnalysis(schema.trim()));
  }

  return (
    <main className={styles.page}>
      <header className={styles.topbar}>
        <div className={styles.brand}>
          <span className={styles.brandMark} aria-hidden="true">PG</span>
          <span>Migration Workbench</span>
        </div>
        <div className={styles.topMeta}>
          <span className={styles.statusDot} data-active={Boolean(workflow)} />
          {workflow ? `Workflow ${workflow.status.replaceAll("_", " ")}` : "Ready to connect"}
        </div>
      </header>

      <nav className={styles.mainTabs} aria-label="Workbench sections">
        {([
          ["migration", "Migration workflow"],
          ["source", "PostgreSQL 14"],
          ["target", "PostgreSQL 17"],
          ["report", "Reports"],
        ] as const).map(([tab, label]) => (
          <button
            aria-current={activeTab === tab ? "page" : undefined}
            className={styles.mainTab}
            key={tab}
            onClick={() => chooseTab(tab)}
            type="button"
          >
            {label}
          </button>
        ))}
      </nav>

      {activeTab === "migration" && (
        <>
      <section className={styles.hero}>
        <div>
          <p className={styles.eyebrow}>PostgreSQL migration</p>
          <h1>14 → 17</h1>
          <p className={styles.heroCopy}>
            Compare, migrate, and verify database objects and data.
          </p>
        </div>
      </section>

      <section className={styles.panel}>
        <div className={styles.sectionHeading}>
          <div>
            <h2>Migration setup</h2>
            <p>Select the source schema to analyze.</p>
          </div>
        </div>
        <form className={styles.schemaForm} onSubmit={submitAnalysis}>
          <div className={styles.field}>
            <label htmlFor="schema-name">Schema to migrate</label>
            <input
              id="schema-name"
              value={schema}
              onChange={(event) => setSchema(event.target.value)}
              placeholder="public"
              autoComplete="off"
              required
            />
          </div>
          <button className={styles.button} disabled={busy || !schema.trim()}>
            {busy && !workflow ? "Connecting and analyzing…" : "Analyze databases"}
          </button>
        </form>

        {error && <div className={styles.notice} role="alert">{error}</div>}
        {workflow?.last_error && workflow.status === "failed" && (
          <div className={styles.notice} role="alert">
            <span>{workflow.last_error}</span>{" "}
            <button
              className={`${styles.button} ${styles.buttonSecondary}`}
              disabled={busy}
              onClick={() => void run(() => resume(workflow), true)}
              type="button"
            >
              Retry workflow
            </button>
          </div>
        )}

        {workflow && (
          <>
            <div className={styles.workflowHeader}>
              <h2>Migration workflow</h2>
              <span>{completedTasks} of {totalTasks} steps complete</span>
            </div>
            <ol className={styles.steps} aria-live="polite">
              {workflow.tasks.map((task) => (
                <li className={styles.step} data-status={task.status} key={task.task_key}>
                  <span className={styles.stepCopy}>
                    <strong>{STEPS[task.task_key] ?? task.task_key}</strong>
                    <small>{task.agent_name}</small>
                  </span>
                  <span className={styles.stepStatus}>
                    {task.output.skipped ? "not applicable" : task.status.replaceAll("_", " ")}
                  </span>
                </li>
              ))}
            </ol>
          </>
        )}
      </section>

      {hasPlan && !hasValidation && (
        <section className={styles.panel}>
          <div className={styles.sectionHeading}>
            <div>
              <h2>Review the migration plan</h2>
              <p>Only source rows missing from the target are inserted. Existing target rows are not overwritten.</p>
            </div>
          </div>

          <div className={styles.summaryGrid}>
            <div className={styles.summaryCard}>
              <span>Tables discovered</span>
              <strong>{planTables.length}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Tables needing review</span>
              <strong>{planTables.filter((table) => table.action === "skip").length}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Procedures and functions</span>
              <strong>{routines.length}</strong>
            </div>
          </div>

          <div className={styles.subsection}>
            <h3>Tables and data</h3>
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>Table</th>
                    <th>In target</th>
                    <th>Rows · source / target</th>
                    <th>Planned action</th>
                  </tr>
                </thead>
                <tbody>
                  {planTables.length === 0 ? (
                    <tr><td colSpan={4}>No base tables were found in this schema.</td></tr>
                  ) : planTables.map((table) => (
                      <tr key={table.table}>
                        <td>{table.table}</td>
                        <td>{table.exists_in_target ? "Yes" : "No"}</td>
                        <td>{table.source_rows.toLocaleString()} / {table.target_rows.toLocaleString()}</td>
                        <td>
                          <span className={`${styles.pill} ${table.action === "skip" ? styles.pillBad : styles.pillGood}`}>
                            {ACTIONS[table.action] ?? table.action}
                          </span>
                          {[
                            ...table.blockers,
                            ...table.missing_columns.map((column) => `Column to add: ${column}`),
                            ...table.notes,
                          ].map((note) => <small key={`${table.table}-${note}`}>{note}</small>)}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          </div>

          {routines.length > 0 && (
            <div className={styles.subsection}>
              <h3>Stored procedures and functions</h3>
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead>
                    <tr><th>Routine</th><th>Type</th><th>Planned action</th></tr>
                  </thead>
                  <tbody>
                    {routines.map((routine) => (
                      <tr key={routine.routine}>
                        <td>{routine.routine}</td>
                        <td>{routine.kind}</td>
                        <td>{ACTIONS[routine.action] ?? routine.action}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {planTables.filter((table) => table.mapping?.length).map((table) => (
            <div className={styles.subsection} key={`mapping-${table.table}`}>
              <h3>Proposed column mapping · {table.table}</h3>
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead><tr><th>PostgreSQL 14</th><th>PostgreSQL 17</th><th>Reason</th></tr></thead>
                  <tbody>
                    {table.mapping?.map((pair) => (
                      <tr key={`${pair.source}-${pair.target}`}>
                        <td>{pair.source}</td><td>{pair.target}</td><td>{pair.reason}</td>
                      </tr>
                    ))}
                    {table.add_columns?.map((column) => (
                      <tr key={column}><td>{column}</td><td>{column}</td><td>New target column</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className={styles.disclaimer}>
                Existing rows are matched by <span className={styles.code}>{table.match_on?.join(", ") || "no key"}</span>.
                {table.rows_to_insert !== undefined &&
                  ` Preview: ${table.rows_to_insert.toLocaleString()} to insert, ` +
                    `${(table.rows_already_present ?? 0).toLocaleString()} already present, ` +
                    `${(table.conflicting_rows ?? 0).toLocaleString()} differing rows left unchanged.`}
              </p>
            </div>
          ))}

          {isStringArray(plan.not_migrated) && plan.not_migrated.length > 0 && (
            <p className={styles.disclaimer}>
              Not included in this migration: {plan.not_migrated.join(", ")}.
            </p>
          )}

          {waiting && (
            <div className={styles.actionBar}>
              <p className={styles.actionNote}>
                Review the table plan and any blockers before approving. Approval starts target-side migration work.
              </p>
              <div className={styles.buttonGroup}>
                <button
                  className={styles.button}
                  disabled={busy}
                  onClick={() => void run(() => decide(workflow, true), true)}
                  type="button"
                >
                  {busy ? "Migrating…" : "Approve and migrate"}
                </button>
                <button
                  className={`${styles.button} ${styles.buttonDanger}`}
                  disabled={busy}
                  onClick={() => void run(() => decide(workflow, false))}
                  type="button"
                >
                  Reject
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {hasValidation && (
        <section className={styles.panel}>
          <div className={styles.sectionHeading}>
            <div>
              <h2>{result.passed ? "Migration verified" : "Migration needs attention"}</h2>
              <p>
                {result.passed
                  ? "The post-migration checks passed for the objects this workflow supports."
                  : "Review the reported differences before using the target database."}
              </p>
            </div>
            <span className={`${styles.pill} ${result.passed ? styles.pillGood : styles.pillBad}`}>
              {result.passed ? "Verified" : "Issues found"}
            </span>
          </div>

          <div className={styles.summaryGrid}>
            <div className={styles.summaryCard}>
              <span>Tables verified</span>
              <strong>{validatedTables.filter((table) => table.ok).length} / {validatedTables.length}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Routines verified</span>
              <strong>
                {typeof result.routines_verified === "number" ? result.routines_verified : 0} /{" "}
                {typeof result.routines_total === "number" ? result.routines_total : 0}
              </strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Workflow status</span>
              <strong>{isComplete ? "Done" : workflow?.status.replaceAll("_", " ")}</strong>
            </div>
          </div>

          {validatedTables.length > 0 && (
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr><th>Table</th><th>Rows · source / target</th><th>Result</th></tr>
                </thead>
                <tbody>
                  {validatedTables.map((table) => (
                    <tr key={table.table}>
                      <td>{table.table}</td>
                      <td>{table.source_rows.toLocaleString()} / {table.target_rows.toLocaleString()}</td>
                      <td>
                        <span className={`${styles.pill} ${table.ok ? styles.pillGood : styles.pillBad}`}>
                          {table.ok ? "Verified" : "Review"}
                        </span>
                        {table.problem && <small>{table.problem}</small>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {isStringArray(result.issues) && result.issues.length > 0 && (
            <div className={styles.notice} role="status">
              {result.issues.map((issue) => <div key={issue}>{issue}</div>)}
            </div>
          )}
          {failedRoutines.map((routine) => (
            <div className={styles.notice} key={routine.routine} role="status">
              {routine.routine}: {routine.error ?? "Routine migration failed"}
            </div>
          ))}
          {workflow?.status === "failed" && (
            <button
              className={`${styles.button} ${styles.buttonSecondary}`}
              disabled={busy}
              onClick={() => void run(() => resume(workflow), true)}
              type="button"
            >
              Retry workflow
            </button>
          )}
        </section>
      )}

      <p className={styles.disclaimer}>
        Unsupported objects and database settings are listed in the final report.
      </p>
        </>
      )}

      {(activeTab === "source" || activeTab === "target") && (
        <>
          {browserError && <div className={styles.notice} role="alert">{browserError}</div>}
          {browserLoading && !databaseOverview && (
            <section className={styles.panel}><p className={styles.explorerEmpty}>Connecting to both databases…</p></section>
          )}
          {databaseOverview && databaseOverview.schema_name === schema.trim() && (
            <DatabaseExplorer
              database={activeTab === "source" ? databaseOverview.source : databaseOverview.target}
              key={`${activeTab}-${databaseOverview.schema_name}`}
              onRefresh={() => void refreshDatabaseOverview()}
              side={activeTab}
            />
          )}
        </>
      )}

      {activeTab === "report" && <WorkflowReportPanel workflow={workflow} />}
    </main>
  );
}
