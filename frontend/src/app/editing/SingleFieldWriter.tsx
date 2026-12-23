// B1a: the project name and the capacity are refused by the combined save, because each also changes other stored data (the project
// list, the seeded cost lines). In the new workspace the one Save writes them through their own single-field writer, after the
// combined save. Each request carries the version that was just read, and an answer counts only when the stored value is read back.
import { useCallback, useRef } from "react";
import { fetchSheetFields, saveWorkbookField } from "../api";
import { sameDecimalText } from "../costLinePayload";
import { pageLabel, pageOfField } from "../frame/pages";
import { inJointSave } from "../frame/oneSave";
import type { StepResult } from "../frame/saveInOrder";
import { rememberOwnSave, useSeparateWriter, type CheckResult } from "../frame/writers";
import type { WorkspaceExtensionContext } from "../workspaceExtensions";
import type { SheetFieldsPayload } from "../types";
import { useChanges } from "./ChangesProvider";
import { editId } from "./pendingEdits";

const SHEET = "project_setup";
/** After the combined save, so cost lines typed in the same Save are stored before a capacity change adjusts the seeded ones. */
export const SINGLE_FIELDS = ["project_setup.identity.project_name", "project_setup.technical.capacity_mw"] as const;
export const isSingleField = (key: string): boolean => (SINGLE_FIELDS as readonly string[]).includes(key);

/** The spaces the server drops from both ends of a text before it stores it (Python's str.strip, which keeps U+FEFF). */
const SERVER_SPACE = "[\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]+";
const ENDS = new RegExp(`^${SERVER_SPACE}|${SERVER_SPACE}$`, "g");
export const storedText = (value: string): string => value.replace(ENDS, "");
/** Is the stored value the one that was sent? A capacity may be written another way (12.50 and 12.5); a name may not ("001" is not "1"). */
export const sameStored = (fieldId: string, a: string, b: string): boolean =>
  storedText(a) === storedText(b) || (fieldId === "project_setup.technical.capacity_mw" && sameDecimalText(a, b));

export function SingleFieldWriter({ context, fieldId, order, onMoved }: {
  context: WorkspaceExtensionContext; fieldId: string; order: number;
  /** The project was changed by someone else: marks every value changed on both sides before the Save ends. */
  onMoved: () => Promise<void>;
}) {
  const changes = useChanges();
  const edit = changes.get("inputs", fieldId);
  const live = useRef({ changes, context }); live.current = { changes, context };
  const sent = useRef<{ value: string; hash: string } | null>(null);
  const project = context.projectId;
  const key = `field-${fieldId}`;

  const read = useCallback(async (): Promise<{ data: SheetFieldsPayload; value: string } | null> => {
    const data = await fetchSheetFields(project, SHEET);
    if (!("ok" in data) || data.ok !== true) return null;
    const field = data.fields.find((f) => f.field_id === fieldId);
    return field ? { data, value: String(field.value ?? "") } : null;
  }, [project, fieldId]);

  const confirmed = (hash: string): string => {
    const now = live.current;
    sent.current = null;
    rememberOwnSave(hash);
    if (now.changes.identity) now.changes.committed([editId("inputs", fieldId)], { ...now.changes.identity, contentHash: hash });
    now.context.onCommitted();
    return hash;
  };

  const save = async (): Promise<StepResult> => {
    const now = live.current;
    const mine = now.changes.get("inputs", fieldId);
    const value = mine?.value;
    if (mine === undefined || value === undefined) return { kind: "refused", message: "There is nothing to save." };
    const before = await read();
    if (!before) return { kind: "refused", message: "The saved values could not be read. Your change is kept." };
    // In a joint Save the server compares the project version for all parts at once and says which of them moved.
    const joint = inJointSave(key);
    if ((!joint && before.data.save.content_hash !== now.context.contentHash) || !sameStored(fieldId, before.value, mine.baseline)) {
      await onMoved();
      return { kind: "refused", message: "The project was changed by someone else. Your change is kept. Look at it, then save again." };
    }
    const version = joint ? now.context.contentHash : before.data.save.content_hash;
    sent.current = { value, hash: version };
    let after: Awaited<ReturnType<typeof read>> = null;
    const result = await saveWorkbookField({
      updateUrl: before.data.save.url, project, fieldId, value, sheetId: SHEET,
      workbookVersion: before.data.save.workbook_version, contentHash: version, csrfToken: before.data.save.csrf_token,
      verifyCommitted: async () => { after = await read(); return after !== null && sameStored(fieldId, after.value, value); },
    });
    if ("kind" in result) return { kind: "unknown", message: "The server did not confirm the change." };
    if (!result.ok) {
      sent.current = null;
      const back = await read();
      if (!back || back.data.save.content_hash !== version) await onMoved();
      return { kind: "refused", message: result.message };
    }
    return { kind: "saved", hash: confirmed((after as unknown as { data: SheetFieldsPayload }).data.save.content_hash) };
  };

  /** Reads the saved value only: nothing is sent again. A request that still arrives later carries the older version and is refused once
   *  anything else was saved. */
  const check = async (): Promise<CheckResult> => {
    const attempt = sent.current;
    if (!attempt) return { kind: "not_saved" };
    const back = await read();
    if (!back) return { kind: "unknown", message: "The saved values could not be read." };
    if (sameStored(fieldId, back.value, attempt.value)) return { kind: "saved", hash: confirmed(back.data.save.content_hash) };
    sent.current = null;
    if (back.data.save.content_hash !== attempt.hash) await onMoved();
    return { kind: "not_saved" };
  };

  useSeparateWriter({
    key, label: pageLabel(pageOfField(fieldId, "")), order, dirty: edit !== undefined || sent.current !== null,
    hash: context.refreshing ? null : context.contentHash, save, check,
  });
  return null;
}
