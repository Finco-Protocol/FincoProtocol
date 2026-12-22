// B1f: a plain sentence, with the original text of the server one click away for support.
import { plainMessage } from "./plainMessage";

export function PlainText({ message, code }: { message: string; code?: string | null }) {
  const { text, details } = plainMessage(message, code);
  return <><span>{text}</span>{details && <details className="wsf-support" data-support-details="true"><summary>Details for support</summary><p>{details}</p></details>}</>;
}
