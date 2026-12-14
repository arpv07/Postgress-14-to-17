"use client";

import React, { useEffect, useState } from "react";

interface RoutineItem {
  schema_name: string;
  routine_name: string;
  routine_kind: string;
  identity_args: string;
  ddl_sql: string;
}

interface ExtractResponse {
  schema_name: string;
  count: number;
  routines: RoutineItem[];
}

interface ApplyResponse {
  applied_count: number;
  status: string;
}

const API_BASE =
  process.env.NEXT_PUBLIC_API_V1_URL ?? "http://127.0.0.1:8000/api/v1";

export default function RoutineMigrationPanel() {
  const [schemaName, setSchemaName] = useState("public");
  const [routines, setRoutines] = useState<RoutineItem[]>([]);
  const [editedSql, setEditedSql] = useState<Record<number, string>>({});
  const [selectedIndices, setSelectedIndices] = useState<Record<number, boolean>>({});
  const [humanApproved, setHumanApproved] = useState(false);

  const [testSql, setTestSql] = useState(
    "SELECT public.employee_count_by_dept('Engineering') AS eng_count;"
  );
  const [testOutput, setTestOutput] = useState<string | null>(null);

  const [loadingExtract, setLoadingExtract] = useState(false);
  const [submittingApply, setSubmittingApply] = useState(false);
  const [runningTest, setRunningTest] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [applyResult, setApplyResult] = useState<ApplyResponse | null>(null);

  async function loadRoutines(targetSchema = schemaName) {
    setLoadingExtract(true);
    setErrorMsg(null);
    setApplyResult(null);

    try {
      const res = await fetch(
        `${API_BASE}/routines/extract?schema_name=${encodeURIComponent(targetSchema)}`
      );
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `Extract failed (${res.status})`);
      }

      const payload = data as ExtractResponse;
      setRoutines(payload.routines);

      const nextSql: Record<number, string> = {};
      const nextSelected: Record<number, boolean> = {};
      payload.routines.forEach((item, idx) => {
        nextSql[idx] = item.ddl_sql;
        nextSelected[idx] = true;
      });
      setEditedSql(nextSql);
      setSelectedIndices(nextSelected);
      setHumanApproved(false);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load routines");
    } finally {
      setLoadingExtract(false);
    }
  }

  useEffect(() => {
    loadRoutines("public");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const selectedStatements = routines
    .map((_, idx) => ({ idx, sql: (editedSql[idx] ?? "").trim() }))
    .filter(({ idx, sql }) => Boolean(selectedIndices[idx]) && sql.length > 0)
    .map(({ sql }) => sql);

  async function handleApply() {
    setSubmittingApply(true);
    setErrorMsg(null);
    setApplyResult(null);

    try {
      const res = await fetch(`${API_BASE}/routines/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ddl_statements: selectedStatements,
          approved: humanApproved,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `Apply failed (${res.status})`);
      }
      setApplyResult(data as ApplyResponse);
      setHumanApproved(false);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to apply routines");
    } finally {
      setSubmittingApply(false);
    }
  }

  async function handleRunTestSql() {
    setRunningTest(true);
    setErrorMsg(null);
    setTestOutput(null);

    try {
      const res = await fetch(`${API_BASE}/routines/execute-check`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sql: testSql }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || `Query failed (${res.status})`);
      }
      setTestOutput(JSON.stringify(data, null, 2));
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Test query endpoint not added yet or query failed"
      );
    } finally {
      setRunningTest(false);
    }
  }

  return (
    <div className="space-y-8">
      <section className="space-y-6 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h2 className="text-xl font-semibold text-slate-900">
              Routine Migration &amp; Human Approval
            </h2>
            <p className="text-sm text-slate-600">
              Review extracted functions and stored procedures before applying to the target database.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <input
              type="text"
              value={schemaName}
              onChange={(e) => setSchemaName(e.target.value)}
              placeholder="Schema (e.g. public)"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900"
            />
            <button
              type="button"
              onClick={() => loadRoutines(schemaName)}
              disabled={loadingExtract}
              className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {loadingExtract ? "Extracting..." : "Extract Routines"}
            </button>
          </div>
        </div>

        {errorMsg && (
          <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {errorMsg}
          </div>
        )}

        {applyResult && (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
            Status: <strong>{applyResult.status}</strong> — Applied{" "}
            <strong>{applyResult.applied_count}</strong> statement(s).
          </div>
        )}

        <div className="space-y-4">
          {routines.map((routine, idx) => (
            <div
              key={`${routine.schema_name}.${routine.routine_name}.${idx}`}
              className="space-y-3 rounded-lg border border-slate-200 p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex items-center gap-2 font-medium text-slate-900">
                  <input
                    type="checkbox"
                    checked={Boolean(selectedIndices[idx])}
                    onChange={(e) =>
                      setSelectedIndices((prev) => ({
                        ...prev,
                        [idx]: e.target.checked,
                      }))
                    }
                    className="h-4 w-4 rounded border-slate-300"
                  />
                  <span>
                    {routine.schema_name}.{routine.routine_name}
                  </span>
                  <span className="rounded bg-slate-100 px-2 py-0.5 text-xs uppercase text-slate-700">
                    {routine.routine_kind}
                  </span>
                </label>
                <span className="text-xs text-slate-500">
                  Args: <code>{routine.identity_args || "(none)"}</code>
                </span>
              </div>

              <textarea
                rows={8}
                value={editedSql[idx] ?? routine.ddl_sql}
                onChange={(e) =>
                  setEditedSql((prev) => ({ ...prev, [idx]: e.target.value }))
                }
                className="w-full rounded-lg border border-slate-300 bg-slate-50 p-3 font-mono text-xs text-slate-900"
              />
            </div>
          ))}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 border-t border-slate-200 pt-4">
          <label className="flex items-center gap-2 text-sm font-medium text-slate-800">
            <input
              type="checkbox"
              checked={humanApproved}
              onChange={(e) => setHumanApproved(e.target.checked)}
              className="h-4 w-4 rounded border-slate-300"
            />
            <span>
              I reviewed the selected SQL and approve applying it ({selectedStatements.length} selected)
            </span>
          </label>

          <button
            type="button"
            onClick={handleApply}
            disabled={!humanApproved || selectedStatements.length === 0 || submittingApply}
            className="rounded-lg bg-blue-600 px-5 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {submittingApply ? "Applying..." : "Apply Approved DDL"}
          </button>
        </div>
      </section>

      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-lg font-semibold text-slate-900">
              UI Routine &amp; Data Tester
            </h3>
            <p className="text-sm text-slate-600">
              Run quick function checks, procedure calls, or sample inserts from the UI.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() =>
                setTestSql("SELECT public.employee_count_by_dept('Engineering') AS eng_count;")
              }
              className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Function Preset
            </button>
            <button
              type="button"
              onClick={() => setTestSql("CALL public.promote_employee(1, 10.0);")}
              className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Procedure Preset
            </button>
            <button
              type="button"
              onClick={() =>
                setTestSql("SELECT id, name, department, salary FROM public.employees ORDER BY id;")
              }
              className="rounded-md border border-slate-300 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              View Employees
            </button>
          </div>
        </div>

        <textarea
          rows={3}
          value={testSql}
          onChange={(e) => setTestSql(e.target.value)}
          className="w-full rounded-lg border border-slate-300 bg-slate-50 p-3 font-mono text-xs text-slate-900"
        />

        <button
          type="button"
          onClick={handleRunTestSql}
          disabled={runningTest}
          className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
        >
          {runningTest ? "Running..." : "Run from UI"}
        </button>

        {testOutput && (
          <pre className="overflow-x-auto rounded-lg bg-slate-900 p-4 font-mono text-xs text-emerald-300">
            {testOutput}
          </pre>
        )}
      </section>
    </div>
  );
}