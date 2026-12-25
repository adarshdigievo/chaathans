import { createRoot } from "react-dom/client";
import { InspectorLayout } from "./Inspector";
import { App } from "./App";
import { CommandTerminalHost } from "./CommandStep";
import { CompanionApp,isCompanionPage } from "./Companions";
import "./design.css";
import "./workspace.css";
import "./appearance.css";
createRoot(document.getElementById("root")!).render(isCompanionPage() ? <InspectorLayout><CompanionApp /></InspectorLayout> : <CommandTerminalHost><App /></CommandTerminalHost>);
