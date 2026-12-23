// B1f: `<Say>text</Say>` shows the text as it is in the present layout and its plain version in the new workspace.
import { useSay } from "./say";

export function Say({ children }: { children: string }) {
  return <>{useSay()(children)}</>;
}
