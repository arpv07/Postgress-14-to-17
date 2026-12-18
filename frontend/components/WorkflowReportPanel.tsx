"use client";

import { getReportUrl, Workflow } from "../lib/migrationApi";
import styles from "../app/page.module.css";

type JsonObject = Record<string, unknown>;

function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function objectList(value: unknown): JsonObject[] {
  return Array.isArray(value) ? value.filter(isObject) : [];
}

function asCount(value: unknown): number {
  return typeof value === "number" ? value : 0;
}

export default function WorkflowReportPanel({ workflow }: { workflow: Workflow | null }) {
  if (!workflow) {
    return (
      <section className={styles.panel}>
        <div className={styles.sectionHeading}>
          <div>
            <h2>Migration reports</h2>
            <p>Run a workflow to generate an assessment and a final execution report.</p>
          </div>
        </div>
        <p className={styles.explorerEmpty}>No workflow has been started in this session.</p>
      </section>
    );
  }

  const readinessTask = workflow.tasks.find((task) => task.task_key === "readiness_report");
  const gateTask = workflow.tasks.find((task) => task.task_key === "validation_and_gate");
  const compatibilityTask = workflow.tasks.find((task) => task.task_key === "compatibility_analysis");
  const readinessOutput = readinessTask?.output ?? {};
  const reportValue = isObject(readinessOutput.report)
    ? readinessOutput.report
    : isObject(gateTask?.output.report)
      ? gateTask.output.report
      : null;
  const finalReport = readinessOutput.report_status === "generated";
  const counts = isObject(reportValue?.ir_counts) ? reportValue.ir_counts : {};
  const execution = isObject(reportValue?.execution_summary) ? reportValue.execution_summary : null;
  const validation = isObject(reportValue?.validation_report) ? reportValue.validation_report : {};
  const validationChecks: { check_name: unknown; detail: unknown; passed: boolean }[] = [
    ...objectList(validation.passed_checks).map((check) => ({
      check_name: check.check_name,
      detail: check.detail,
      passed: true,
    })),
    ...objectList(validation.failed_checks).map((check) => ({
      check_name: check.check_name,
      detail: check.detail,
      passed: false,
    })),
  ];
  const interventions = stringList(reportValue?.human_interventions_required);
  const issues = stringList(execution?.issues);
  const llmAdvisory = isObject(compatibilityTask?.output.llm_advisory)
    ? compatibilityTask.output.llm_advisory
    : null;
  const llmItems = objectList(llmAdvisory?.items);
  const error = readinessTask?.error_message;

  return (
    <section className={styles.panel}>
      <div className={styles.sectionHeading}>
        <div>
          <p className={styles.eyebrow}>Assessment & execution</p>
          <h2>{finalReport ? "Final migration report" : "Workflow report"}</h2>
          <p>
            {finalReport
              ? "The report has been generated from the compatibility assessment and post-migration checks."
              : "The approval-stage assessment is available now; the final report is generated after migration validation."}
          </p>
        </div>
        <span className={`${styles.pill} ${finalReport ? styles.pillGood : styles.pillWarn}`}>
          {finalReport ? "Generated" : readinessTask?.status ?? "Pending"}
        </span>
      </div>

      {error && <div className={styles.notice} role="alert">{error}</div>}

      {finalReport && (
        <div className={styles.reportLinks}>
          <a className={styles.button} href={getReportUrl(workflow, "html")} rel="noreferrer" target="_blank">
            Open HTML report
          </a>
          <a
            className={`${styles.button} ${styles.buttonSecondary}`}
            href={getReportUrl(workflow, "json")}
            rel="noreferrer"
            target="_blank"
          >
            View JSON report
          </a>
        </div>
      )}

      {llmAdvisory && (
        <div className={styles.subsection}>
          <h3>AI compatibility review</h3>
          <div className={styles.summaryGrid}>
            <div className={styles.summaryCard}>
              <span>Provider</span>
              <strong>{String(llmAdvisory.provider_used ?? "none")}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Status</span>
              <strong>
                {llmAdvisory.validation_passed
                  ? "Live AI output"
                  : llmAdvisory.llm_invoked
                    ? "Deterministic fallback"
                    : "Not invoked"}
              </strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Model</span>
              <strong>{String(llmAdvisory.model_used ?? "Deterministic fallback")}</strong>
            </div>
          </div>
          {typeof llmAdvisory.overall_guidance === "string" && llmAdvisory.overall_guidance && (
            <p className={styles.disclaimer}>{llmAdvisory.overall_guidance}</p>
          )}
          {typeof llmAdvisory.fallback_reason === "string" && llmAdvisory.fallback_reason && (
            <p className={styles.disclaimer}>{llmAdvisory.fallback_reason}</p>
          )}
          {llmItems.length > 0 && (
            <ul className={styles.reportList}>
              {llmItems.map((item, index) => (
                <li key={`${String(item.object_name)}-${index}`}>
                  <strong>{String(item.object_name ?? "Object")}</strong>
                  {typeof item.migration_recommendation === "string" &&
                    ` - ${item.migration_recommendation}`}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {!reportValue && !error && (
        <p className={styles.explorerEmpty}>
          Report details will appear here when the validation and reporting steps complete.
        </p>
      )}

      {reportValue && (
        <>
          <div className={styles.summaryGrid}>
            <div className={styles.summaryCard}>
              <span>Readiness</span>
              <strong className={styles.reportStatus}>{String(reportValue.readiness_status ?? "Unknown").replaceAll("_", " ")}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Tables discovered</span>
              <strong>{asCount(counts.tables)}</strong>
            </div>
            <div className={styles.summaryCard}>
              <span>Procedures & functions</span>
              <strong>{asCount(counts.routines)}</strong>
            </div>
          </div>

          {execution && (
            <div className={styles.subsection}>
              <h3>Migration execution</h3>
              <div className={styles.summaryGrid}>
                <div className={styles.summaryCard}>
                  <span>Status</span>
                  <strong className={styles.reportStatus}>{String(execution.migration_status ?? "Unknown").replaceAll("_", " ")}</strong>
                </div>
                <div className={styles.summaryCard}>
                  <span>Tables verified</span>
                  <strong>{asCount(execution.tables_verified)} / {asCount(execution.tables_total)}</strong>
                </div>
                <div className={styles.summaryCard}>
                  <span>Rows inserted</span>
                  <strong>{asCount(execution.rows_inserted).toLocaleString()}</strong>
                </div>
              </div>
              {issues.length > 0 && (
                <div className={styles.notice} role="status">
                  {issues.map((issue) => <div key={issue}>{issue}</div>)}
                </div>
              )}
            </div>
          )}

          {validationChecks.length > 0 && (
            <div className={styles.subsection}>
              <h3>Validation checks</h3>
              <div className={styles.checkList}>
                {validationChecks.map((check, index) => (
                  <div className={styles.checkItem} key={`${String(check.check_name)}-${index}`}>
                    <span className={`${styles.pill} ${check.passed ? styles.pillGood : styles.pillBad}`}>
                      {check.passed ? "Passed" : "Review"}
                    </span>
                    <div>
                      <strong>{String(check.check_name ?? "Validation check")}</strong>
                      <small>{String(check.detail ?? "")}</small>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {interventions.length > 0 && (
            <div className={styles.subsection}>
              <h3>Items requiring review</h3>
              <ul className={styles.reportList}>
                {interventions.map((item) => <li key={item}>{item}</li>)}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
