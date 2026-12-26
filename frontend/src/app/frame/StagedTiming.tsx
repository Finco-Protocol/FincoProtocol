// B1a: the construction plan of the new workspace. The planned dates join the other unsaved changes; the one Save writes them.
import { useChanges } from "../editing/ChangesProvider";
import { ConstructionTiming } from "../timing/ConstructionTiming";
import type { SheetFieldsPayload } from "../types";

export function StagedTiming({ project, protectedReference, reloadKey, fields, onSaved }: {
  project: string; protectedReference: boolean; reloadKey: number; fields: SheetFieldsPayload | null; onSaved: () => void;
}) {
  const changes = useChanges();
  const field = (id: string) => fields?.fields.find((f) => f.field_id === id);
  const keys = ["project_setup.technical.cod_date", "project_setup.technical.construction_months"];
  return <ConstructionTiming project={project} protectedReference={protectedReference || fields === null} reloadKey={reloadKey} onSaved={onSaved}
    onSaveCells={async () => ({ kind: "rejected", message: "Use the Save at the top." })} staged={keys.some((key) => changes.get("inputs", key) !== undefined)}
    daysStaged={changes.get("inputs", "project_setup.calendar.payment_days")?.value}
    methodStaged={changes.get("inputs", "project_setup.calendar.return_method")?.value}
    exactStaged={changes.get("inputs", "project_setup.calendar.dates") !== undefined}
    onStage={(cells) => {
      changes.checkpoint();
      changes.stageMany(cells.map((c) => ({ section: "inputs" as const, key: c.field_id, label: field(c.field_id)?.label ?? (({ "project_setup.calendar.dates": "Operating dates", "project_setup.calendar.payment_days": "Days until collection / payment", "project_setup.calendar.return_method": "Later payments and return dates" } as Record<string, string>)[c.field_id] ?? c.field_id), unit: field(c.field_id)?.unit ?? "",
        baseline: c.saved ?? String(field(c.field_id)?.value ?? ""), value: c.value })));
      changes.checkpoint();
    }} />;
}
