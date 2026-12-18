const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api/v1";

export type DatabaseSide = "source" | "target";

export type DatabaseColumn = {
  name: string;
  type: string;
  nullable: boolean;
  default: string | null;
  primary_key: boolean;
};

export type DatabaseTable = {
  name: string;
  kind: string;
  estimated_rows: number;
  columns: DatabaseColumn[];
};

export type DatabaseObject = {
  name?: string;
  kind?: string;
  definition?: string;
  version?: string;
  table?: string;
  signature?: string;
};

export type DatabaseSnapshot = {
  database_name: string;
  server_version: string;
  schema_name: string;
  schema_exists: boolean;
  tables: DatabaseTable[];
  views: DatabaseObject[];
  routines: DatabaseObject[];
  constraints: DatabaseObject[];
  indexes: DatabaseObject[];
  triggers: DatabaseObject[];
  sequences: string[];
  types: DatabaseObject[];
  extensions: DatabaseObject[];
};

export type DatabaseOverview = {
  schema_name: string;
  source: DatabaseSnapshot;
  target: DatabaseSnapshot;
};

export type TableRows = {
  side: DatabaseSide;
  database_name: string;
  schema_name: string;
  table_name: string;
  columns: string[];
  rows: Record<string, unknown>[];
  total_rows: number;
  limit: number;
  offset: number;
};

export type Task = {
  task_key: string;
  agent_name: string;
  status: string;
  error_message: string | null;
  output: Record<string, unknown>;
};

export type Workflow = {
  workflow_id: string;
  project_id: string;
  input_id: string;
  status: string;
  last_error: string | null;
  tasks: Task[];
};

async function request<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${response.status})`);
  }
  return data as T;
}

/** Creates a project and a live-database input, then runs the agents up to the approval gate. */
export async function startAnalysis(schemaName: string): Promise<Workflow> {
  const project = await request<{ id: string }>("/projects", {
    name: `PG 14 to 17: ${schemaName}`,
    source_version: "14",
    target_version: "17",
  });
  const input = await request<{ id: string }>(`/projects/${project.id}/inputs`, {
    input_type: "live_database",
    display_name: "Live source database",
    metadata: { schema_name: schemaName },
  });
  return request<Workflow>(`/projects/${project.id}/workflows`, { input_id: input.id });
}

const base = (w: Workflow) => `/projects/${w.project_id}/workflows/${w.workflow_id}`;

export const getWorkflow = (w: Workflow) => request<Workflow>(base(w));

export const decide = (w: Workflow, approved: boolean) =>
  request<Workflow>(`${base(w)}/tasks/validation_and_gate/approval`, { approved });

export const resume = (w: Workflow) => request<Workflow>(`${base(w)}/resume`, {});

export const getDatabaseOverview = (schemaName: string) =>
  request<DatabaseOverview>(`/database-browser/overview?schema_name=${encodeURIComponent(schemaName)}`);

export const getTableRows = (
  side: DatabaseSide,
  schemaName: string,
  tableName: string,
  limit: number,
  offset: number,
) => {
  const query = new URLSearchParams({
    side,
    schema_name: schemaName,
    table_name: tableName,
    limit: String(limit),
    offset: String(offset),
  });
  return request<TableRows>(`/database-browser/rows?${query.toString()}`);
};

export const getReportUrl = (workflow: Workflow, format: "json" | "html") =>
  `${API}/projects/${workflow.project_id}/inputs/${workflow.input_id}/report?format=${format}`;
