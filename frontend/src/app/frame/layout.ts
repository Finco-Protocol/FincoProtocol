// B1a: whether this page shows the new workspace frame. The server decides it once per page load (an attribute on the host
// element); it only changes the presentation. Both layouts read and write the same data through the same server writers.
import { createContext, useContext } from "react";

export const FramedContext = createContext(false);
export const useFramed = () => useContext(FramedContext);
