"use client";

import { useEffect, useState } from "react";
import {
  DatabaseObject,
  DatabaseSide,
  DatabaseSnapshot,
  TableRows,
  getTableRows,
} from "../lib/migrationApi";
import styles from "../app/page.module.css";

type ObjectTab = "tables" | "views" | "routines" | "other";

type Props = {
  side: DatabaseSide;
  database: DatabaseSnapshot;
  onRefresh: () => void;
};

const TAB_LABELS: Record<ObjectTab, string> = {
  tables: "Tables",
  views: "Views",
  routines: "Functions & procedures",
  other: "Other objects",
};

function displayValue(value: unknown): string {
  if (value === null) return "NULL";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value) ?? String(value);
}

function objectLabel(item: DatabaseObject): string {
  return item.signature ?? item.name ?? item.table ?? "Database object";
}

function ObjectList({
  items,
  onSelect,
  selected,
}: {
  items: DatabaseObject[];
  onSelect: (item: DatabaseObject, key: string) => void;
  selected: string;
}) {
  if (items.length === 0) return <p className={styles.explorerEmpty}>No objects in this schema.</p>;
  return (
    <div className={styles.objectList}>
      {items.map((item, index) => {
        const label = objectLabel(item);
        const key = `${label}-${index}`;
        return (
          <button
            aria-pressed={selected === key}
            className={styles.objectListItem}
            key={key}
            onClick={() => onSelect(item, key)}
            type="button"
          >
            <span>{label}</span>
            <small>{item.kind ?? item.table ?? ""}</small>
          </button>
        );
      })}
    </div>
  );
}

