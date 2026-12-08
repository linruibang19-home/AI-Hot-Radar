import { createRoot } from "react-dom/client";

import { AskPanel } from "@/components/AskPanel";

const root = document.getElementById("root");
if (!root) throw new Error("Missing offline fixture root");
createRoot(root).render(<AskPanel />);
