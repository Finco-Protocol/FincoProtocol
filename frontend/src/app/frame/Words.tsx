// B1a: the two buttons have shorter names in the new workspace; notes that mention them use the name that is shown.
import { useFramed } from "./layout";

export const SaveWord = () => <>{useFramed() ? "Save" : "Save changes"}</>;
export const RunWord = () => <>{useFramed() ? "Run" : "Run model"}</>;