export default function DatabaseExplorer({ side, database, onRefresh }: Props) {
  const [activeTab, setActiveTab] = useState<ObjectTab>("tables");
  const [selectedTableName, setSelectedTableName] = useState("");
  const [selectedObject, setSelectedObject] = useState<DatabaseObject | null>(null);
  const [selectedObjectKey, setSelectedObjectKey] = useState("");
  const [tableRows, setTableRows] = useState<TableRows | null>(null);
  const [rowsLoading, setRowsLoading] = useState(true);
  const [rowsError, setRowsError] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);
  const selectedTable =
    database.tables.find((table) => table.name === selectedTableName) ?? database.tables[0];

  useEffect(() => {
    if (!selectedTable) return;

    let active = true;
    getTableRows(side, database.schema_name, selectedTable.name, 25, offset)
      .then((result) => {
        if (!active) return;
        setTableRows(result);
        setRowsError(null);
      })
      .catch((error: unknown) => {
        if (!active) return;
        setTableRows(null);
        setRowsError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (active) setRowsLoading(false);
      });

    return () => {
      active = false;
    };
  }, [database.schema_name, offset, selectedTable, side]);

  function chooseTable(name: string) {
    setSelectedTableName(name);
    setOffset(0);
    setRowsLoading(true);
    setRowsError(null);
  }

  const views = database.views;
  const routines = database.routines;
  const otherObjects: DatabaseObject[] = [
    ...database.constraints,
    ...database.indexes,
    ...database.triggers,
    ...database.types,
    ...database.extensions,
    ...database.sequences.map((name) => ({ name, kind: "sequence" })),
  ];

  function selectObject(item: DatabaseObject, key: string) {
    setSelectedObject(item);
    setSelectedObjectKey(key);
  }

  return (
    <section className={styles.panel}>
      <div className={styles.databaseHeader}>
        <div>
          <p className={styles.eyebrow}>{side === "source" ? "Source database" : "Target database"}</p>
          <h2>{database.database_name}</h2>
          <p>PostgreSQL {database.server_version} · schema <code>{database.schema_name}</code></p>
        </div>
        <div className={styles.databaseHeaderActions}>
          <span className={`${styles.pill} ${database.schema_exists ? styles.pillGood : styles.pillWarn}`}>
            {database.schema_exists ? "Schema available" : "Schema not found"}
          </span>
          <button
            className={`${styles.button} ${styles.buttonSecondary}`}
            onClick={onRefresh}
            type="button"
          >
            Refresh databases
          </button>
        </div>
      </div>

      {!database.schema_exists ? (
        <div className={styles.explorerEmpty}>
          Schema <strong>{database.schema_name}</strong> does not exist in this database.
        </div>
      ) : (
        <>
          <div className={styles.objectTabs} role="tablist" aria-label={`${side} database objects`}>
            {(Object.keys(TAB_LABELS) as ObjectTab[]).map((tab) => {
              const count = tab === "tables"
                ? database.tables.length
                : tab === "views"
                  ? views.length
                  : tab === "routines"
                    ? routines.length
                    : otherObjects.length;
              return (
                <button
                  aria-selected={activeTab === tab}
                  className={styles.objectTab}
                  key={tab}
                  onClick={() => {
                    setActiveTab(tab);
                    setSelectedObject(null);
                    setSelectedObjectKey("");
                  }}
                  role="tab"
                  type="button"
                >
                  {TAB_LABELS[tab]} <span>{count}</span>
                </button>
              );
            })}
          </div>

          {activeTab === "tables" && (
            <div className={styles.tableExplorer}>
              <div className={styles.tablePicker}>
                <h3>Tables <span>{database.tables.length}</span></h3>
                {database.tables.length === 0 ? (
                  <p className={styles.explorerEmpty}>No tables found in this schema.</p>
                ) : (
                  database.tables.map((table) => (
                    <button
                      aria-pressed={selectedTable?.name === table.name}
                      className={styles.tablePickerItem}
                      key={table.name}
                      onClick={() => chooseTable(table.name)}
                      type="button"
                    >
                      <strong>{table.name}</strong>
                      <small>{table.kind} · ~{table.estimated_rows.toLocaleString()} rows</small>
                    </button>
                  ))
                )}
              </div>

              {selectedTable && (
                <div className={styles.tableDetail}>
                  <h3>{selectedTable.name}</h3>
                  <p className={styles.detailMeta}>{selectedTable.kind} · {selectedTable.columns.length} columns</p>

                  <div className={styles.subsection}>
                    <h4>Columns</h4>
                    <div className={styles.tableWrap}>
                      <table className={styles.table}>
                        <thead>
                          <tr><th>Name</th><th>Type</th><th>Nullable</th><th>Key / default</th></tr>
                        </thead>
                        <tbody>
                          {selectedTable.columns.map((column) => (
                            <tr key={column.name}>
                              <td>{column.name}</td>
                              <td>{column.type}</td>
                              <td>{column.nullable ? "Yes" : "No"}</td>
                              <td>
                                {column.primary_key ? <span className={`${styles.pill} ${styles.pillGood}`}>Primary key</span> : null}
                                {column.default && <small>{column.default}</small>}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div className={styles.subsection}>
                    <div className={styles.dataHeading}>
                      <div>
                        <h4>Table data</h4>
                        <p>{tableRows ? `${tableRows.total_rows.toLocaleString()} total rows · showing up to 25` : "A bounded preview of live rows"}</p>
                      </div>
                      {tableRows && (
                        <div className={styles.buttonGroup}>
                          <button
                            className={`${styles.button} ${styles.buttonSecondary}`}
                            disabled={rowsLoading || offset === 0}
                            onClick={() => {
                              setOffset(Math.max(offset - 25, 0));
                              setRowsLoading(true);
                            }}
                            type="button"
                          >
                            Previous
                          </button>
                          <button
                            className={`${styles.button} ${styles.buttonSecondary}`}
                            disabled={rowsLoading || offset + 25 >= tableRows.total_rows}
                            onClick={() => {
                              setOffset(offset + 25);
                              setRowsLoading(true);
                            }}
                            type="button"
                          >
                            Next
                          </button>
                        </div>
                      )}
                    </div>
                    {rowsError && <div className={styles.notice} role="alert">{rowsError}</div>}
                    {rowsLoading ? (
                      <p className={styles.explorerEmpty}>Loading rows…</p>
                    ) : tableRows?.rows.length ? (
                      <div className={styles.tableWrap}>
                        <table className={styles.table}>
                          <thead>
                            <tr>{tableRows.columns.map((column) => <th key={column}>{column}</th>)}</tr>
                          </thead>
                          <tbody>
                            {tableRows.rows.map((row, rowIndex) => (
                              <tr key={`${offset}-${rowIndex}`}>
                                {tableRows.columns.map((column) => (
                                  <td key={column}>{displayValue(row[column])}</td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      !rowsError && <p className={styles.explorerEmpty}>This table has no rows.</p>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {(activeTab === "views" || activeTab === "routines" || activeTab === "other") && (
            <div className={styles.objectExplorer}>
              <div className={styles.objectListPane}>
                {activeTab === "views" && (
                  <ObjectList
                    items={views}
                    onSelect={selectObject}
                    selected={selectedObjectKey}
                  />
                )}
                {activeTab === "routines" && (
                  <ObjectList
                    items={routines}
                    onSelect={selectObject}
                    selected={selectedObjectKey}
                  />
                )}
                {activeTab === "other" && (
                  <ObjectList
                    items={otherObjects}
                    onSelect={selectObject}
                    selected={selectedObjectKey}
                  />
                )}
              </div>
              <div className={styles.definitionPane}>
                {selectedObject ? (
                  <>
                    <div className={styles.definitionHeading}>
                      <h3>{objectLabel(selectedObject)}</h3>
                      <span>{selectedObject.kind ?? selectedObject.table ?? "Object"}</span>
                    </div>
                    {selectedObject.definition ? (
                      <pre>{selectedObject.definition}</pre>
                    ) : (
                      <p className={styles.explorerEmpty}>No definition is available for this object.</p>
                    )}
                  </>
                ) : (
                  <p className={styles.explorerEmpty}>Select an object to inspect its definition.</p>
                )}
              </div>
            </div>
          )}
        </>
      )}
      <p className={styles.disclaimer}>
        Row previews are read-only and limited to 25 rows per page. Estimated table counts are approximate.
      </p>
    </section>
  );
}
