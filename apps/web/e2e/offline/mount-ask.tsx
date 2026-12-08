import { createRoot } from "react-dom/client";

import AskPage from "@/app/ask/page";

const root = document.getElementById("root");
if (!root) throw new Error("Missing offline fixture root");
createRoot(root).render(
  <main className="main">
    <div className="main-inner"><AskPage /></div>
  </main>,
);
